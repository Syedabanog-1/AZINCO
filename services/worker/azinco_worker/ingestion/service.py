"""The ingestion worker process: claim a run, read the document, report, repeat.

    python -m azinco_worker.ingestion.service            # until stopped
    python -m azinco_worker.ingestion.service --once     # until the queue is empty

The model is [MOCK] until a real provider is added (Step 1.8d). The process refuses to start with
it outside local and CI, so invented readings can never reach a real client.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from psycopg.conninfo import make_conninfo

from azinco_worker.gateway import ModelGateway
from azinco_worker.graph.checkpoint import postgres_checkpointer, worker_conninfo
from azinco_worker.ingestion.adapters import (
    Job,
    ObjectStore,
    PgDocuments,
    PgTaskStates,
    RunQueue,
    S3Store,
    StoredArtefacts,
    connect,
)
from azinco_worker.ingestion.agent import (
    PROCESSING_STATES,
    DocumentUnavailableError,
    Graph,
    IngestionTools,
    build_ingestion_graph,
    config_for,
    retry,
    start_ingestion,
)
from azinco_worker.ingestion.mock import mock_ingestion_gateway
from azinco_worker.ocr.engines import OcrEngine, TesseractEngine

log = logging.getLogger("azinco.worker.ingestion")
IDLE_SECONDS = 3.0


class NotForThisEnvironmentError(RuntimeError):
    pass


def advance(graph: Graph, job: Job) -> dict[str, Any]:
    """Start the run, or continue it from its last checkpoint after a crash."""
    ids: dict[str, uuid.UUID] = {
        "tenant_id": job.tenant_id,
        "task_id": job.task_id,
        "document_id": job.document_id,
    }
    snapshot = graph.get_state(config_for(**ids))
    unfinished = snapshot.next and snapshot.next[0] in ("gate", "read_pages", "extract")
    if snapshot.values and unfinished:
        return retry(graph, **ids)
    return start_ingestion(graph, **ids)


@dataclass(frozen=True)
class Worker:
    queue: RunQueue
    tasks: PgTaskStates
    documents: PgDocuments
    artefacts: StoredArtefacts
    engine: OcrEngine
    new_gateway: Callable[[], ModelGateway]  # one budget per document (BS §8.3)
    checkpointer: BaseCheckpointSaver[Any]

    def run_one(self) -> bool:
        """Work on one document. False when nothing is due."""
        job = self.queue.claim()
        if job is None:
            return False
        if self.tasks.state_of(job.tenant_id, job.task_id) not in PROCESSING_STATES:
            # Checked on every claim, so that a run continued after a crash passes the gate too.
            # When the task returns to the processing state, the document is queued again.
            self.queue.finish(job, "failed", failure="task_not_active")
            return True
        graph = build_ingestion_graph(
            IngestionTools(
                gateway=self.new_gateway(),
                engine=self.engine,
                tasks=self.tasks,
                documents=self.documents,
                artefacts=self.artefacts,
            ),
            self.checkpointer,
        )
        try:
            state = advance(graph, job)
        except DocumentUnavailableError:
            status = self.queue.finish(job, "failed", failure="document_unavailable")
        except Exception as exc:
            # Provider, storage or database trouble: try again later, then leave it to a person.
            # Only the type is recorded; a message could carry document text.
            status = self.queue.finish(job, "retry", failure=type(exc).__name__[:200])
        else:
            status = self._report(job, state)
        log.info("run %s: %s", job.run_id, status)
        return True

    def _report(self, job: Job, state: Mapping[str, Any]) -> str:
        status = state["status"]
        if status == "awaiting_review":
            return self.queue.finish(job, "awaiting_review", extraction=state["extraction"])
        if status == "manual_entry":
            return self.queue.finish(job, "manual_entry", failure=state["failure"])
        return self.queue.finish(job, "failed", failure="task_not_active")


def _store(env: Mapping[str, str]) -> ObjectStore:
    import boto3
    from botocore.config import Config

    client = boto3.client(
        "s3",
        endpoint_url=env["S3_ENDPOINT"],
        region_name=env.get("S3_REGION", "us-east-1"),
        aws_access_key_id=env["S3_ACCESS_KEY"],
        aws_secret_access_key=env["S3_SECRET_KEY"],
        config=Config(
            signature_version="s3v4",
            connect_timeout=10,
            read_timeout=60,
            retries={"max_attempts": 2},
            s3={"addressing_style": "path"},
        ),
    )
    return S3Store(
        client,
        env.get("S3_BUCKET_DOCUMENTS", "azinco-documents"),
        env.get("S3_SSE") or None,
        env.get("S3_SSE_KMS_KEY_ID") or None,
    )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="azinco_worker.ingestion.service")
    p.add_argument("--once", action="store_true", help="stop when the queue is empty")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    env = dict(os.environ)
    if env.get("AZINCO_ENV", "local") not in ("local", "ci"):
        raise NotForThisEnvironmentError("the [MOCK] model is refused outside local and CI")

    stop = threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stop.set())

    store = _store(env)
    info = worker_conninfo(env)
    with (
        connect(make_conninfo(info, options="")) as conn,
        postgres_checkpointer(info) as checkpointer,
    ):
        worker = Worker(
            queue=RunQueue(conn),
            tasks=PgTaskStates(conn),
            documents=PgDocuments(conn, store),
            artefacts=StoredArtefacts(store),
            engine=TesseractEngine(env.get("AZINCO_OCR_LANGS", "eng")),
            new_gateway=lambda: mock_ingestion_gateway()[0],
            checkpointer=checkpointer,
        )
        log.info("ingestion worker ready; model [MOCK]")
        while not stop.is_set():
            if worker.run_one():
                continue
            if args.once:
                break
            stop.wait(IDLE_SECONDS)
    return 0


if __name__ == "__main__":
    sys.exit(main())

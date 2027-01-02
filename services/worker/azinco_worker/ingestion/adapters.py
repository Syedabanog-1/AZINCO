"""PostgreSQL and object storage behind the agent's ports (Step 1.8b, ADR-0028).

The worker role reads tasks and documents through row-level security, with the tenant set for one
transaction, and writes only through two database functions (migration 0023).
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal, Protocol

import psycopg
from psycopg.rows import dict_row

from azinco_worker.ingestion.agent import DocumentPages, DocumentUnavailableError
from azinco_worker.ingestion.pages import UnreadableFileError, to_pages

Connection = psycopg.Connection[dict[str, Any]]
Outcome = Literal["awaiting_review", "manual_entry", "failed", "retry"]


class ObjectStore(Protocol):
    """The two object-storage calls the worker makes."""

    def read(self, key: str, version: str | None) -> bytes: ...

    def write(self, key: str, data: bytes) -> None: ...


class S3Store:
    def __init__(self, client: Any, bucket: str, sse: str | None, kms_key: str | None) -> None:
        self._s3, self._bucket = client, bucket
        self._extra = {"ServerSideEncryption": sse} if sse else {}
        if sse == "aws:kms" and kms_key:
            self._extra["SSEKMSKeyId"] = kms_key

    def read(self, key: str, version: str | None) -> bytes:
        extra = {"VersionId": version} if version else {}
        answer = self._s3.get_object(Bucket=self._bucket, Key=key, **extra)
        data: bytes = answer["Body"].read()
        return data

    def write(self, key: str, data: bytes) -> None:
        self._s3.put_object(
            Bucket=self._bucket,
            Key=key,
            Body=data,
            ContentType="application/json",
            **self._extra,
        )


@contextmanager
def tenant(conn: Connection, tenant_id: uuid.UUID) -> Iterator[Connection]:
    """One transaction that can see this tenant only; the setting ends with it."""
    with conn.transaction():
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
        yield conn


@dataclass(frozen=True)
class PgTaskStates:
    conn: Connection

    def state_of(self, tenant_id: uuid.UUID, task_id: uuid.UUID) -> str | None:
        with tenant(self.conn, tenant_id) as c:
            row = c.execute("SELECT state FROM app.tasks WHERE id = %s", (task_id,)).fetchone()
        return row["state"] if row else None


@dataclass(frozen=True)
class PgDocuments:
    conn: Connection
    store: ObjectStore

    def load(
        self, tenant_id: uuid.UUID, task_id: uuid.UUID, document_id: uuid.UUID
    ) -> DocumentPages:
        with tenant(self.conn, tenant_id) as c:
            row = c.execute(
                "SELECT d.object_key, d.object_version, d.sha256, d.content_type "
                "FROM app.documents d JOIN app.task_documents td "
                "ON td.tenant_id = d.tenant_id AND td.document_id = d.id "
                "WHERE d.id = %s AND td.task_id = %s AND d.status = 'clean'",
                (document_id, task_id),
            ).fetchone()
        if row is None:
            raise DocumentUnavailableError("not a clean document of this task")
        data = self.store.read(row["object_key"], row["object_version"])
        if hashlib.sha256(data).hexdigest() != row["sha256"]:
            raise DocumentUnavailableError("the stored file is not the file that was scanned")
        try:
            pages = to_pages(row["content_type"], data)
        except UnreadableFileError:
            pages = ()  # the agent sends a document without pages to manual entry
        return DocumentPages(row["sha256"], pages)


@dataclass(frozen=True)
class StoredArtefacts:
    store: ObjectStore

    @staticmethod
    def _key(tenant_id: uuid.UUID, key: str) -> str:
        return f"t/{tenant_id}/derived/{key}.json"

    def put(self, tenant_id: uuid.UUID, key: str, data: str) -> None:
        self.store.write(self._key(tenant_id, key), data.encode())

    def get(self, tenant_id: uuid.UUID, key: str) -> str:
        return self.store.read(self._key(tenant_id, key), None).decode()


@dataclass(frozen=True, slots=True)
class Job:
    run_id: uuid.UUID
    lease: uuid.UUID
    tenant_id: uuid.UUID
    task_id: uuid.UUID
    document_id: uuid.UUID


@dataclass(frozen=True)
class RunQueue:
    conn: Connection
    lease: timedelta = timedelta(minutes=15)

    def claim(self) -> Job | None:
        with self.conn.transaction():
            row = self.conn.execute(
                "SELECT * FROM app.claim_ingestion(%s)", (self.lease,)
            ).fetchone()
        return Job(**row) if row else None

    def finish(
        self,
        job: Job,
        outcome: Outcome,
        *,
        failure: str | None = None,
        extraction: dict[str, Any] | None = None,
    ) -> str:
        with self.conn.transaction():
            row = self.conn.execute(
                "SELECT app.finish_ingestion(%s, %s, %s, %s, %s::jsonb) AS status",
                (
                    job.run_id,
                    job.lease,
                    outcome,
                    failure,
                    json.dumps(extraction) if extraction is not None else None,
                ),
            ).fetchone()
        assert row is not None  # noqa: S101 - a scalar function always returns a row
        status: str = row["status"]
        return status


def connect(conninfo: str) -> Connection:
    return psycopg.connect(conninfo, autocommit=True, row_factory=dict_row)

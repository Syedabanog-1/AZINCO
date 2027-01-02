"""Ingestion worker (Step 1.8b): page limits, and how each outcome is reported."""

from __future__ import annotations

import io
import uuid
from dataclasses import dataclass, field
from typing import Any, cast

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from PIL import Image

from azinco_worker.ingestion import service
from azinco_worker.ingestion.adapters import (
    Job,
    PgDocuments,
    PgTaskStates,
    RunQueue,
    StoredArtefacts,
)
from azinco_worker.ingestion.agent import EXTRACT_TASK, DocumentPages
from azinco_worker.ingestion.mock import (
    MemoryDocuments,
    MemoryTaskStates,
    mock_extraction,
    mock_ingestion_gateway,
)
from azinco_worker.ingestion.pages import MAX_PAGES, UnreadableFileError, to_pages
from azinco_worker.ocr.engines import MockEngine, OcrEngine, TesseractEngine
from tests.test_ingestion import DOC, SHA, Broken


def image_file(fmt: str, pages: int = 1, size: tuple[int, int] = (300, 400)) -> bytes:
    frames = [Image.new("RGB", size, (250, 250, 250 - i % 50)) for i in range(pages)]
    out = io.BytesIO()
    more: dict[str, Any] = {"save_all": True, "append_images": frames[1:]} if pages > 1 else {}
    frames[0].save(out, format=fmt, **more)
    return out.getvalue()


@pytest.mark.parametrize(
    ("kind", "fmt", "pages"),
    [
        ("application/pdf", "PDF", 1),
        ("application/pdf", "PDF", 3),
        ("image/png", "PNG", 1),
        ("image/jpeg", "JPEG", 1),
        ("image/tiff", "TIFF", 2),
    ],
)
def test_files_become_png_pages(kind: str, fmt: str, pages: int) -> None:
    result = to_pages(kind, image_file(fmt, pages))
    assert len(result) == pages and all(p.startswith(b"\x89PNG") for p in result)


@pytest.mark.parametrize(
    ("kind", "data"),
    [
        ("application/pdf", b"%PDF-1.7 broken"),
        ("application/pdf", image_file("PDF", MAX_PAGES + 1)),
        ("image/png", b"\x89PNG\r\n\x1a\n broken"),
        ("image/png", image_file("PNG", size=(10, 10))),
        ("text/csv", b"a,b"),
    ],
)
def test_files_outside_the_limits_are_refused(kind: str, data: bytes) -> None:
    with pytest.raises(UnreadableFileError):
        to_pages(kind, data)


@dataclass
class FakeQueue:
    job: Job | None
    results: list[tuple[str, str | None, dict[str, Any] | None]] = field(default_factory=list)

    def claim(self) -> Job | None:
        return self.job

    def finish(
        self,
        job: Job,
        outcome: str,
        *,
        failure: str | None = None,
        extraction: dict[str, Any] | None = None,
    ) -> str:
        self.results.append((outcome, failure, extraction))
        return outcome


@dataclass
class DictStore:
    items: dict[str, bytes] = field(default_factory=dict)

    def read(self, key: str, version: str | None) -> bytes:
        return self.items[key]

    def write(self, key: str, data: bytes) -> None:
        self.items[key] = data


class Setup:
    def __init__(
        self, engine: OcrEngine | None = None, state: str = "in_escrow", attached: bool = True
    ) -> None:
        self.job = Job(*(uuid.uuid4() for _ in range(5)))
        self.queue = FakeQueue(self.job)
        self.store = DictStore()
        self.gateway, self.provider = mock_ingestion_gateway()
        j = self.job
        docs = {(j.tenant_id, j.task_id, j.document_id): DocumentPages(SHA, (b"p",))}
        self.worker = service.Worker(
            queue=cast(RunQueue, self.queue),
            tasks=cast(PgTaskStates, MemoryTaskStates({(j.tenant_id, j.task_id): state})),
            documents=cast(PgDocuments, MemoryDocuments(docs if attached else {})),
            artefacts=StoredArtefacts(self.store),
            engine=engine or MockEngine(DOC),
            new_gateway=lambda: self.gateway,
            checkpointer=InMemorySaver(),
        )


def test_a_read_document_is_reported_with_its_extraction() -> None:
    s = Setup()
    assert s.worker.run_one() is True
    [(outcome, failure, extraction)] = s.queue.results
    assert outcome == "awaiting_review" and failure is None
    assert extraction is not None and extraction["document_id"] == str(s.job.document_id)
    [key] = s.store.items
    assert key.startswith(f"t/{s.job.tenant_id}/derived/ocr/")


def test_an_unreadable_document_is_reported_for_manual_entry() -> None:
    s = Setup(engine=Broken())
    s.worker.run_one()
    assert s.queue.results == [("manual_entry", "ocr_failed", None)]


@pytest.mark.parametrize(
    ("setup", "failure"),
    [
        ({"state": "in_review"}, "task_not_active"),
        ({"attached": False}, "document_unavailable"),
    ],
)
def test_nothing_is_read_for_a_closed_task_or_a_detached_document(
    setup: dict[str, Any], failure: str
) -> None:
    s = Setup(**setup)
    s.worker.run_one()
    assert s.queue.results == [("failed", failure, None)] and s.provider.calls == []


def test_trouble_is_retried_from_the_checkpoint_and_its_message_is_not_recorded() -> None:
    s = Setup()

    def down(_prompt: Any) -> str:
        raise ConnectionError("provider said: SYN-12345")

    s.provider.register(EXTRACT_TASK, down)
    s.worker.run_one()
    assert s.queue.results == [("retry", "ConnectionError", None)]
    s.provider.register(EXTRACT_TASK, mock_extraction)
    s.worker.run_one()
    assert s.queue.results[1][0] == "awaiting_review"


def test_an_already_read_document_is_reported_again_without_another_model_call() -> None:
    s = Setup()
    s.worker.run_one()
    s.worker.run_one()  # the process died between reading and reporting
    assert s.queue.results[0] == s.queue.results[1] and len(s.provider.calls) == 1


def test_an_empty_queue_is_idle() -> None:
    s = Setup()
    s.queue.job = None
    assert s.worker.run_one() is False


def test_the_mock_model_is_refused_outside_local_and_ci(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AZINCO_ENV", "production")
    with pytest.raises(service.NotForThisEnvironmentError):
        service.main(["--once"])


def test_a_pdf_goes_through_real_ocr() -> None:
    try:
        engine = TesseractEngine("eng")
    except Exception:
        pytest.skip("tesseract is not installed")
    from azinco_worker.goldens.model import Difficulty, Expected, ExpectedFields, Item, sha256
    from azinco_worker.ocr.render import render_item

    item = Item(
        item_id="pdf-0001",
        doc_type="purchase_invoice",
        language="en",
        jurisdiction="PK",
        business_type="retail_shop",
        difficulty=Difficulty.CLEAN,
        document=DOC,
        document_sha256=sha256(DOC),
        expected=Expected(account_code="5000", fields=ExpectedFields()),
    )
    out = io.BytesIO()
    Image.open(io.BytesIO(render_item(item))).convert("RGB").save(out, "PDF", resolution=150)
    [page] = to_pages("application/pdf", out.getvalue())
    text = engine.recognize(page).text
    assert "SYN-12345" in text and "2,301.50" in text

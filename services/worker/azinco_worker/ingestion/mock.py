"""[MOCK] in-memory ports and a scripted model for tests and golden-set runs.

`mock_extraction` stands in for a model: it reads the fenced text with fixed patterns that fit the
synthetic invoices. Scores obtained with it measure the pipeline (OCR, evidence, arithmetic,
flags), NOT the quality of any real model.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field

from azinco_worker.gateway import MockProvider, ModelGateway, RenderedPrompt, Route
from azinco_worker.gateway.core import FENCE_CLOSE, FENCE_OPEN
from azinco_worker.ingestion.agent import (
    EXTRACT_TASK,
    DocumentPages,
    DocumentUnavailableError,
)
from azinco_worker.ocr.fields import read_fields

_ROW = re.compile(
    r"^\s*(?P<d>.+?)\s*[|¦]\s*qty\s+(?P<q>[\d,]+)\s*[|¦]\s*unit\s+(?P<u>[\d,]+\.\d{2})"
    r"\s*[|¦]\s*(?P<a>[\d,]+\.\d{2})\s*$",
    re.IGNORECASE | re.MULTILINE,
)


def mock_extraction(prompt: RenderedPrompt) -> Mapping[str, object]:
    text = prompt.user.split(FENCE_OPEN, 1)[1].rsplit(FENCE_CLOSE, 1)[0]
    return {
        "doc_type": "purchase_invoice",
        "doc_type_confidence": 0.9,
        "fields": [
            {"name": k, "printed": v, "confidence": 0.95} for k, v in read_fields(text).items()
        ],
        "lines": [
            {
                "description": m["d"],
                "quantity": m["q"],
                "unit_price": m["u"],
                "amount": m["a"],
                "confidence": 0.95,
            }
            for m in _ROW.finditer(text)
        ],
    }


def mock_ingestion_gateway() -> tuple[ModelGateway, MockProvider]:
    provider = MockProvider()
    provider.register(EXTRACT_TASK, mock_extraction)
    gateway = ModelGateway(
        providers={"mock": provider},
        routes={"default": Route(provider="mock", model="extraction-fixture")},
    )
    return gateway, provider


@dataclass
class MemoryTaskStates:
    states: dict[tuple[uuid.UUID, uuid.UUID], str] = field(default_factory=dict)

    def state_of(self, tenant_id: uuid.UUID, task_id: uuid.UUID) -> str | None:
        return self.states.get((tenant_id, task_id))


@dataclass
class MemoryDocuments:
    items: dict[tuple[uuid.UUID, uuid.UUID, uuid.UUID], DocumentPages] = field(default_factory=dict)

    def load(
        self, tenant_id: uuid.UUID, task_id: uuid.UUID, document_id: uuid.UUID
    ) -> DocumentPages:
        try:
            return self.items[tenant_id, task_id, document_id]
        except KeyError:
            raise DocumentUnavailableError("document not available") from None


@dataclass
class MemoryArtefacts:
    items: dict[tuple[uuid.UUID, str], str] = field(default_factory=dict)

    def put(self, tenant_id: uuid.UUID, key: str, data: str) -> None:
        self.items[tenant_id, key] = data

    def get(self, tenant_id: uuid.UUID, key: str) -> str:
        return self.items[tenant_id, key]

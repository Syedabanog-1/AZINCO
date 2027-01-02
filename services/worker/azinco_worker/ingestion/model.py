"""Typed contracts of the Document Ingestion Agent (Step 1.8, ADR-0028; BS §7.3(3), §8.3).

Two kinds of data are kept apart on purpose:

* `ExtractionProposal` - what a model may return: text **as printed** plus a score. Never trusted.
* `ExtractedField`     - what the agent reports: a value parsed by code from words the OCR engine
  found on the page, with the page and box. A proposal with no such words yields no value.
"""

from __future__ import annotations

import re
import uuid
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from azinco_worker.ocr.model import BBox, Unit

DocType = Literal[
    "purchase_invoice",
    "sales_invoice",
    "utility_bill",
    "rent_invoice",
    "receipt",
    "credit_note",
    "debit_note",
    "bank_statement",
    "other",
]
HEADER_FIELDS = ("invoice_number", "invoice_date", "supplier", "currency", "total")
HeaderField = Literal["invoice_number", "invoice_date", "supplier", "currency", "total"]
FieldPath = Annotated[
    str,
    StringConstraints(
        pattern=r"^(invoice_number|invoice_date|supplier|currency|total"
        r"|lines\[\d{1,3}\]\.(description|quantity|unit_price|amount))$"
    ),
]
Printed = Annotated[str, StringConstraints(min_length=1, max_length=200)]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --- what a model may return ----------------------------------------------------------------


class ProposedField(_Strict):
    name: HeaderField
    printed: Printed  # exactly as printed in the document
    confidence: Unit


class ProposedLine(_Strict):
    description: Printed
    quantity: Printed
    unit_price: Printed
    amount: Printed
    confidence: Unit


class ExtractionProposal(_Strict):
    doc_type: DocType
    doc_type_confidence: Unit
    fields: Annotated[tuple[ProposedField, ...], Field(max_length=len(HEADER_FIELDS))]
    lines: Annotated[tuple[ProposedLine, ...], Field(max_length=200)] = ()

    @model_validator(mode="after")
    def _one_value_per_field(self) -> Self:
        names = [f.name for f in self.fields]
        if len(names) != len(set(names)):
            raise ValueError("each header field may be proposed once")
        return self


# --- what the agent reports -----------------------------------------------------------------

# How the two readings (fixed rules, model) relate. "human" = entered by the reviewer.
Reading = Literal["agreed", "rules_only", "model_only", "conflict", "human"]


class ExtractedField(_Strict):
    path: FieldPath
    value: str  # canonical text: ISO date, plain decimal, ISO 4217 code, or the printed name
    reading: Reading
    confidence: Unit | None  # lowest of the engine and model scores; NOT calibrated (BS §7.4)
    source_text: str | None  # the words on the page; None only for reading="human"
    page: Annotated[int, Field(ge=1)] | None
    bbox: BBox | None

    @model_validator(mode="after")
    def _evidence(self) -> Self:
        missing = self.source_text is None or self.page is None or self.bbox is None
        if missing and self.reading != "human":
            raise ValueError("a machine-read value needs source text, page and box")
        return self


FlagCode = Literal[
    "field_missing",  # a required header field could not be read
    "evidence_missing",  # the model proposed text that is not on the page: value dropped
    "readings_conflict",  # rules and model read different values: the rules value is kept
    "line_arithmetic",  # quantity x unit price differs from the line amount
    "totals_mismatch",  # the lines do not add up to the printed total
    "totals_not_checked",  # lines or total missing, so the sum could not be checked
    "low_confidence",  # a field is below the review threshold
    "suspected_prompt_injection",  # the document contains instruction-like text (BS §8.5)
]


class Flag(_Strict):
    code: FlagCode
    path: str | None = None
    detail: Annotated[str, Field(max_length=300)] = ""


class Extraction(_Strict):
    idempotency_key: Sha256
    document_id: uuid.UUID
    document_sha256: Sha256
    engine_id: str
    engine_version: str
    model: str
    prompt_version: str
    model_call_id: str
    pages: Annotated[int, Field(ge=1)]
    doc_type: DocType
    doc_type_confidence: Unit
    fields: tuple[ExtractedField, ...]
    flags: tuple[Flag, ...]

    def value(self, path: str) -> str | None:
        return next((f.value for f in self.fields if f.path == path), None)


# --- what a person decides ------------------------------------------------------------------


class Correction(_Strict):
    path: FieldPath
    value: Printed


class ExtractionDecision(_Strict):
    """Decision of an authenticated reviewer. The API verifies identity, MFA and licence first."""

    reviewer_id: uuid.UUID
    decision: Literal["accept", "reject"]
    corrections: Annotated[tuple[Correction, ...], Field(max_length=500)] = ()
    comment: Annotated[str, Field(max_length=1000)] | None = None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        paths = [c.path for c in self.corrections]
        if len(paths) != len(set(paths)):
            raise ValueError("a field may be corrected once per decision")
        if self.decision == "reject" and self.corrections:
            raise ValueError("a rejected extraction cannot carry corrections")
        return self


LINE_PATH = re.compile(r"^lines\[(\d+)\]\.(description|quantity|unit_price|amount)$")

"""Quote arithmetic (Base Standard §9.2; ADR-0026). Deterministic code; no model involved.

The Base Standard gives no prices (GAP-PAY-01): the Platform Admin enters each line's quantity and
unit price. This module computes every amount: line = quantity x unit price, rounded to 2 decimal
places half-up; subtotal = sum of lines; advance = subtotal x advance % / 100, rounded the same
way. The database recomputes and refuses a quote whose figures differ.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

CENT = Decimal("0.01")
PricingModel = Literal["per_document", "fixed_fee", "retainer_volume"]
PRICING_TITLES = {
    "per_document": "Per-document tiers",
    "fixed_fee": "Fixed-fee package",
    "retainer_volume": "Monthly retainer by volume band",
}
Qty = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=4)]
Price = Annotated[Decimal, Field(ge=0, max_digits=16, decimal_places=4)]


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


class QuoteLineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str = Field(min_length=3, max_length=200)
    quantity: Qty
    unit_price: Price


class ComplexityFactors(BaseModel):
    """The §9.2 complexity factors, recorded with the quote so the price can be explained."""

    model_config = ConfigDict(extra="forbid")

    document_count: int = Field(default=0, ge=0, le=1_000_000)
    bank_accounts: int = Field(default=0, ge=0, le=1000)
    entities: int = Field(default=1, ge=1, le=1000)
    foreign_currency: bool = False
    payroll: bool = False
    inventory: bool = False
    backlog_months: int = Field(default=0, ge=0, le=120)
    rush: bool = False


class QuoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pricing_model: PricingModel
    lines: list[QuoteLineIn] = Field(min_length=1, max_length=50)
    factors: ComplexityFactors = Field(default_factory=ComplexityFactors)
    includes: str = Field(min_length=10, max_length=2000)
    requote_triggers: str = Field(min_length=10, max_length=2000)
    valid_until: date
    change_request_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _dates(self) -> QuoteIn:
        today = datetime.now(UTC).date()
        if self.valid_until < today or (self.valid_until - today).days > 90:
            raise ValueError("a quote is valid for up to 90 days from today")
        return self


def compute(lines: list[QuoteLineIn], advance_percent: Decimal | None) -> dict[str, Any]:
    out_lines = []
    subtotal = Decimal("0")
    for line in lines:
        amount = money(line.quantity * line.unit_price)
        subtotal += amount
        out_lines.append(
            {
                "description": " ".join(line.description.split()),
                "quantity": str(line.quantity),
                "unit_price": str(line.unit_price),
                "amount": str(amount),
            }
        )
    subtotal = money(subtotal)
    advance = None if advance_percent is None else money(subtotal * advance_percent / 100)
    return {"lines": out_lines, "subtotal": subtotal, "advance_amount": advance}


def quote_sha256(content: dict[str, Any]) -> str:
    """Fingerprint of what the client is shown and accepts."""
    return hashlib.sha256(
        json.dumps(content, sort_keys=True, default=str, separators=(",", ":")).encode()
    ).hexdigest()

"""Deterministic field reader for the OCR trial (baseline; not the Phase 1 extraction agent).

It reads invoice number, date, supplier, currency and total from OCR text with fixed rules, so
the trial measures the OCR engine and not a model. In Phase 1 the Document Ingestion Agent
extracts fields through the Model Gateway; its numbers are still re-checked in code (BS §8.1).

Dates written as dd/mm/yyyy are read day-first (PK and UK convention). Amounts are returned as
strings with two decimals - never floats.
"""

from __future__ import annotations

import re
from datetime import date

# Scan specks often come out as stray quote marks next to labels and numbers ("TOTAL' PAYABLE",
# "GBP'83429.88"). The patterns tolerate them around labels; values are never rewritten.
_Q = r"[\'\u2018\u2019`\"]*"

_NUMBER = re.compile(r"invoice\s*no\.?\s*[:;.]?\s*([A-Z0-9][A-Z0-9\-]{2,})", re.IGNORECASE)
_DATE = re.compile(r"date\s*[:;.]?\s*(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4})", re.IGNORECASE)
_SUPPLIER = re.compile(rf"^\s*{_Q}\s*from\s*[:;.]?\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE)
_CURRENCY = re.compile(r"currency\s*[:;.]?\s*([A-Z]{3})\b", re.IGNORECASE)
_TOTAL = re.compile(
    rf"(?:total(?:{_Q}\s+payable)?|amount\s+due|amt\s+due){_Q}\s*[:;.]?\s*([A-Z]{{3}})?{_Q}\s*"
    r"([0-9][0-9,]*\.[0-9]{2})",
    re.IGNORECASE,
)


def _iso(raw: str) -> str | None:
    try:
        if "-" in raw:
            return date.fromisoformat(raw).isoformat()
        d, m, y = (int(p) for p in raw.split("/"))
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def read_fields(text: str) -> dict[str, str]:
    """Return only the fields found; a missing field is simply absent."""
    out: dict[str, str] = {}
    if m := _NUMBER.search(text):
        out["invoice_number"] = m.group(1).upper()
    if (m := _DATE.search(text)) and (iso := _iso(m.group(1))):
        out["invoice_date"] = iso
    if m := _SUPPLIER.search(text):
        out["supplier"] = re.sub(r"\s+", " ", m.group(1))
    if m := _CURRENCY.search(text):
        out["currency"] = m.group(1).upper()
    totals = _TOTAL.findall(text)
    if totals:  # the last total on the page is the amount payable
        cur, amount = totals[-1]
        out["total"] = amount.replace(",", "")
        if cur and "currency" not in out:
            out["currency"] = cur.upper()
    return out

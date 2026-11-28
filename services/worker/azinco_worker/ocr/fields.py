"""Deterministic field reader for the OCR trial (baseline; not the Phase 1 extraction agent).

It reads invoice number, date, supplier, currency and total from OCR text with fixed rules, so
the trial measures the OCR engine and not a model. In Phase 1 the Document Ingestion Agent
extracts fields through the Model Gateway; its numbers are still re-checked in code (BS §8.1).

English and Urdu labels are understood. Before reading, the text is normalised: invisible
direction marks are removed, Urdu / Arabic-Indic digits become 0-9, and Arabic letter forms
that OCR engines sometimes emit (Arabic yeh, kaf, heh) become their Urdu forms. Dates written as
dd/mm/yyyy are read day-first (PK and UK convention). Amounts are returned as strings with two
decimals - never floats.
"""

from __future__ import annotations

import re
from datetime import date

# Scan specks often come out as stray quote marks next to labels and numbers ("TOTAL' PAYABLE",
# "GBP'83429.88"). The patterns tolerate them around labels; values are never rewritten.
_Q = r"[\'\u2018\u2019`\"]*"
_BIDI = re.compile(r"[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")
_DIGITS = str.maketrans(
    "\u06f0\u06f1\u06f2\u06f3\u06f4\u06f5\u06f6\u06f7\u06f8\u06f9\u0660\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669",
    "01234567890123456789",
)
_LETTERS = str.maketrans(
    {"\u064a": "\u06cc", "\u0649": "\u06cc", "\u0643": "\u06a9", "\u0647": "\u06c1"}
)

_NUMBER = re.compile(
    r"(?:invoice\s*no\.?|بل\s*نمبر|انوائس\s*نمبر)\s*[:;.]?\s*([A-Z0-9][A-Z0-9\-]{2,})",
    re.IGNORECASE,
)
_DATE = re.compile(
    r"(?:date|تاریخ)\s*[:;.]?\s*(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4})", re.IGNORECASE
)
_SUPPLIER = re.compile(
    rf"^\s*{_Q}\s*(?:from|منجانب)\s*[:;.]?\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE
)
_CURRENCY = re.compile(r"(?:currency|کرنسی)\s*[:;.]?\s*([A-Z]{3})\b", re.IGNORECASE)
# Right-to-left lines are sometimes emitted in visual order: value first, Urdu label last.
_CURRENCY_RTL = re.compile(r"\b(?-i:([A-Z]{3}))[ \t]*کرنسی", re.IGNORECASE)
_TOTAL_LABEL = (
    rf"(?:total(?:{_Q}\s+payable)?|amount\s+due|amt\s+due"
    r"|کل\s*واجب\s*الادا|واجب\s*الادا\s*رقم|کل\s*رقم)"
)
_URDU_TOTAL_LABEL = r"(?:کل\s*واجب\s*الادا|واجب\s*الادا\s*رقم|کل\s*رقم)"
_TOTAL_RTL = re.compile(
    r"(?:\b(?-i:([A-Z]{3}))[ \t]*)?([0-9][0-9,]*\.[0-9]{2})(?:[ \t]*(?-i:([A-Z]{3}))\b)?[ \t]*"
    rf"{_URDU_TOTAL_LABEL}",
    re.IGNORECASE,
)
_TOTAL = re.compile(
    rf"{_TOTAL_LABEL}{_Q}\s*[:;.]?\s*(?:(?-i:([A-Z]{{3}})){_Q}[ \t]*)?([0-9][0-9,]*\.[0-9]{{2}})"
    r"(?:[ \t]*(?-i:([A-Z]{3}))\b)?",
    re.IGNORECASE,
)


def normalise_ocr_text(text: str) -> str:
    return _BIDI.sub("", text).translate(_DIGITS).translate(_LETTERS)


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
    text = normalise_ocr_text(text)
    out: dict[str, str] = {}
    if m := _NUMBER.search(text):
        out["invoice_number"] = m.group(1).upper()
    if (m := _DATE.search(text)) and (iso := _iso(m.group(1))):
        out["invoice_date"] = iso
    if m := _SUPPLIER.search(text):
        out["supplier"] = re.sub(r"\s+", " ", m.group(1))
    if m := _CURRENCY.search(text) or _CURRENCY_RTL.search(text):
        out["currency"] = m.group(1).upper()
    found = [*_TOTAL.finditer(text), *_TOTAL_RTL.finditer(text)]
    if found:  # the last total on the page is the amount payable
        before, amount, after = max(found, key=lambda m: m.start()).groups()
        out["total"] = amount.replace(",", "")
        cur = before or after
        if cur and "currency" not in out:
            out["currency"] = cur.upper()
    return out

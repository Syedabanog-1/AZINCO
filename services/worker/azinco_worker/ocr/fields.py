"""Deterministic field reader for the OCR trial (baseline; not the Phase 1 extraction agent).

It reads invoice number, date, supplier, currency and total from OCR text with fixed rules, so
the trial measures the OCR engine and not a model. In Phase 1 the Document Ingestion Agent
extracts fields through the Model Gateway; its numbers are still re-checked in code (BS §8.1).

English and Urdu labels are understood, in logical order ("label: value") and in the visual
order some engines emit for right-to-left lines ("value : label"). Before reading, the text is
normalised: invisible direction marks are removed, Urdu / Arabic-Indic digits become 0-9, and
Arabic letter forms that OCR engines sometimes emit (Arabic yeh, kaf, heh) become their Urdu
forms. Dates written as dd/mm/yyyy are read day-first (PK and UK convention). Amounts are
returned as strings with two decimals - never floats.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from datetime import date

# Scan specks often come out as stray quote marks next to labels and numbers ("TOTAL' PAYABLE",
# "GBP'83429.88"). The patterns tolerate them around labels; values are never rewritten.
_Q = r"[\'\u2018\u2019`\"]*"
_BIDI = re.compile(r"[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")
# Arabic-script vowel marks (harakat) and the superscript alef are optional in printed Urdu and
# often added or dropped by OCR; names are compared without them.
_HARAKAT = re.compile(r"[\u064b-\u065f\u0670]")
_DIGITS = str.maketrans(
    "\u06f0\u06f1\u06f2\u06f3\u06f4\u06f5\u06f6\u06f7\u06f8\u06f9\u0660\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669",
    "01234567890123456789",
)
_LETTERS = str.maketrans(
    {"\u064a": "\u06cc", "\u0649": "\u06cc", "\u0643": "\u06a9", "\u0647": "\u06c1"}
)

_NUMBER = re.compile(
    r"(?:invoice\s*no\.?|بل\s*نمبر|انوائس\s*نمبر)[ \t]*[:;.]?[ \t]*([A-Z0-9][A-Z0-9\-]{2,})",
    re.IGNORECASE,
)
# Right-to-left lines in visual order: value first, then an optional colon, then the Urdu label.
_NUMBER_RTL = re.compile(
    r"\b([A-Z0-9][A-Z0-9\-]{2,})[ \t]*[:;.]?[ \t]*(?:بل\s*نمبر|انوائس\s*نمبر)", re.IGNORECASE
)
_DATE = re.compile(
    r"(?:date|تاریخ)[ \t]*[:;.]?[ \t]*(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4})", re.IGNORECASE
)
_SUPPLIER = re.compile(
    rf"^\s*{_Q}\s*(?:from|من\s?جا?ن?ب)\s*[:;.]?\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE
)
_CURRENCY = re.compile(r"(?:currency|کرنسی)[ \t]*[:;.]?[ \t]*([A-Z]{3})\b", re.IGNORECASE)
# Right-to-left lines are sometimes emitted in visual order: value first, Urdu label last.
_CURRENCY_RTL = re.compile(r"\b(?-i:([A-Z]{3}))[ \t]*[:;.]?[ \t]*کرنسی", re.IGNORECASE)
_TOTAL_LABEL = (
    rf"(?:total(?:{_Q}\s+payable)?|amount\s+due|amt\s+due"
    r"|کل\s*واجب\s*الادا|واجب\s*الادا\s*رقم|کل\s*رقم)"
)
_URDU_TOTAL_LABEL = r"(?:کل\s*واجب\s*الادا|واجب\s*الادا\s*رقم|کل\s*رقم)"
_TOTAL_RTL = re.compile(
    r"(?:\b(?-i:([A-Z]{3}))[ \t]*)?([0-9][0-9,]*\.[0-9]{2})(?:[ \t]*(?-i:([A-Z]{3}))\b)?[ \t]*"
    rf"[:;.]?[ \t]*{_URDU_TOTAL_LABEL}",
    re.IGNORECASE,
)
_TOTAL = re.compile(
    rf"{_TOTAL_LABEL}{_Q}\s*[:;.]?\s*(?:(?-i:([A-Z]{{3}})){_Q}[ \t]*)?([0-9][0-9,]*\.[0-9]{{2}})"
    r"(?:[ \t]*(?-i:([A-Z]{3}))\b)?",
    re.IGNORECASE,
)


def normalise_ocr_text(text: str) -> str:
    return _HARAKAT.sub("", _BIDI.sub("", text)).translate(_DIGITS).translate(_LETTERS)


def _iso(raw: str) -> str | None:
    try:
        if "-" in raw:
            return date.fromisoformat(raw).isoformat()
        d, m, y = (int(p) for p in raw.split("/"))
        return date(y, m, d).isoformat()
    except ValueError:
        return None


# Label-free fallbacks, used only when a field's label could not be read. They rely on shapes
# common to invoices in any language - a document number like ABC-12345, a date, an ISO 4217
# currency code, and an amount written after a currency code - and apply equally to every engine.
_ISO_CURRENCIES = "PKR|USD|GBP|EUR|AED|SAR|CAD|AUD|INR|CNY|JPY|CHF"
_DOC_NUMBER = re.compile(r"(?<![A-Z0-9])([A-Z]{2,5}-[0-9]{3,})(?![0-9])")
# OCR engines often add spaces, "_", commas or quotes around date separators: "28/05,_/2026".
_SEP = r"[ \t_,.'\"]*/[ \t_,.'\"]*"
_LOOSE_DATE = re.compile(
    rf"(?<![0-9])([0-9]{{1,2}}){_SEP}([0-9]{{1,2}}){_SEP}([0-9]{{4}})(?![0-9])"
)
_ANY_CURRENCY = re.compile(rf"(?<![A-Z])({_ISO_CURRENCIES})(?![A-Z])")
_CURRENCY_AMOUNT = re.compile(
    rf"(?<![A-Z])({_ISO_CURRENCIES})[ \t]*([0-9][0-9,]*\.[0-9]{{2}})(?![0-9])"
)


_FIELD_NAMES = ("invoice_number", "invoice_date", "supplier", "currency", "total")


def read_fields_voted(texts: Sequence[str]) -> dict[str, str]:
    """Read fields from several readings of one page and vote per field.

    A value found in at least two readings wins; otherwise the value from the earliest reading
    that has one is used. With a single reading this is exactly `read_fields`.
    """
    reads = [read_fields(t) for t in texts]
    out: dict[str, str] = {}
    for name in _FIELD_NAMES:
        values = [r[name] for r in reads if name in r]
        if values:
            top, count = Counter(values).most_common(1)[0]
            out[name] = top if count >= 2 else values[0]
    return out


def read_fields(text: str) -> dict[str, str]:
    """Return only the fields found; a missing field is simply absent."""
    text = normalise_ocr_text(text)
    out: dict[str, str] = {}
    if m := _NUMBER.search(text) or _NUMBER_RTL.search(text):
        out["invoice_number"] = m.group(1).upper()
    if (m := _DATE.search(text)) and (iso := _iso(m.group(1))):
        out["invoice_date"] = iso
    if m := _SUPPLIER.search(text):
        # Table rules ("|") and stray end punctuation are not part of a name.
        name = re.sub(r"\s+", " ", m.group(1).replace("|", " ")).strip(" .:;,")
        if name:
            out["supplier"] = name
    if m := _CURRENCY.search(text) or _CURRENCY_RTL.search(text):
        out["currency"] = m.group(1).upper()
    found = [*_TOTAL.finditer(text), *_TOTAL_RTL.finditer(text)]
    if found:  # the last total on the page is the amount payable
        before, amount, after = max(found, key=lambda m: m.start()).groups()
        out["total"] = amount.replace(",", "")
        cur = before or after
        if cur and "currency" not in out:
            out["currency"] = cur.upper()
    _fill_without_labels(text, out)
    return out


def _fill_without_labels(text: str, out: dict[str, str]) -> None:
    if "invoice_number" not in out and (m := _DOC_NUMBER.search(text)):
        out["invoice_number"] = m.group(1)
    if "invoice_date" not in out:
        for m in _LOOSE_DATE.finditer(text):
            if iso := _iso("/".join(m.groups())):
                out["invoice_date"] = iso
                break
    amounts = list(_CURRENCY_AMOUNT.finditer(text))
    if "total" not in out and amounts:  # the last "CUR amount" on the page is the amount payable
        out["total"] = amounts[-1].group(2).replace(",", "")
        out.setdefault("currency", amounts[-1].group(1))
    if "currency" not in out and (m := _ANY_CURRENCY.search(text)):
        out["currency"] = m.group(1)

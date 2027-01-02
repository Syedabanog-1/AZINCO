"""Find a proposed value among the OCR words and parse it in code (BS §7.3(3), §8.1; PI §5.3).

Nothing a model returns becomes a value directly. Its text is reduced to a canonical form, the
same reduction is applied to runs of words the OCR engine placed on the page, and only an equal
run counts as evidence. The reported value, source text, page and box all come from that run.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Literal

from azinco_worker.ocr.fields import normalise_ocr_text
from azinco_worker.ocr.model import BBox, Word

Kind = Literal["code", "date", "name", "currency", "money", "quantity"]
KIND_OF: dict[str, Kind] = {
    "invoice_number": "code",
    "invoice_date": "date",
    "supplier": "name",
    "currency": "currency",
    "total": "money",
    "description": "name",
    "quantity": "quantity",
    "unit_price": "money",
    "amount": "money",
}
_EDGE = " \t.,:;|¦'\"`\u2018\u2019\u201c\u201d"
_MAX_RUN: dict[Kind, int] = {
    "code": 2,
    "date": 3,
    "name": 16,
    "currency": 1,
    "money": 2,
    "quantity": 1,
}
_MONEY = re.compile(r"(?:([A-Z]{3})[\s'\"`\u2018\u2019]*)?((?:\d{1,3}(?:,\d{2,3})+|\d+)\.\d{2})")
_QUANTITY = re.compile(r"(?:\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d{1,4})?")
_CURRENCY = re.compile(r"([A-Z]{3})(?:[\s'\"`\u2018\u2019]*[\d,]+\.\d{2})?")
_CODE = re.compile(r"[A-Z0-9][A-Z0-9\-/]{1,39}")
_ISO = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_DMY = re.compile(r"(\d{1,2})\s*/\s*(\d{1,2})\s*/\s*(\d{4})")
MAX_MONEY = Decimal(10) ** 16  # NUMERIC(20,4)


@dataclass(frozen=True, slots=True)
class Evidence:
    value: str
    source_text: str
    page: int
    bbox: BBox
    confidence: float | None
    start: int  # index of the first word of the run
    end: int  # index after the last word


def canonical(kind: Kind, text: str) -> str | None:
    """The comparable form of a value, or None when the text is not of that kind."""
    raw = re.sub(r"\s+", " ", normalise_ocr_text(text)).strip(_EDGE)
    if not raw:
        return None
    if kind == "name":
        name = re.sub(r"\s+", " ", raw.replace("|", " ").replace("¦", " ")).strip(_EDGE)
        return name.casefold() or None
    if kind == "code":
        code = raw.upper().replace(" ", "")
        return code if _CODE.fullmatch(code) and any(c.isdigit() for c in code) else None
    if kind == "date":
        return _date(raw)
    if kind == "currency":
        m = _CURRENCY.fullmatch(raw)
        return m.group(1) if m else None
    if kind == "money":
        m = _MONEY.fullmatch(raw)
        return _decimal(m.group(2)) if m else None
    return _decimal(raw) if _QUANTITY.fullmatch(raw) else None


def _decimal(text: str) -> str | None:
    try:
        value = Decimal(text.replace(",", ""))
    except InvalidOperation:  # pragma: no cover - the patterns admit digits only
        return None
    return format(value, "f") if value < MAX_MONEY else None


def _date(raw: str) -> str | None:
    """ISO, or day-first dd/mm/yyyy (the PK and UK convention)."""
    try:
        if m := _ISO.fullmatch(raw):
            return date(int(m[1]), int(m[2]), int(m[3])).isoformat()
        if m := _DMY.fullmatch(raw):
            return date(int(m[3]), int(m[2]), int(m[1])).isoformat()
    except ValueError:
        return None
    return None


def locate(
    kind: Kind,
    target: str,
    words: Sequence[Word],
    *,
    start: int = 0,
    stop: int | None = None,
    last: bool = False,
) -> Evidence | None:
    """First (or last) shortest run of words whose canonical form equals `target`."""
    end = len(words) if stop is None else min(stop, len(words))
    found: Evidence | None = None
    for i in range(start, end):
        if not words[i].text.strip(_EDGE):
            continue  # a run never starts on punctuation or a table rule
        for j in range(i + 1, min(i + _MAX_RUN[kind], end) + 1):
            run = words[i:j]
            if run[-1].page != run[0].page:
                break
            if canonical(kind, " ".join(w.text for w in run)) == target:
                found = _evidence(kind, target, run, i, j)
                break
        if found is not None and not last:
            return found
    return found


def _evidence(kind: Kind, target: str, run: Sequence[Word], i: int, j: int) -> Evidence:
    source = " ".join(w.text for w in run)
    value = target
    if kind == "name":  # keep the printed spelling, not the case-folded comparison form
        value = re.sub(r"\s+", " ", source.replace("|", " ").replace("¦", " ")).strip(_EDGE)
    x0 = min(w.bbox.x for w in run)
    y0 = min(w.bbox.y for w in run)
    x1 = min(max(w.bbox.x + w.bbox.w for w in run), 1.0)
    y1 = min(max(w.bbox.y + w.bbox.h for w in run), 1.0)
    scores = [w.confidence for w in run if w.confidence is not None]
    return Evidence(
        value=value,
        source_text=source,
        page=run[0].page,
        bbox=BBox(x=x0, y=y0, w=max(x1 - x0, 0.0), h=max(y1 - y0, 0.0)),
        confidence=min(scores) if scores else None,
        start=i,
        end=j,
    )

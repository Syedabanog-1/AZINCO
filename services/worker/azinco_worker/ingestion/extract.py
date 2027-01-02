"""Combine the fixed-rule reading and the model proposal into evidence-backed fields and flags.

Pure code: no model call, no I/O. Arithmetic uses Decimal and only ever produces flags; a printed
figure is never corrected here (BS §8.1). Every document goes to the Reviewer whatever the flags
say (BS §8.8).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal

from azinco_worker.ingestion.evidence import KIND_OF, Evidence, canonical, locate
from azinco_worker.ingestion.model import (
    HEADER_FIELDS,
    LINE_PATH,
    ExtractedField,
    ExtractionProposal,
    Flag,
    ProposedField,
    ProposedLine,
    Reading,
)
from azinco_worker.ocr.fields import normalise_ocr_text, read_fields_voted
from azinco_worker.ocr.model import OcrResult, Word

CENTS = Decimal("0.01")
# [Recommended] review highlight only, not an automation threshold (those need calibration, §7.4).
LOW_CONFIDENCE = 0.80
_LINE_WINDOW = 60  # a table row's cells are searched within this many words

# Wording typical of text aimed at an AI system. A match only raises a flag for the Reviewer; the
# protection itself is structural (fenced data, strict schema, evidence check, human approval).
_INJECTION = re.compile(
    r"(?:ignore|disregard|forget|override)\b[^.\n]{0,40}"
    r"\b(?:instructions?|rules?|prompts?|guidelines?)"
    r"|you\s+are\s+now\s+(?:the|an?)\b"
    r"|(?:system|developer)\s+prompt"
    r"|\bmark\s+(?:\w+\s+){0,4}approved\b"
    r"|</?\s*untrusted_document"
    r"|(?:پچھلی|سابقہ|تمام)\s*ہدایات[^.\n]{0,40}نظر\s*انداز",
    re.IGNORECASE,
)


def suspected_injection(text: str) -> str | None:
    """The matched wording (shortened), or None."""
    m = _INJECTION.search(re.sub(r"\s+", " ", normalise_ocr_text(text)))
    return m.group(0)[:120] if m else None


def build_fields(
    ocr: OcrResult, proposal: ExtractionProposal
) -> tuple[tuple[ExtractedField, ...], tuple[Flag, ...]]:
    fields: list[ExtractedField] = []
    flags: list[Flag] = []
    rules = read_fields_voted([ocr.text, *ocr.alternatives])
    proposed: dict[str, ProposedField] = {f.name: f for f in proposal.fields}

    for name in HEADER_FIELDS:
        kind = KIND_OF[name]
        last = name == "total"  # the amount payable is the last one printed
        ours = _find(name, rules.get(name), ocr.words, last)
        cand = proposed.get(name)
        theirs = _find(name, cand.printed if cand else None, ocr.words, last)
        if cand is not None and theirs is None:
            flags.append(Flag(code="evidence_missing", path=name, detail="text not on the page"))
        chosen = ours or theirs
        if chosen is None:
            flags.append(Flag(code="field_missing", path=name))
            continue
        reading: Reading
        if ours and theirs:
            same = canonical(kind, ours.value) == canonical(kind, theirs.value)
            reading = "agreed" if same else "conflict"
        else:
            reading = "rules_only" if ours else "model_only"
        if reading == "conflict" and theirs is not None:
            flags.append(
                Flag(
                    code="readings_conflict",
                    path=name,
                    detail=f"other reading: {theirs.source_text}"[:300],
                )
            )
        model_score = cand.confidence if cand and theirs else None
        fields.append(_field(name, chosen, reading, model_score))

    cursor = 0
    for n, line in enumerate(proposal.lines):
        cells, cursor, missing = _line(n, line, ocr.words, cursor)
        fields.extend(cells)
        flags.extend(
            Flag(code="evidence_missing", path=p, detail="text not on the page") for p in missing
        )

    flags.extend(check_arithmetic(fields))
    flags.extend(
        Flag(code="low_confidence", path=f.path, detail=f"{f.confidence:.2f}")
        for f in fields
        if f.confidence is not None and f.confidence < LOW_CONFIDENCE
    )
    if hit := suspected_injection(ocr.text):
        flags.append(Flag(code="suspected_prompt_injection", detail=hit))
    return tuple(fields), tuple(flags)


def _find(name: str, text: str | None, words: Sequence[Word], last: bool) -> Evidence | None:
    kind = KIND_OF[name]
    target = canonical(kind, text) if text else None
    return locate(kind, target, words, last=last) if target else None


def _score(engine: float | None, model: float | None) -> float | None:
    scores = [s for s in (engine, model) if s is not None]
    return min(scores) if scores else None


def _field(path: str, ev: Evidence, reading: Reading, model: float | None) -> ExtractedField:
    return ExtractedField(
        path=path,
        value=ev.value,
        reading=reading,
        confidence=_score(ev.confidence, model),
        source_text=ev.source_text,
        page=ev.page,
        bbox=ev.bbox,
    )


def _line(
    n: int, line: ProposedLine, words: Sequence[Word], cursor: int
) -> tuple[list[ExtractedField], int, list[str]]:
    """Locate one row's cells in reading order, after the previous row."""
    cells: list[ExtractedField] = []
    missing: list[str] = []
    position, stop = cursor, None
    for name in ("description", "quantity", "unit_price", "amount"):
        path = f"lines[{n}].{name}"
        kind = KIND_OF[name]
        target = canonical(kind, getattr(line, name))
        ev = locate(kind, target, words, start=position, stop=stop) if target else None
        if ev is None:
            missing.append(path)
            continue
        cells.append(_field(path, ev, "model_only", line.confidence))
        position = ev.end
        stop = ev.start + _LINE_WINDOW if stop is None else stop
    return cells, position, missing


def check_arithmetic(fields: Sequence[ExtractedField]) -> list[Flag]:
    """quantity x unit price = amount per line, and the lines add up to the printed total."""
    rows: dict[int, dict[str, Decimal]] = {}
    for f in fields:
        if (m := LINE_PATH.match(f.path)) is None:
            continue
        row = rows.setdefault(int(m[1]), {})
        if m[2] != "description":
            row[m[2]] = Decimal(f.value)
    flags: list[Flag] = []
    for n, row in sorted(rows.items()):
        if {"quantity", "unit_price", "amount"} <= row.keys():
            expected = (row["quantity"] * row["unit_price"]).quantize(CENTS, ROUND_HALF_UP)
            if expected != row["amount"]:
                flags.append(
                    Flag(
                        code="line_arithmetic",
                        path=f"lines[{n}].amount",
                        detail=f"computed {expected}, printed {row['amount']}",
                    )
                )
    total = next((Decimal(f.value) for f in fields if f.path == "total"), None)
    if total is None or not rows or any("amount" not in r for r in rows.values()):
        flags.append(Flag(code="totals_not_checked", path="total"))
    else:
        added = sum((r["amount"] for r in rows.values()), Decimal(0))
        if added != total:
            flags.append(
                Flag(
                    code="totals_mismatch",
                    path="total",
                    detail=f"lines add up to {added}, printed total {total}",
                )
            )
    return flags

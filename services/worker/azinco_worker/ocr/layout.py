"""Turn region detections (polygon, text, confidence) into reading lines and word boxes.

Shared by the self-hosted engines (EasyOCR, PaddleOCR) that return text regions rather than words.
Regions are grouped into lines by vertical overlap and ordered left to right (visual order — the
field reader handles right-to-left Urdu lines in visual order). Each region is split into words
with proportional boxes so evidence links keep working (BS §7.3(3)).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

from azinco_worker.ocr.engines import OcrError
from azinco_worker.ocr.model import BBox, Word

# (polygon [[x, y], ...] in pixels, text, confidence 0..1)
Detection = tuple[Sequence[Sequence[float]], str, float]


@dataclass(frozen=True)
class _Region:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str
    confidence: float | None


def detections_to_text(
    detections: Iterable[Any], width: int, height: int
) -> tuple[str, tuple[Word, ...]]:
    """Reading-order text (lines joined by newlines) and normalised word boxes."""
    return lines_to_result(detections_to_lines(detections, width, height))


def detections_to_lines(detections: Iterable[Any], width: int, height: int) -> list[list[Word]]:
    """Words grouped into reading lines, each line ordered left to right."""
    regions = [r for d in detections if (r := _region(d, width, height)) is not None]
    return _layout(regions)


def lines_to_result(lines: list[list[Word]]) -> tuple[str, tuple[Word, ...]]:
    text = "\n".join(" ".join(w.text for w in line) for line in lines)
    return text, tuple(w for line in lines for w in line)


_LATINISH = re.compile(r"[A-Za-z0-9$]")
_MIN_SIMILARITY = 0.5
_MIN_COVERAGE = 0.7


def merge_latin(lines: list[list[Word]], latin_words: Sequence[Word]) -> list[list[Word]]:
    """Replace Latin-script and numeric words with the reading of a Latin-script recogniser.

    On each line, the primary reading's Latin/numeric words and the Latin reading's words that
    overlap them on the page form groups (a value one engine reads as one word may be two words in
    the other, e.g. "17/01/2026" and "17/01" "/2026"). A group takes the Latin reading only when it
    covers the same stretch of the line and reads similarly, so "$YN-16080:" becomes "SYN-16080:"
    but an unrelated or partial reading is never swapped in. Each Latin word is used at most once.
    """
    pool = [w for w in latin_words if _LATINISH.search(w.text)]
    used: set[int] = set()
    merged: list[list[Word]] = []
    for line in lines:
        prim = [i for i, w in enumerate(line) if _LATINISH.search(w.text)]
        cands = [
            j
            for j, w in enumerate(pool)
            if j not in used and any(_same_line(line[i], w) for i in prim)
        ]
        groups = _groups([line[i] for i in prim], [pool[j] for j in cands])
        replace: dict[int, Word | None] = {}
        for p_idx, l_idx in groups:
            p_words = [line[prim[k]] for k in p_idx]
            l_words = sorted((pool[cands[k]] for k in l_idx), key=lambda w: w.bbox.x)
            if not _agrees(p_words, l_words):
                continue
            used.update(cands[k] for k in l_idx)
            sep = "" if len(p_words) == 1 else " "
            first = min(prim[k] for k in p_idx)
            replace[first] = _union(l_words, sep, line[first].page)
            for k in p_idx:
                if prim[k] != first:
                    replace[prim[k]] = None
        out: list[Word] = []
        for i, word in enumerate(line):
            if i not in replace:
                out.append(word)
            elif (new := replace[i]) is not None:
                out.append(new)
        merged.append(out)
    return merged


def _groups(prim: list[Word], latin: list[Word]) -> list[tuple[list[int], list[int]]]:
    """Connected groups of primary and Latin words that overlap on the same line."""
    parent = list(range(len(prim) + len(latin)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    linked: set[int] = set()
    for i, p in enumerate(prim):
        for j, q in enumerate(latin):
            if _same_line(p, q) and _x_overlap(p, q) > 0:
                parent[find(i)] = find(len(prim) + j)
                linked.update((i, len(prim) + j))
    found: dict[int, tuple[list[int], list[int]]] = {}
    for n in sorted(linked):
        g = found.setdefault(find(n), ([], []))
        (g[0] if n < len(prim) else g[1]).append(n if n < len(prim) else n - len(prim))
    return [g for g in found.values() if g[0] and g[1]]


def _agrees(prim: list[Word], latin: list[Word]) -> bool:
    p0 = min(w.bbox.x for w in prim)
    p1 = max(w.bbox.x + w.bbox.w for w in prim)
    l0 = min(w.bbox.x for w in latin)
    l1 = max(w.bbox.x + w.bbox.w for w in latin)
    covered = (min(p1, l1) - max(p0, l0)) / ((p1 - p0) or 1e-9)
    p_text = "".join(w.text for w in sorted(prim, key=lambda w: w.bbox.x))
    l_text = "".join(w.text for w in latin)
    similar = SequenceMatcher(None, p_text, l_text).ratio() >= _MIN_SIMILARITY
    return covered >= _MIN_COVERAGE and len(l_text) >= 0.8 * len(p_text) and similar


def _union(words: list[Word], sep: str, page: int) -> Word:
    x0 = min(w.bbox.x for w in words)
    y0 = min(w.bbox.y for w in words)
    x1 = max(w.bbox.x + w.bbox.w for w in words)
    y1 = max(w.bbox.y + w.bbox.h for w in words)
    confs = [w.confidence for w in words if w.confidence is not None]
    return Word(
        text=sep.join(w.text for w in words),
        page=page,
        bbox=BBox(x=x0, y=y0, w=x1 - x0, h=y1 - y0),
        confidence=min(confs) if confs else None,
    )


def _x_overlap(a: Word, b: Word) -> float:
    return min(a.bbox.x + a.bbox.w, b.bbox.x + b.bbox.w) - max(a.bbox.x, b.bbox.x)


def _same_line(a: Word, b: Word) -> bool:
    top = max(a.bbox.y, b.bbox.y)
    bottom = min(a.bbox.y + a.bbox.h, b.bbox.y + b.bbox.h)
    shortest = min(a.bbox.h, b.bbox.h) or 1e-9
    return (bottom - top) / shortest > 0.3


def _region(detection: Any, width: int, height: int) -> _Region | None:
    try:
        polygon, text, confidence = detection
        xs = [float(p[0]) for p in polygon]
        ys = [float(p[1]) for p in polygon]
    except (TypeError, ValueError, IndexError) as exc:
        raise OcrError("malformed OCR detection") from exc
    text = str(text).strip()
    if not text or not xs or width <= 0 or height <= 0:
        return None

    def clamp(v: float) -> float:
        return min(max(v, 0.0), 1.0)

    conf = float(confidence) if isinstance(confidence, int | float) else None
    return _Region(
        x0=clamp(min(xs) / width),
        y0=clamp(min(ys) / height),
        x1=clamp(max(xs) / width),
        y1=clamp(max(ys) / height),
        text=text,
        confidence=round(conf, 4) if conf is not None and 0.0 <= conf <= 1.0 else None,
    )


def _layout(regions: list[_Region]) -> list[list[Word]]:
    """Group regions into lines (vertical overlap), order them in reading order, split into words.

    A line written mostly in Arabic script (Urdu) is read right to left, so its regions are
    ordered from the right edge; other lines are ordered from the left edge.
    """
    lines: list[list[_Region]] = []
    for region in sorted(regions, key=lambda r: (r.y0 + r.y1) / 2):
        centre = (region.y0 + region.y1) / 2
        for line in lines:
            top = min(r.y0 for r in line)
            bottom = max(r.y1 for r in line)
            if top <= centre <= bottom:
                line.append(region)
                break
        else:
            lines.append([region])
    out: list[list[Word]] = []
    for line in lines:
        if _is_rtl("".join(r.text for r in line)):
            line.sort(key=lambda r: -r.x1)
        else:
            line.sort(key=lambda r: r.x0)
        out.append([w for region in line for w in _split(region)])
    return out


def _is_rtl(text: str) -> bool:
    arabic = len(_ARABIC.findall(text))
    return arabic > len(_LATIN_LETTER.findall(text))


_ARABIC = re.compile(r"[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufeff]")
_LATIN_LETTER = re.compile(r"[A-Za-z]")


def _split(region: _Region) -> list[Word]:
    tokens = region.text.split()
    total = sum(len(t) for t in tokens) or 1
    span = region.x1 - region.x0
    out: list[Word] = []
    cursor = region.x0
    for token in tokens:
        width = span * len(token) / total
        out.append(
            Word(
                text=token,
                page=1,
                bbox=BBox(
                    x=min(cursor, 1.0),
                    y=region.y0,
                    w=min(width, 1.0 - min(cursor, 1.0)),
                    h=region.y1 - region.y0,
                ),
                confidence=region.confidence,
            )
        )
        cursor += width
    return out

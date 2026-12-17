"""OCR trial on a golden set (DEC-09 / ADR-0010).

For every item: render the synthetic document to an image, run the OCR engine, read the fields
with fixed rules, and compare with the reviewer-approved expected fields. The report records
everything needed to reproduce it (set id/version/hash, engine and version, render version).

Metrics
* field_accuracy.<field> and all_fields_correct - overall and per difficulty
* cer_mean / cer_p95 - character error rate of the OCR text against the source text
* evidence_locatable - share of correctly read fields whose words carry a page bounding box
  (needed for evidence links, BS §7.3(3), PI §5.3)
* latency_ms_mean / latency_ms_p95 and errors

No accuracy target is enforced here; the Phase 1 target (>= 98 % field accuracy on the clean set,
BS §13) is checked when the Founder-approved trial runs.
"""

from __future__ import annotations

import json
import re
import time
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field

from azinco_worker.goldens.core import GoldenSet
from azinco_worker.goldens.model import Item
from azinco_worker.ocr.engines import OcrEngine
from azinco_worker.ocr.fields import normalise_ocr_text, read_fields_voted
from azinco_worker.ocr.metrics import cer
from azinco_worker.ocr.model import OcrResult
from azinco_worker.ocr.render import render_item

RENDER_VERSION = "render-v2"  # v2: Urdu Naskh / Nastaliq styles
FIELDS = ("invoice_number", "invoice_date", "supplier", "currency", "total")
EngineFactory = Callable[[Item], OcrEngine]


@dataclass
class ItemResult:
    item_id: str
    difficulty: str
    language: str
    style: str
    expected: dict[str, str]
    read: dict[str, str]
    correct: dict[str, bool]
    cer: float | None
    evidence_located: dict[str, bool]
    latency_ms: float
    mean_confidence: float | None
    error: str | None = None


@dataclass
class TrialReport:
    set_id: str
    set_version: str
    items_sha256: str
    engine_id: str
    engine_version: str
    render_version: str
    created_at: str
    items: int
    errors: int
    metrics: dict[str, float | None] = field(default_factory=dict)
    by_difficulty: dict[str, dict[str, float | None]] = field(default_factory=dict)
    by_style: dict[str, dict[str, float | None]] = field(default_factory=dict)
    results: list[ItemResult] = field(default_factory=list)

    def to_json(self, include_items: bool = True) -> str:
        data = asdict(self)
        if not include_items:
            data.pop("results")
        return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False)


def _expected(item: Item) -> dict[str, str]:
    f = item.expected.fields
    raw = {name: getattr(f, name) for name in FIELDS}
    return {k: (v.isoformat() if hasattr(v, "isoformat") else str(v)) for k, v in raw.items() if v}


def _token(s: str) -> str:
    return re.sub(r"[^0-9A-Za-z\u0600-\u06ff]", "", normalise_ocr_text(s)).lower()


def _variants(value: str) -> list[str]:
    """Printed forms of a value: an ISO date may appear as dd/mm/yyyy on the page."""
    out = [value]
    if m := re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", value):
        y, mo, d = m.groups()
        out += [f"{d}/{mo}/{y}", f"{int(d)}/{int(mo)}/{y}"]
    return out


def _located(value: str, result: OcrResult) -> bool:
    """True if the value (in one of its printed forms) matches OCR words with bounding boxes."""
    words = {_token(w.text) for w in result.words}
    for form in _variants(value):
        if _token(form) in words:
            return True
        parts = [_token(p) for p in re.split(r"\s+", form) if _token(p)]
        if parts and all(p in words for p in parts):
            return True
    return False


def _ratio(hit: int, total: int) -> float | None:
    return round(hit / total, 4) if total else None


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(q * len(ordered)))], 4)


def run_item(
    item: Item,
    engine: OcrEngine,
    known_suppliers: Sequence[str] = (),
    page: bytes | None = None,
) -> tuple[ItemResult, str, str]:
    """Read one item. With `known_suppliers` (the tenant's vendor master), the supplier name is
    replaced by the matched master name, or dropped when no clear match exists (§7.3(4)).
    `page` is a pre-rendered page image (`pages.PageStore`); without it the item is rendered."""
    expected = _expected(item)
    started = time.perf_counter()
    try:
        result = engine.recognize(page if page is not None else render_item(item))
    except Exception as exc:
        return (
            ItemResult(
                item_id=item.item_id,
                difficulty=item.difficulty.value,
                language=item.language,
                style=item.render_style or "latin",
                expected=expected,
                read={},
                correct=dict.fromkeys(expected, False),
                cer=None,
                evidence_located={},
                latency_ms=round((time.perf_counter() - started) * 1000, 1),
                mean_confidence=None,
                error=f"{type(exc).__name__}: {exc}"[:300],
            ),
            "",
            "",
        )
    latency = round((time.perf_counter() - started) * 1000, 1)
    read = read_fields_voted([result.text, *result.alternatives])
    if known_suppliers and "supplier" in read:
        # imported here: the validation package itself builds on azinco_worker.ocr
        from azinco_worker.validation.counterparty import match_counterparty

        match = match_counterparty(read.pop("supplier"), known_suppliers)
        if match is not None:
            read["supplier"] = match.name
    correct = {k: read.get(k) == v for k, v in expected.items()}
    confs = [w.confidence for w in result.words if w.confidence is not None]
    return (
        ItemResult(
            item_id=item.item_id,
            difficulty=item.difficulty.value,
            language=item.language,
            style=item.render_style or "latin",
            expected=expected,
            read=read,
            correct=correct,
            cer=cer(item.document, result.text),
            evidence_located={k: _located(v, result) for k, v in expected.items() if correct[k]},
            latency_ms=latency,
            mean_confidence=round(sum(confs) / len(confs), 4) if confs else None,
        ),
        result.engine_id,
        result.engine_version,
    )


def _summarise(results: list[ItemResult]) -> dict[str, float | None]:
    m: dict[str, float | None] = {}
    for name in FIELDS:
        pairs = [r.correct[name] for r in results if name in r.correct]
        m[f"field_accuracy.{name}"] = _ratio(sum(pairs), len(pairs))
    all_pairs = [ok for r in results for ok in r.correct.values()]
    m["field_accuracy.overall"] = _ratio(sum(all_pairs), len(all_pairs))
    m["all_fields_correct"] = _ratio(
        sum(bool(r.correct) and all(r.correct.values()) for r in results), len(results)
    )
    cers = [r.cer for r in results if r.cer is not None]
    m["cer_mean"] = round(sum(cers) / len(cers), 4) if cers else None
    m["cer_p95"] = _pct(cers, 0.95)
    located = [ok for r in results for ok in r.evidence_located.values()]
    m["evidence_locatable"] = _ratio(sum(located), len(located))
    lat = [r.latency_ms for r in results if r.error is None]
    m["latency_ms_mean"] = round(sum(lat) / len(lat), 1) if lat else None
    m["latency_ms_p95"] = _pct(lat, 0.95)
    return m


def run_trial(
    golden: GoldenSet,
    engine_for: EngineFactory,
    created_at: str,
    limit: int | None = None,
    known_suppliers: Sequence[str] = (),
    page_for: Callable[[Item], bytes] | None = None,
    progress: Callable[[int, int, ItemResult], None] | None = None,
) -> TrialReport:
    items = list(golden.items[:limit] if limit else golden.items)
    results: list[ItemResult] = []
    engine_id = engine_version = ""
    for item in items:
        page = page_for(item) if page_for is not None else None
        res, eid, ever = run_item(item, engine_for(item), known_suppliers, page)
        results.append(res)
        if progress is not None:
            progress(len(results), len(items), res)
        engine_id, engine_version = eid or engine_id, ever or engine_version
    report = TrialReport(
        set_id=golden.manifest.set_id,
        set_version=golden.manifest.version,
        items_sha256=golden.manifest.items_sha256,
        engine_id=(engine_id or "unknown") + ("+vendor-master" if known_suppliers else ""),
        engine_version=engine_version or "unknown",
        render_version=RENDER_VERSION,
        created_at=created_at,
        items=len(results),
        errors=sum(r.error is not None for r in results),
        metrics=_summarise(results),
        results=results,
    )
    groups: dict[str, list[ItemResult]] = defaultdict(list)
    for r in results:
        groups[r.difficulty].append(r)
    report.by_difficulty = {g: _summarise(rs) for g, rs in sorted(groups.items())}
    styles: dict[str, list[ItemResult]] = defaultdict(list)
    for r in results:
        styles[r.style].append(r)
    report.by_style = {g: _summarise(rs) for g, rs in sorted(styles.items())}
    return report

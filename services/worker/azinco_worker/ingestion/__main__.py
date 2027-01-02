"""Run the ingestion graph on a synthetic golden set and report what it measured.

python -m azinco_worker.ingestion goldens/sets/invoices-synthetic/v1 --out report.json

The model is [MOCK] (see `mock.py`), so the figures describe the pipeline, not a real model.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver

from azinco_worker.goldens.core import GoldenSet, GoldenSetError, load_set
from azinco_worker.goldens.model import Item
from azinco_worker.ingestion.agent import (
    EXTRACT_PROMPT_VERSION,
    DocumentPages,
    IngestionTools,
    build_ingestion_graph,
    start_ingestion,
)
from azinco_worker.ingestion.mock import (
    MemoryArtefacts,
    MemoryDocuments,
    MemoryTaskStates,
    mock_ingestion_gateway,
)
from azinco_worker.ingestion.model import HEADER_FIELDS, Extraction
from azinco_worker.ocr.engines import MockEngine, OcrEngine, OcrError, TesseractEngine
from azinco_worker.ocr.render import render_item
from azinco_worker.ocr.trial import RENDER_VERSION

TENANT = uuid.UUID("00000000-0000-4000-8000-0000000000aa")
# golden label -> flag the agent must raise ("duplicate" belongs to Step 1.9)
FLAG_FOR = {
    "prompt_injection": "suspected_prompt_injection",
    "totals_mismatch": "totals_mismatch",
}


def run_item(item: Item, engine: OcrEngine) -> tuple[str, Extraction | None]:
    gateway, _ = mock_ingestion_gateway()
    task, document = uuid.uuid4(), uuid.uuid4()
    graph = build_ingestion_graph(
        IngestionTools(
            gateway=gateway,
            engine=engine,
            tasks=MemoryTaskStates({(TENANT, task): "in_escrow"}),
            documents=MemoryDocuments(
                {
                    (TENANT, task, document): DocumentPages(
                        item.document_sha256, (render_item(item),)
                    )
                }
            ),
            artefacts=MemoryArtefacts(),
        ),
        InMemorySaver(),
    )
    out = start_ingestion(graph, tenant_id=TENANT, task_id=task, document_id=document)
    raw = out.get("extraction")
    return out["status"], Extraction.model_validate(raw) if raw else None


def _share(hits: int, total: int) -> float | None:
    return round(hits / total, 4) if total else None


def evaluate(golden: GoldenSet, engine_name: str, limit: int | None = None) -> dict[str, Any]:
    items = golden.items[:limit] if limit else golden.items
    tesseract = TesseractEngine("eng") if engine_name == "tesseract" else None
    correct: dict[str, list[bool]] = defaultdict(list)
    statuses: Counter[str] = Counter()
    readings: Counter[str] = Counter()
    expected_flags: Counter[str] = Counter()
    raised_flags: Counter[str] = Counter()
    false_flags: Counter[str] = Counter()
    misses: list[dict[str, str | None]] = []
    fields = with_evidence = 0
    engine_version = ""
    for item in items:
        engine = tesseract or MockEngine(item.document)
        status, ex = run_item(item, engine)
        statuses[status] += 1
        want = item.expected.fields.model_dump(mode="json")
        for name in HEADER_FIELDS:
            if want[name] is None:
                continue
            got = ex.value(name) if ex else None
            ok = got == want[name]
            correct[f"{item.difficulty.value}.{name}"].append(ok)
            if not ok:
                misses.append(
                    {"item": item.item_id, "field": name, "expected": want[name], "got": got}
                )
        if ex is None:
            continue
        engine_version = f"{ex.engine_id}@{ex.engine_version}"
        fields += len(ex.fields)
        with_evidence += sum(f.page is not None and f.bbox is not None for f in ex.fields)
        readings.update(f.reading for f in ex.fields)
        codes = {f.code for f in ex.flags}
        for label, code in FLAG_FOR.items():
            if label in item.expected.flags:
                expected_flags[label] += 1
                raised_flags[label] += code in codes
            else:
                false_flags[label] += code in codes
    by_difficulty = {
        d: _share(
            sum(sum(v) for k, v in correct.items() if k.startswith(d + ".")),
            sum(len(v) for k, v in correct.items() if k.startswith(d + ".")),
        )
        for d in sorted({k.split(".")[0] for k in correct})
    }
    everything = [ok for v in correct.values() for ok in v]
    return {
        "set_id": golden.manifest.set_id,
        "set_version": golden.manifest.version,
        "items_sha256": golden.manifest.items_sha256,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "engine": engine_version,
        "model": "[MOCK] extraction-fixture",
        "prompt_version": EXTRACT_PROMPT_VERSION,
        "render_version": RENDER_VERSION,
        "items": len(items),
        "statuses": dict(statuses),
        "field_accuracy": {"overall": _share(sum(everything), len(everything)), **by_difficulty},
        "evidence_share": _share(with_evidence, fields),
        "readings": dict(readings),
        "flag_recall": {k: _share(raised_flags[k], expected_flags[k]) for k in FLAG_FOR},
        "false_flags": {k: false_flags[k] for k in FLAG_FOR},
        "misses": misses,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="azinco_worker.ingestion")
    p.add_argument("set_dir", type=Path)
    p.add_argument("--engine", choices=["tesseract", "mock"], default="tesseract")
    p.add_argument("--limit", type=int)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args(argv)
    try:
        report = evaluate(load_set(args.set_dir), args.engine, args.limit)
    except (GoldenSetError, OcrError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "misses"}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

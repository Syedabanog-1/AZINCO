"""Add a vendor-master view to an OCR trial report (ADR-0010).

Reads a trial report, matches each read supplier name to the vendor master with
`validation.match_counterparty` (BS §7.3(4)), and writes a second report next to it.
The OCR run itself is not repeated; only the supplier field is re-scored.

    python setup/ocr_vendor_master.py <report.json> goldens/master-data/suppliers-synthetic-ur.txt
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

from azinco_worker.validation import match_counterparty


def _metrics(results: list[dict[str, Any]]) -> dict[str, float]:
    per: dict[str, list[bool]] = defaultdict(list)
    for r in results:
        for name, ok in r["correct"].items():
            per[name].append(ok)
    out = {f"field_accuracy.{k}": round(sum(v) / len(v), 4) for k, v in per.items()}
    flat = [ok for r in results for ok in r["correct"].values()]
    out["field_accuracy.overall"] = round(sum(flat) / len(flat), 4) if flat else 0.0
    out["all_fields_correct"] = (
        round(sum(all(r["correct"].values()) for r in results) / len(results), 4)
        if results
        else 0.0
    )
    return out


def main(report_path: str, master_path: str) -> None:
    src = Path(report_path)
    report = json.loads(src.read_text(encoding="utf-8"))
    known = [
        line.strip()
        for line in Path(master_path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    results: list[dict[str, Any]] = report["results"]
    wrong = unmatched = 0
    for r in results:
        name = r["read"].pop("supplier", None)
        if name is not None:
            match = match_counterparty(name, known)
            if match is None:
                unmatched += 1
            else:
                r["read"]["supplier"] = match.name
        if "supplier" in r["correct"]:
            got, want = r["read"].get("supplier"), r["expected"]["supplier"]
            r["correct"]["supplier"] = got == want
            wrong += got is not None and got != want

    report["engine_id"] += "+vendor-master"
    report["derived_from"] = src.name
    report["note"] = (
        f"Same OCR run; supplier names matched to {Path(master_path).as_posix()} with "
        "validation.match_counterparty. Unmatched names count as not read. Field-accuracy figures "
        "only; other metrics are from the OCR run."
    )
    report["metrics"].update(_metrics(results))
    for key in ("by_style", "by_difficulty"):
        field = "style" if key == "by_style" else "difficulty"
        for value in report.get(key, {}):
            report[key][value].update(_metrics([r for r in results if r[field] == value]))

    out = src.with_name(src.stem + "-vendor-master.json")
    out.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8"
    )
    print("overall:", report["metrics"]["field_accuracy.overall"])
    print(
        "by style:", {k: v["field_accuracy.overall"] for k, v in report.get("by_style", {}).items()}
    )
    print(f"supplier: wrong matches {wrong}, unmatched (sent to review) {unmatched}")
    print("report:", out)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])

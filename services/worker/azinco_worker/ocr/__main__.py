"""OCR trial CLI (DEC-09). Synthetic golden sets only.

python -m azinco_worker.ocr trial  <set_dir> --engine tesseract --out report.json [--limit N]
python -m azinco_worker.ocr trial  <urdu_set> --engine tesseract --lang urd+eng --out r.json
python -m azinco_worker.ocr trial  <set_dir> --engine mock      --out report.json   # [MOCK]
python -m azinco_worker.ocr render <set_dir> <out_dir> [--limit N]   # save page images to inspect
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

from azinco_worker.goldens.core import GoldenSetError, load_set
from azinco_worker.goldens.model import Item
from azinco_worker.ocr.engines import MockEngine, OcrEngine, OcrError, TesseractEngine
from azinco_worker.ocr.render import render_item
from azinco_worker.ocr.trial import run_trial


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="azinco_worker.ocr")
    sub = p.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("trial")
    t.add_argument("set_dir", type=Path)
    t.add_argument("--engine", choices=["tesseract", "mock"], default="tesseract")
    t.add_argument("--lang", default="eng", help="Tesseract languages, e.g. eng or eng+urd")
    t.add_argument("--tessdata-dir", help="folder with *.traineddata (e.g. urd)")
    t.add_argument("--out", type=Path, required=True)
    t.add_argument("--limit", type=int)
    t.add_argument("--summary-only", action="store_true")
    r = sub.add_parser("render")
    r.add_argument("set_dir", type=Path)
    r.add_argument("out_dir", type=Path)
    r.add_argument("--limit", type=int, default=5)
    args = p.parse_args(argv)

    try:
        golden = load_set(args.set_dir)
        if args.cmd == "render":
            args.out_dir.mkdir(parents=True, exist_ok=True)
            for item in golden.items[: args.limit]:
                (args.out_dir / f"{item.item_id}.png").write_bytes(render_item(item))
            print(f"RENDERED {min(args.limit, len(golden.items))} -> {args.out_dir}")
            return 0
        if args.engine == "tesseract":
            shared = TesseractEngine(languages=args.lang, tessdata_dir=args.tessdata_dir)

            def engine_for(item: Item) -> OcrEngine:
                return shared
        else:

            def engine_for(item: Item) -> OcrEngine:
                return MockEngine(item.document)

        report = run_trial(
            golden, engine_for, datetime.now(UTC).isoformat(timespec="seconds"), args.limit
        )
        args.out.write_text(report.to_json(not args.summary_only) + "\n", encoding="utf-8")
        print(f"OCR-TRIAL {report.engine_id} ({report.engine_version}) items={report.items}")
        for k, v in report.metrics.items():
            print(f"  {k}: {v}")
    except (GoldenSetError, OcrError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

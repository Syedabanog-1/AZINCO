"""OCR trial CLI (DEC-09). Synthetic golden sets only.

python -m azinco_worker.ocr trial  <set_dir> --engine tesseract --out report.json [--limit N]
python -m azinco_worker.ocr trial  <urdu_set> --engine tesseract --lang urd+eng --out r.json
python -m azinco_worker.ocr trial  <set_dir> --engine mock      --out report.json   # [MOCK]
python -m azinco_worker.ocr trial  <set_dir> --engine google-docai --out r.json      # [SANDBOX]
python -m azinco_worker.ocr trial  <set_dir> --engine easyocr --ocr-langs ur,en --out r.json
python -m azinco_worker.ocr trial  <set_dir> --engine easyocr --ocr-langs ur,en \
    --upscale 2 --latin-pass tesseract,easyocr --out r.json
python -m azinco_worker.ocr trial  <set_dir> --engine paddleocr --ocr-langs ur --out r.json
    (settings: AZINCO_DOCAI_* and GOOGLE_APPLICATION_CREDENTIALS; see .env.example)
python -m azinco_worker.ocr render <set_dir> <out_dir> [--limit N]   # save page images to inspect
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from azinco_worker.goldens.core import GoldenSetError, load_set
from azinco_worker.goldens.model import Item
from azinco_worker.ocr.easyocr_engine import EasyOcrEngine
from azinco_worker.ocr.engines import MockEngine, OcrEngine, OcrError, TesseractEngine
from azinco_worker.ocr.google_docai import DocAiConfig, GoogleDocumentAiEngine
from azinco_worker.ocr.paddle_engine import DEFAULT_DET_MODEL, PaddleOcrEngine
from azinco_worker.ocr.pages import MANIFEST, PageStore, write_pages
from azinco_worker.ocr.render import render_item
from azinco_worker.ocr.trial import RENDER_VERSION, ItemResult, run_trial


def _print_progress(done: int, total: int, res: ItemResult) -> None:
    """One line per page on stderr, so a long CPU run never looks frozen."""
    status = (
        "error: " + res.error
        if res.error
        else f"{sum(res.correct.values())}/{len(res.correct)} fields"
    )
    print(
        f"[{done}/{total}] {res.item_id} {res.latency_ms / 1000:.1f} s {status}",
        file=sys.stderr,
        flush=True,
    )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="azinco_worker.ocr")
    sub = p.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("trial")
    t.add_argument("set_dir", type=Path)
    t.add_argument(
        "--engine",
        choices=["tesseract", "easyocr", "paddleocr", "google-docai", "mock"],
        default="tesseract",
    )
    t.add_argument("--lang", default="eng", help="Tesseract languages, e.g. eng or eng+urd")
    t.add_argument("--tessdata-dir", help="folder with *.traineddata (e.g. urd)")
    t.add_argument(
        "--ocr-langs",
        default="ur,en",
        help="EasyOCR: ur,en or en; PaddleOCR: one language, e.g. ur or en",
    )
    t.add_argument("--model-dir", help="EasyOCR model folder (downloaded on first use if empty)")
    t.add_argument("--upscale", type=float, default=1.0, help="EasyOCR: enlarge page first, e.g. 2")
    t.add_argument(
        "--known-suppliers",
        help="vendor master: text file, one name per line; supplier names are matched to it",
    )
    t.add_argument(
        "--latin-pass",
        dest="second_readers",
        default="",
        help="EasyOCR: engines for Latin script and numbers, in order, e.g. tesseract,easyocr",
    )
    t.add_argument("--out", type=Path, required=True)
    t.add_argument(
        "--paddle-det",
        default=DEFAULT_DET_MODEL,
        help="PaddleOCR text detector, e.g. PP-OCRv5_server_det ('' = PaddleOCR default)",
    )
    t.add_argument(
        "--pages",
        type=Path,
        help="pre-rendered pages with pages.json (needed for Urdu on Windows)",
    )
    t.add_argument("--limit", type=int)
    t.add_argument("--summary-only", action="store_true")
    r = sub.add_parser("render")
    r.add_argument("set_dir", type=Path)
    r.add_argument("out_dir", type=Path)
    r.add_argument("--limit", type=int, default=5)
    r.add_argument("--all", action="store_true", help="all items + pages.json hash manifest")
    args = p.parse_args(argv)

    try:
        golden = load_set(args.set_dir)
        if args.cmd == "render" and args.all:
            count = write_pages(golden, args.out_dir, RENDER_VERSION)
            print(f"RENDERED {count} -> {args.out_dir} (with {MANIFEST})")
            return 0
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
        elif args.engine == "easyocr":
            langs = tuple(x.strip() for x in args.ocr_langs.split(",") if x.strip())
            latin: list[OcrEngine] = []
            for name in args.second_readers.split(","):
                if name.strip() == "tesseract":
                    latin.append(TesseractEngine(languages="eng", tessdata_dir=args.tessdata_dir))
                elif name.strip() == "easyocr":
                    latin.append(EasyOcrEngine(languages=("en",), model_dir=args.model_dir))
                elif name.strip():
                    raise SystemExit(f"unknown --latin-pass engine: {name}")
            easy = EasyOcrEngine(
                languages=langs,
                model_dir=args.model_dir,
                upscale=args.upscale,
                latin_engines=latin,
            )

            def engine_for(item: Item) -> OcrEngine:
                return easy
        elif args.engine == "paddleocr":
            paddle = PaddleOcrEngine(
                language=args.ocr_langs.split(",")[0].strip(),
                det_model=args.paddle_det or None,
            )

            def engine_for(item: Item) -> OcrEngine:
                return paddle
        elif args.engine == "google-docai":
            print("[SANDBOX] Google Document AI - synthetic golden sets only", file=sys.stderr)
            docai = GoogleDocumentAiEngine(DocAiConfig.from_env(os.environ))

            def engine_for(item: Item) -> OcrEngine:
                return docai
        else:

            def engine_for(item: Item) -> OcrEngine:
                return MockEngine(item.document)

        known: list[str] = []
        if args.known_suppliers:
            with open(args.known_suppliers, encoding="utf-8") as fh:
                known = [line.strip() for line in fh if line.strip()]
        report = run_trial(
            golden,
            engine_for,
            datetime.now(UTC).isoformat(timespec="seconds"),
            args.limit,
            known_suppliers=known,
            page_for=PageStore(args.pages, golden, RENDER_VERSION).page if args.pages else None,
            progress=_print_progress,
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

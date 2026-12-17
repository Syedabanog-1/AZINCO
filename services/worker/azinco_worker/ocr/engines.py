"""OCR engines behind one interface (ADR-0010, DEC-09).

* `TesseractEngine` - open-source, self-hosted: the document never leaves AZINCO hosting.
* `MockEngine` - [MOCK] returns a known text with synthetic word boxes; tests the pipeline only.
* `GoogleDocumentAiEngine` (`google_docai.py`) - [SANDBOX] primary engine chosen by the Founder
  (DEC-09, 2026-11-30); synthetic golden sets only until the data-processing terms are reviewed.

The Azure Document Intelligence fallback is added as a further `OcrEngine` implementation.
Document text is DATA: no engine output is ever executed or treated as an instruction
(BS §12, prompt-injection defence).
"""

from __future__ import annotations

import csv
import io
import shutil
import subprocess
from collections import defaultdict
from typing import Protocol

from azinco_worker.ocr.model import BBox, OcrResult, Word


class OcrError(RuntimeError):
    pass


class OcrEngine(Protocol):
    engine_id: str

    def recognize(self, image: bytes) -> OcrResult: ...


class TesseractEngine:
    """Calls the `tesseract` CLI (TSV output) - no network, no shell."""

    engine_id = "tesseract"

    def __init__(
        self,
        languages: str = "eng",
        binary: str | None = None,
        timeout: float = 60.0,
        tessdata_dir: str | None = None,
    ):
        found = binary or shutil.which("tesseract")
        if not found:
            raise OcrError("tesseract binary not found (install tesseract-ocr)")
        self._bin = found
        self._langs = languages
        self._timeout = timeout
        self._tessdata = ["--tessdata-dir", tessdata_dir] if tessdata_dir else []
        self.version = self._version()

    def _version(self) -> str:
        out = subprocess.run(  # noqa: S603 - fixed argv, no shell
            [self._bin, "--version"], capture_output=True, text=True, timeout=10, check=False
        )
        first = (out.stdout or out.stderr).splitlines()
        return first[0].strip() if first else "unknown"

    def recognize(self, image: bytes) -> OcrResult:
        try:
            done = subprocess.run(  # noqa: S603 - fixed argv, image passed on stdin
                [
                    self._bin,
                    "stdin",
                    "stdout",
                    *self._tessdata,
                    "-l",
                    self._langs,
                    # TSV via variables, not the "tsv" config file (absent in custom tessdata dirs)
                    "-c",
                    "tessedit_create_tsv=1",
                    "-c",
                    "tessedit_create_txt=0",
                ],
                input=image,
                capture_output=True,
                timeout=self._timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise OcrError(f"tesseract timed out after {self._timeout}s") from exc
        if done.returncode != 0:
            raise OcrError(f"tesseract failed: {done.stderr.decode(errors='replace')[:300]}")
        tsv = done.stdout.decode("utf-8", errors="replace")
        if not tsv.startswith("level\t"):  # never accept a silent non-TSV answer
            raise OcrError(f"tesseract returned no TSV: {tsv[:120]!r}")
        text, words = parse_tsv(tsv)
        return OcrResult(
            engine_id=f"{self.engine_id}:{self._langs}",
            engine_version=self.version,
            text=text,
            words=words,
        )


def parse_tsv(tsv: str) -> tuple[str, tuple[Word, ...]]:
    """Turn Tesseract TSV into reading-order text and normalised word boxes."""
    rows = list(csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE))
    page_size: dict[int, tuple[float, float]] = {}
    for r in rows:
        if r.get("level") == "1":
            page_size[int(r["page_num"])] = (float(r["width"]), float(r["height"]))
    lines: dict[tuple[int, int, int, int], list[str]] = defaultdict(list)
    words: list[Word] = []
    for r in rows:
        if r.get("level") != "5":
            continue
        token = (r.get("text") or "").strip()
        if not token:
            continue
        page = int(r["page_num"])
        pw, ph = page_size.get(page, (1.0, 1.0))
        left, top = float(r["left"]), float(r["top"])
        width, height = float(r["width"]), float(r["height"])
        conf = float(r["conf"])
        words.append(
            Word(
                text=token,
                page=page,
                bbox=BBox(
                    x=min(left / pw, 1.0),
                    y=min(top / ph, 1.0),
                    w=min(width / pw, 1.0),
                    h=min(height / ph, 1.0),
                ),
                confidence=round(conf / 100, 4) if 0 <= conf <= 100 else None,
            )
        )
        key = (page, int(r["block_num"]), int(r["par_num"]), int(r["line_num"]))
        lines[key].append(token)
    text = "\n".join(" ".join(ws) for _, ws in sorted(lines.items()))
    return text, tuple(words)


class MockEngine:
    """[MOCK] Perfect OCR of a known text: one synthetic box per word, confidence 1.0."""

    engine_id = "mock"
    version = "mock-1"

    def __init__(self, text: str):
        self._text = text

    def recognize(self, image: bytes) -> OcrResult:
        del image  # the mock never reads the image
        words: list[Word] = []
        lines = self._text.splitlines() or [""]
        for li, line in enumerate(lines):
            for wi, token in enumerate(line.split()):
                words.append(
                    Word(
                        text=token,
                        page=1,
                        bbox=BBox(
                            x=min(0.05 + 0.08 * wi, 0.95),
                            y=min(0.05 + 0.03 * li, 0.97),
                            w=0.05,
                            h=0.02,
                        ),
                        confidence=1.0,
                    )
                )
        return OcrResult(
            engine_id=self.engine_id,
            engine_version=self.version,
            text=self._text,
            words=tuple(words),
        )

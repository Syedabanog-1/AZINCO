"""EasyOCR engine (ADR-0010, DEC-09 trial) — free, open source (Apache-2.0), self-hosted.

The page never leaves AZINCO hosting and no payment method is needed. Model weights are downloaded
once from the EasyOCR project on first use (or loaded from `model_dir`).

EasyOCR returns text regions (often several words) with a polygon and a confidence; `layout.py`
turns them into reading lines and word boxes for evidence links (BS §7.3(3)).

The recognised text is DATA. Nothing in it is executed or treated as an instruction (BS §12).
"""

from __future__ import annotations

import io
from collections.abc import Callable, Sequence

from PIL import Image

from azinco_worker.ocr.engines import OcrEngine, OcrError
from azinco_worker.ocr.layout import (
    Detection,
    detections_to_lines,
    lines_to_result,
    merge_latin,
)
from azinco_worker.ocr.model import OcrResult

__all__ = ["Detection", "EasyOcrEngine"]

ReadText = Callable[[bytes], list[Detection]]


def _load_reader(languages: tuple[str, ...], model_dir: str | None) -> tuple[ReadText, str]:
    try:
        import easyocr
    except ImportError as exc:
        raise OcrError("easyocr is not installed: pip install 'azinco-worker[easyocr]'") from exc
    reader = easyocr.Reader(
        list(languages), gpu=False, model_storage_directory=model_dir, verbose=False
    )

    def read(image: bytes) -> list[Detection]:
        return list(reader.readtext(image, detail=1, paragraph=False))

    return read, f"easyocr {getattr(easyocr, '__version__', 'unknown')}"


class EasyOcrEngine:
    """Free, self-hosted OCR behind the `OcrEngine` protocol.

    Options for mixed-script pages (measured on the dev set, ADR-0010):
    * `upscale` - the page is enlarged before the primary reading; Nastaliq Urdu is read much
      better at 2x than at the rendered size.
    * `latin_engines` - further OCR engines (e.g. EasyOCR `en`, Tesseract `eng`) that read the
      original page for Latin script; each gives one more reading in which its words replace
      Latin and numeric words of the primary reading at the same place (`layout.merge_latin`).
      The result's `text` is the first such reading and `alternatives` holds the rest plus the
      primary reading, so invoice numbers, dates, currency codes and amounts are voted on.
    """

    engine_id = "easyocr"

    def __init__(
        self,
        languages: Sequence[str] = ("ur", "en"),
        model_dir: str | None = None,
        read_text: ReadText | None = None,
        version: str | None = None,
        upscale: float = 1.0,
        latin_engines: Sequence[OcrEngine] = (),
    ):
        self._langs = tuple(languages)
        if not self._langs:
            raise OcrError("at least one language is required")
        if not 1.0 <= upscale <= 4.0:
            raise OcrError("upscale must be between 1 and 4")
        self._upscale = upscale
        if read_text is None:
            read_text, detected = _load_reader(self._langs, model_dir)
            version = version or detected
        self._read = read_text
        self._latin = tuple(latin_engines)
        self.version = version or "unknown"

    def recognize(self, image: bytes) -> OcrResult:
        if not image:
            raise OcrError("empty image")
        try:
            with Image.open(io.BytesIO(image)) as img:
                width, height = img.size
                primary = image if self._upscale == 1.0 else _scaled(img, self._upscale)
        except OSError as exc:
            raise OcrError("unreadable image") from exc
        scale = self._upscale
        lines = detections_to_lines(
            self._call(self._read, primary), round(width * scale), round(height * scale)
        )
        # One reading per Latin pass, plus the primary reading itself; fields are voted across
        # them (`fields.read_fields_voted`), so one pass's misreading is outvoted by the others.
        readings = [merge_latin(lines, e.recognize(image).words) for e in self._latin]
        main, *others = [*readings, lines] if readings else [lines]
        text, words = lines_to_result(main)
        return OcrResult(
            engine_id=self._engine_id(),
            engine_version=self.version,
            text=text,
            words=words,
            alternatives=tuple(lines_to_result(r)[0] for r in others),
        )

    def _engine_id(self) -> str:
        parts = [f"{self.engine_id}:{'+'.join(self._langs)}"]
        if self._upscale != 1.0:
            parts.append(f"x{self._upscale:g}")
        if self._latin:
            parts.append("latin=" + "+".join(e.engine_id for e in self._latin))
        return ":".join(parts)

    @staticmethod
    def _call(read: ReadText, image: bytes) -> list[Detection]:
        try:
            return read(image)
        except OcrError:
            raise
        except Exception as exc:  # third-party library: report, never swallow
            raise OcrError(f"easyocr failed: {type(exc).__name__}") from exc


def _scaled(img: Image.Image, factor: float) -> bytes:
    size = (round(img.width * factor), round(img.height * factor))
    out = io.BytesIO()
    img.resize(size, Image.Resampling.LANCZOS).save(out, format="PNG")
    return out.getvalue()

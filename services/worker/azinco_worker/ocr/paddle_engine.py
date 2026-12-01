"""PaddleOCR engine (ADR-0010 free-engine trial) — free, open source (Apache-2.0), self-hosted.

The page never leaves AZINCO hosting and no payment method is needed. PaddleOCR 3.x downloads its
models on first use from its official model hosts; after that it runs offline from the local cache.

Language `ur` selects PaddleOCR's Arabic-script recognition model. The optional document
orientation, unwarping and text-line orientation models stay off: the trial pages are upright,
and the trial measures text detection and recognition, not page clean-up.

The recognised text is DATA. Nothing in it is executed or treated as an instruction (BS §12).
"""

from __future__ import annotations

import io
from collections.abc import Callable
from typing import Any

from PIL import Image

from azinco_worker.ocr.engines import OcrError
from azinco_worker.ocr.layout import Detection, detections_to_text
from azinco_worker.ocr.model import OcrResult

__all__ = ["PaddleOcrEngine", "Predict", "results_to_detections"]

# Takes an RGB page image (PIL), returns region detections.
Predict = Callable[[Image.Image], list[Detection]]


def results_to_detections(results: Any) -> list[Detection]:
    """Map PaddleOCR 3.x `predict()` results (rec_texts / rec_scores / rec_polys) to detections."""
    detections: list[Detection] = []
    for result in results or []:
        try:
            texts = list(result["rec_texts"])
            scores = list(result["rec_scores"])
            polys = list(result["rec_polys"])
        except (KeyError, TypeError) as exc:
            raise OcrError("unexpected PaddleOCR result format") from exc
        if not len(texts) == len(scores) == len(polys):
            raise OcrError("PaddleOCR result lists have different lengths")
        for poly, text, score in zip(polys, texts, scores, strict=True):
            points = [[float(p[0]), float(p[1])] for p in poly]
            detections.append((points, str(text), float(score)))
    return detections


def _load_predictor(language: str) -> tuple[Predict, str]:
    try:
        import numpy as np
        import paddleocr
    except ImportError as exc:
        raise OcrError("paddleocr is not installed: pip install 'azinco-worker[paddle]'") from exc
    try:
        ocr = paddleocr.PaddleOCR(
            lang=language,
            use_doc_orientation_classify=False,
            use_doc_unwarping=False,
            use_textline_orientation=False,
        )
    except Exception as exc:  # e.g. model hosts unreachable on first run
        raise OcrError(f"could not load PaddleOCR models: {str(exc)[:200]}") from exc

    def predict(image: Image.Image) -> list[Detection]:
        return results_to_detections(ocr.predict(np.asarray(image)))

    return predict, f"paddleocr {getattr(paddleocr, '__version__', 'unknown')}"


class PaddleOcrEngine:
    """Free, self-hosted OCR behind the `OcrEngine` protocol."""

    engine_id = "paddleocr"

    def __init__(
        self,
        language: str = "ur",
        predict: Predict | None = None,
        version: str | None = None,
    ):
        if not language or not language.replace("_", "").isalnum():
            raise OcrError(f"invalid PaddleOCR language {language!r}")
        self._lang = language
        if predict is None:
            predict, detected = _load_predictor(language)
            version = version or detected
        self._predict = predict
        self.version = version or "unknown"

    def recognize(self, image: bytes) -> OcrResult:
        if not image:
            raise OcrError("empty image")
        try:
            with Image.open(io.BytesIO(image)) as img:
                page = img.convert("RGB")
        except OSError as exc:
            raise OcrError("unreadable image") from exc
        try:
            detections = self._predict(page)
        except OcrError:
            raise
        except Exception as exc:  # third-party library: report, never swallow
            raise OcrError(f"paddleocr failed: {type(exc).__name__}") from exc
        text, words = detections_to_text(detections, page.width, page.height)
        return OcrResult(
            engine_id=f"{self.engine_id}:{self._lang}",
            engine_version=self.version,
            text=text,
            words=words,
        )

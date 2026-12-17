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


# The mobile detector is the default: on CPU it is several times faster and lighter than the
# server detector (PaddleOCR model table), and the trial pages are clean A4 renders.
DEFAULT_DET_MODEL = "PP-OCRv5_mobile_det"

# Choosing a model by name makes PaddleOCR ignore `lang` ("`lang` and `ocr_version` will be
# ignored when model names ... are not None") and fall back to its default Latin/Chinese
# recogniser, which cannot read Urdu. So the recogniser is always named explicitly. These are the
# models PaddleOCR 3.7 itself picks for these languages (seen in its download log).
REC_MODELS = {
    "ur": "arabic_PP-OCRv5_mobile_rec",
    "ar": "arabic_PP-OCRv5_mobile_rec",
    "fa": "arabic_PP-OCRv5_mobile_rec",
    "en": "PP-OCRv6_medium_rec",
}


def _load_predictor(language: str, det_model: str | None) -> tuple[Predict, str]:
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
            **_model_names(language, det_model),
        )
    except Exception as exc:  # e.g. model hosts unreachable on first run
        raise OcrError(f"could not load PaddleOCR models: {str(exc)[:200]}") from exc

    def predict(image: Image.Image) -> list[Detection]:
        return results_to_detections(ocr.predict(np.asarray(image)))

    return predict, f"paddleocr {getattr(paddleocr, '__version__', 'unknown')}"


def _model_names(language: str, det_model: str | None) -> dict[str, str]:
    """Model-name arguments for PaddleOCR: none (PaddleOCR picks by `lang`) or both."""
    if not det_model:
        return {}
    rec = REC_MODELS.get(language)
    if rec is None:
        raise OcrError(
            f"no recognition model known for {language!r}; use det_model=None "
            "(let PaddleOCR choose) or add the language to REC_MODELS"
        )
    return {"text_detection_model_name": det_model, "text_recognition_model_name": rec}


class PaddleOcrEngine:
    """Free, self-hosted OCR behind the `OcrEngine` protocol."""

    engine_id = "paddleocr"

    def __init__(
        self,
        language: str = "ur",
        predict: Predict | None = None,
        version: str | None = None,
        det_model: str | None = DEFAULT_DET_MODEL,
    ):
        if not language or not language.replace("_", "").isalnum():
            raise OcrError(f"invalid PaddleOCR language {language!r}")
        self._lang = language
        self._det = det_model
        if predict is None:
            predict, detected = _load_predictor(language, det_model)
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
            engine_id=f"{self.engine_id}:{self._lang}" + (f":det={self._det}" if self._det else ""),
            engine_version=self.version,
            text=text,
            words=words,
        )

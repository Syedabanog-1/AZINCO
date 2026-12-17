"""PaddleOCR engine (ADR-0010 free trial): result mapping, layout, errors — no model download."""

from __future__ import annotations

import io
from typing import Any

import pytest
from PIL import Image

from azinco_worker.ocr import OcrError, PaddleOcrEngine, read_fields
from azinco_worker.ocr.layout import Detection
from azinco_worker.ocr.paddle_engine import results_to_detections


def _png(width: int = 1000, height: int = 1000) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), "white").save(buf, format="PNG")
    return buf.getvalue()


def _poly(x0: float, y0: float, x1: float, y1: float) -> list[list[float]]:
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def _paddle_result(rows: list[tuple[list[list[float]], str, float]]) -> list[dict[str, Any]]:
    """Shape of one PaddleOCR 3.x `predict()` page result (only the keys the adapter reads)."""
    return [
        {
            "rec_polys": [r[0] for r in rows],
            "rec_texts": [r[1] for r in rows],
            "rec_scores": [r[2] for r in rows],
        }
    ]


def test_paddle_results_map_to_detections() -> None:
    rows = [
        (_poly(100, 100, 400, 130), "SYN-15917", 0.99),
        (_poly(600, 100, 900, 130), ":بل نمبر", 0.9),
    ]
    detections = results_to_detections(_paddle_result(rows))
    assert [d[1] for d in detections] == ["SYN-15917", ":بل نمبر"]
    assert detections[0][0][2] == [400.0, 130.0]
    assert detections[1][2] == 0.9


@pytest.mark.parametrize(
    "results",
    [
        [{"rec_texts": ["a"], "rec_scores": [0.5]}],
        [{"rec_texts": ["a", "b"], "rec_scores": [0.5], "rec_polys": [_poly(0, 0, 1, 1)]}],
        [5],
    ],
)
def test_unexpected_result_shapes_are_errors(results: list[Any]) -> None:
    with pytest.raises(OcrError):
        results_to_detections(results)


def test_engine_builds_lines_that_the_reader_understands() -> None:
    rows = [
        (_poly(100, 100, 400, 130), "SYN-15917", 0.99),
        (_poly(600, 100, 900, 130), ":بل نمبر", 0.9),
        (_poly(100, 200, 500, 230), "PKR 162575.32", 0.95),
        (_poly(600, 205, 900, 228), ": کل رقم", 0.9),
    ]
    seen: list[tuple[int, int]] = []

    def predict(page: Image.Image) -> list[Detection]:
        seen.append(page.size)
        return results_to_detections(_paddle_result(rows))

    result = PaddleOcrEngine("ur", predict=predict, version="fake-3").recognize(_png())
    assert seen == [(1000, 1000)]
    assert result.engine_id == "paddleocr:ur:det=PP-OCRv5_mobile_det"
    assert result.engine_version == "fake-3"
    fields = read_fields(result.text)
    assert (fields["invoice_number"], fields["total"], fields["currency"]) == (
        "SYN-15917",
        "162575.32",
        "PKR",
    )
    assert all(0.0 <= w.bbox.x <= 1.0 for w in result.words)


def test_errors_are_reported_not_swallowed() -> None:
    def boom(_page: Image.Image) -> list[Detection]:
        raise RuntimeError("model crashed")

    engine = PaddleOcrEngine("ur", predict=boom)
    with pytest.raises(OcrError, match="RuntimeError"):
        engine.recognize(_png())
    with pytest.raises(OcrError, match="empty"):
        engine.recognize(b"")
    with pytest.raises(OcrError, match="unreadable"):
        engine.recognize(b"not an image")
    with pytest.raises(OcrError, match="language"):
        PaddleOcrEngine("ur; rm -rf /", predict=boom)


def test_paddleocr_default_detector_can_be_chosen() -> None:
    engine = PaddleOcrEngine("ur", predict=lambda _img: [], version="fake", det_model=None)
    assert engine.recognize(_png()).engine_id == "paddleocr:ur"


def test_named_detector_always_comes_with_the_language_recogniser() -> None:
    from azinco_worker.ocr.paddle_engine import _model_names

    assert _model_names("ur", "PP-OCRv5_mobile_det") == {
        "text_detection_model_name": "PP-OCRv5_mobile_det",
        "text_recognition_model_name": "arabic_PP-OCRv5_mobile_rec",
    }
    assert _model_names("ur", None) == {}
    with pytest.raises(OcrError, match="no recognition model"):
        _model_names("xx", "PP-OCRv5_mobile_det")

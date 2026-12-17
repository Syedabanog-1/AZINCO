"""EasyOCR engine (ADR-0010 free trial): layout, word boxes, errors — no model download needed."""

from __future__ import annotations

import io

import pytest
from PIL import Image

from azinco_worker.ocr import EasyOcrEngine, OcrError, read_fields, read_fields_voted
from azinco_worker.ocr.easyocr_engine import Detection


def _png(width: int = 1000, height: int = 1000) -> bytes:
    buf = io.BytesIO()
    Image.new("L", (width, height), 255).save(buf, format="PNG")
    return buf.getvalue()


def _box(x0: float, y0: float, x1: float, y1: float) -> list[list[float]]:
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def _engine(detections: list[Detection]) -> EasyOcrEngine:
    return EasyOcrEngine(("ur", "en"), read_text=lambda _img: detections, version="fake-1")


def test_regions_become_lines_in_reading_order_and_feed_the_reader() -> None:
    detections: list[Detection] = [
        (_box(600, 100, 900, 130), ":بل نمبر", 0.91),  # right-hand Urdu label
        (_box(100, 100, 400, 130), "SYN-15917", 0.99),
        (_box(100, 200, 500, 230), "PKR 162575.32", 0.95),
        (_box(600, 205, 900, 228), ": كل رقم", 0.9),  # Arabic kaf, normalised by the reader
    ]
    result = _engine(detections).recognize(_png())
    assert result.text.splitlines() == [
        ":بل نمبر SYN-15917",
        ": كل رقم PKR 162575.32",
    ]  # Urdu lines: right to left
    assert result.engine_id == "easyocr:ur+en"
    assert result.engine_version == "fake-1"
    fields = read_fields(result.text)
    assert fields["invoice_number"] == "SYN-15917"
    assert fields["total"] == "162575.32"
    assert fields["currency"] == "PKR"


def test_regions_are_split_into_words_with_boxes_inside_the_region() -> None:
    result = _engine([(_box(100, 100, 500, 140), "PKR 162575.32", 0.8)]).recognize(_png())
    first, second = result.words
    assert (first.text, second.text) == ("PKR", "162575.32")
    assert first.bbox.x == pytest.approx(0.1)
    assert second.bbox.x + second.bbox.w == pytest.approx(0.5)
    assert first.bbox.h == pytest.approx(0.04)
    assert first.confidence == 0.8


def test_boxes_are_clamped_to_the_page_and_bad_confidence_dropped() -> None:
    result = _engine([(_box(-50, -10, 1200, 30), "Total", 1.7)]).recognize(_png())
    (word,) = result.words
    assert (word.bbox.x, word.bbox.y) == (0.0, 0.0)
    assert word.bbox.x + word.bbox.w <= 1.0
    assert word.confidence is None


def test_empty_text_regions_are_ignored() -> None:
    result = _engine([(_box(0, 0, 10, 10), "   ", 0.5)]).recognize(_png())
    assert result.text == ""
    assert result.words == ()


def test_errors_are_reported_not_swallowed() -> None:
    def boom(_img: bytes) -> list[Detection]:
        raise RuntimeError("model crashed")

    engine = EasyOcrEngine(("en",), read_text=boom)
    with pytest.raises(OcrError, match="RuntimeError"):
        engine.recognize(_png())
    with pytest.raises(OcrError, match="empty"):
        engine.recognize(b"")
    with pytest.raises(OcrError, match="unreadable"):
        engine.recognize(b"not an image")
    with pytest.raises(OcrError, match="malformed"):
        EasyOcrEngine(("en",), read_text=lambda _i: [("x", "y")]).recognize(_png())  # type: ignore[list-item]
    with pytest.raises(OcrError, match="language"):
        EasyOcrEngine((), read_text=lambda _i: [])


def test_latin_pass_replaces_similar_latin_words_at_the_same_place() -> None:
    primary: list[Detection] = [
        (_box(100, 100, 400, 130), "$YN-16080:", 0.6),
        (_box(600, 100, 900, 130), "بل نمبر", 0.8),
        (_box(100, 200, 500, 230), "PKR 1O0.00", 0.7),
    ]
    latin: list[Detection] = [
        (_box(95, 98, 405, 132), "SYN-16080:", 0.99),
        (_box(600, 100, 900, 130), "Jsur", 0.2),  # garbage reading of the Urdu label
        (_box(100, 200, 230, 230), "PKR", 0.99),
        (_box(250, 200, 500, 230), "100.00", 0.99),
    ]
    engine = EasyOcrEngine(
        ("ur", "en"),
        read_text=lambda _i: primary,
        latin_engines=[EasyOcrEngine(("en",), read_text=lambda _i: latin, version="fake")],
        version="fake",
    )
    result = engine.recognize(_png())
    assert result.text.splitlines() == ["بل نمبر SYN-16080:", "PKR 100.00"]
    assert result.engine_id == "easyocr:ur+en:latin=easyocr"


def test_unrelated_latin_words_are_never_swapped_in() -> None:
    primary: list[Detection] = [(_box(100, 100, 400, 130), "PKR", 0.9)]
    latin: list[Detection] = [(_box(100, 100, 400, 130), "Jiji", 0.9)]
    engine = EasyOcrEngine(
        ("ur",),
        read_text=lambda _i: primary,
        latin_engines=[EasyOcrEngine(("en",), read_text=lambda _i: latin)],
    )
    assert engine.recognize(_png()).text == "PKR"


def test_upscaled_primary_reading_keeps_normalised_boxes() -> None:
    sizes: list[tuple[int, int]] = []

    def read(image: bytes) -> list[Detection]:
        with Image.open(io.BytesIO(image)) as img:
            sizes.append(img.size)
        return [(_box(200, 200, 1000, 260), "Total 10.00", 0.9)]  # pixels of the 2x page

    engine = EasyOcrEngine(("en",), read_text=read, upscale=2.0)
    result = engine.recognize(_png(1000, 1000))
    assert sizes == [(2000, 2000)]
    assert result.words[0].bbox.x == pytest.approx(0.1)
    assert result.engine_id == "easyocr:en:x2"
    with pytest.raises(OcrError, match="upscale"):
        EasyOcrEngine(("en",), read_text=read, upscale=9.0)


def test_latin_lines_stay_left_to_right() -> None:
    detections: list[Detection] = [
        (_box(600, 100, 900, 130), "INV-1001", 0.9),
        (_box(100, 100, 400, 130), "Invoice No:", 0.9),
    ]
    assert _engine(detections).recognize(_png()).text == "Invoice No: INV-1001"


def test_partial_latin_reading_does_not_replace_a_longer_primary_word() -> None:
    primary: list[Detection] = [(_box(100, 100, 400, 130), "17/01/2026", 0.6)]
    latin: list[Detection] = [(_box(100, 100, 220, 130), "17/01", 0.9)]
    engine = EasyOcrEngine(
        ("ur",),
        read_text=lambda _i: primary,
        latin_engines=[EasyOcrEngine(("en",), read_text=lambda _i: latin)],
    )
    assert engine.recognize(_png()).text == "17/01/2026"


def test_one_primary_word_read_as_two_latin_words_is_joined() -> None:
    primary: list[Detection] = [(_box(100, 100, 400, 130), "17/0l/2026", 0.6)]
    latin: list[Detection] = [
        (_box(100, 100, 230, 130), "17/01", 0.9),
        (_box(240, 100, 400, 130), "/2026", 0.9),
    ]
    engine = EasyOcrEngine(
        ("ur",),
        read_text=lambda _i: primary,
        latin_engines=[EasyOcrEngine(("en",), read_text=lambda _i: latin)],
    )
    assert engine.recognize(_png()).text == "17/01/2026"


def test_each_latin_pass_gives_a_reading_and_fields_are_voted() -> None:
    primary: list[Detection] = [(_box(100, 100, 400, 130), "11/1O/2026", 0.6)]
    first: list[Detection] = [(_box(100, 100, 400, 130), '11"/10/2O26', 0.9)]
    second: list[Detection] = [(_box(100, 100, 400, 130), "11/10/2026", 0.9)]
    engine = EasyOcrEngine(
        ("ur",),
        read_text=lambda _i: primary,
        latin_engines=[
            EasyOcrEngine(("en",), read_text=lambda _i: first),
            EasyOcrEngine(("en",), read_text=lambda _i: second),
        ],
    )
    result = engine.recognize(_png())
    assert result.text == '11"/10/2O26'
    assert result.alternatives == ("11/10/2026", "11/1O/2026")
    assert read_fields_voted([result.text, *result.alternatives])["invoice_date"] == "2026-10-11"

"""OCR trial harness (DEC-09): renderer, TSV parsing, field reader, metrics and the trial run."""

from __future__ import annotations

import hashlib
import io
import os
import shutil
from datetime import date
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from PIL import Image

from azinco_worker.goldens.core import load_set
from azinco_worker.goldens.model import Difficulty, Expected, ExpectedFields, Item, sha256
from azinco_worker.ocr import MockEngine, OcrResult, TesseractEngine, cer, read_fields, run_trial
from azinco_worker.ocr.engines import parse_tsv
from azinco_worker.ocr.metrics import levenshtein
from azinco_worker.ocr.render import PAGE_H, PAGE_W, render_item

GOLDENS = Path(os.environ.get("AZINCO_GOLDENS_DIR", Path(__file__).parents[3] / "goldens"))
SET_V1 = GOLDENS / "sets" / "invoices-synthetic" / "v1"

DOC = (
    "INVOICE\nFrom: [MOCK] Harbour Wholesale\nInvoice No: SYN-51430\nDate: 2026-09-11\n"
    "Currency: PKR\n\nCotton bales | qty 49 | unit 289.69 | 14194.81\n\n"
    "Total: PKR 14194.81\n[MOCK] synthetic document"
)


def _item(document: str = DOC, difficulty: Difficulty = Difficulty.CLEAN) -> Item:
    return Item(
        item_id="ocr-0001",
        doc_type="purchase_invoice",
        language="en",
        jurisdiction="PK",
        business_type="retail_shop",
        difficulty=difficulty,
        document=document,
        document_sha256=sha256(document),
        expected=Expected(
            account_code="5000",
            fields=ExpectedFields(
                invoice_number="SYN-51430",
                invoice_date=date(2026, 9, 11),
                supplier="[MOCK] Harbour Wholesale",
                currency="PKR",
                total="14194.81",
            ),
        ),
    )


# ---------------------------------------------------------------- field reader
def test_reads_all_fields_from_clean_text() -> None:
    assert read_fields(DOC) == {
        "invoice_number": "SYN-51430",
        "invoice_date": "2026-09-11",
        "supplier": "[MOCK] Harbour Wholesale",
        "currency": "PKR",
        "total": "14194.81",
    }


def test_reads_noisy_labels_day_first_dates_and_thousands() -> None:
    text = "BILL\nFROM: Acme Ltd\nInvoice No. syn-1\nDate: 03/04/2026\nAMT DUE: GBP 1,250.00"
    assert read_fields(text) == {
        "invoice_number": "SYN-1",
        "invoice_date": "2026-04-03",  # day-first (PK / UK convention)
        "supplier": "Acme Ltd",
        "currency": "GBP",  # taken from the total line when no Currency line exists
        "total": "1250.00",
    }


def test_tolerates_stray_quote_specks_from_scans() -> None:
    text = "\u2018From: Acme Ltd\nTOTAL\u2019 PAYABLE: GBP 7237.21\nAmt Due: GBP'83429.88"
    fields = read_fields(text)
    assert fields["supplier"] == "Acme Ltd"
    assert fields["total"] == "83429.88"


def test_missing_or_invalid_fields_are_absent_not_guessed() -> None:
    assert read_fields("Date: 31/02/2026\nnothing else") == {}


def test_last_total_wins() -> None:
    assert read_fields("Total: PKR 10.00\nTOTAL PAYABLE: PKR 12.50")["total"] == "12.50"


# ---------------------------------------------------------------- metrics
def test_cer_basics() -> None:
    assert cer("abc", "abc") == 0.0
    assert cer("a  b\nc", "a b c") == 0.0  # whitespace does not count
    assert cer("abcd", "abxd") == 0.25
    assert cer("", "") == 0.0


@given(st.text(max_size=30), st.text(max_size=30))
def test_levenshtein_is_symmetric_and_bounded(a: str, b: str) -> None:
    d = levenshtein(a, b)
    assert d == levenshtein(b, a)
    assert abs(len(a) - len(b)) <= d <= max(len(a), len(b))


# ---------------------------------------------------------------- renderer
def test_render_is_deterministic_a4_png() -> None:
    a, b = render_item(_item()), render_item(_item())
    assert hashlib.sha256(a).digest() == hashlib.sha256(b).digest()
    img = Image.open(io.BytesIO(a))
    assert img.format == "PNG"
    assert img.size == (PAGE_W, PAGE_H)


def test_noisy_render_differs_from_clean() -> None:
    assert render_item(_item()) != render_item(_item(difficulty=Difficulty.NOISY))


# ---------------------------------------------------------------- tesseract TSV
TSV = (
    "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
    "1\t1\t0\t0\t0\t0\t0\t0\t1000\t2000\t-1\t\n"
    "5\t1\t1\t1\t1\t1\t100\t200\t50\t20\t96.5\tTotal:\n"
    "5\t1\t1\t1\t1\t2\t160\t200\t40\t20\t91\tPKR\n"
    "5\t1\t1\t1\t2\t1\t100\t240\t80\t20\t88\t12.50\n"
    "5\t1\t1\t1\t2\t2\t190\t240\t10\t20\t95\t \n"
)


def test_parse_tsv_builds_lines_and_normalised_boxes() -> None:
    text, words = parse_tsv(TSV)
    assert text == "Total: PKR\n12.50"
    assert [w.text for w in words] == ["Total:", "PKR", "12.50"]
    assert words[0].bbox.x == pytest.approx(0.1)
    assert words[0].bbox.y == pytest.approx(0.1)
    assert words[0].confidence == pytest.approx(0.965)


# ---------------------------------------------------------------- trial
def test_mock_engine_trial_on_the_v1_set_is_perfect() -> None:
    """With perfect OCR the reader must get every field right: proves the reader, not OCR."""
    golden = load_set(SET_V1)
    report = run_trial(golden, lambda item: MockEngine(item.document), "2026-11-29T00:00:00+00:00")
    assert report.items == len(golden.items)
    assert report.errors == 0
    assert report.metrics["field_accuracy.overall"] == 1.0
    assert report.metrics["cer_mean"] == 0.0
    assert report.metrics["evidence_locatable"] == 1.0
    assert set(report.by_difficulty) == {"adversarial", "clean", "noisy"}


def test_engine_failure_is_counted_not_raised() -> None:
    class Broken:
        engine_id = "broken"

        def recognize(self, image: bytes) -> OcrResult:
            raise RuntimeError("boom")

    golden = load_set(SET_V1)
    report = run_trial(golden, lambda item: Broken(), "t", limit=3)
    assert report.errors == 3
    assert report.metrics["field_accuracy.overall"] == 0.0


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract not installed")
def test_tesseract_reads_a_clean_rendered_invoice() -> None:
    engine = TesseractEngine()
    result = engine.recognize(render_item(_item()))
    fields = read_fields(result.text)
    assert fields.get("invoice_number") == "SYN-51430"
    assert fields.get("total") == "14194.81"
    assert result.words and all(0 <= w.bbox.x <= 1 for w in result.words)

"""OCR trial harness (DEC-09): renderer, TSV parsing, field reader, metrics and the trial run."""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from PIL import Image

from azinco_worker.goldens.core import load_set
from azinco_worker.goldens.model import Difficulty, Expected, ExpectedFields, Item, sha256
from azinco_worker.ocr import (
    MockEngine,
    OcrError,
    OcrResult,
    TesseractEngine,
    cer,
    read_fields,
    read_fields_voted,
    run_trial,
)
from azinco_worker.ocr.engines import parse_tsv
from azinco_worker.ocr.metrics import levenshtein
from azinco_worker.ocr.render import PAGE_H, PAGE_W, render_item


def _repo_goldens() -> Path:
    if env := os.environ.get("AZINCO_GOLDENS_DIR"):
        return Path(env)
    parents = Path(__file__).resolve().parents
    return parents[3] / "goldens" if len(parents) > 3 else Path("/nonexistent")


GOLDENS = _repo_goldens()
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
@pytest.mark.skipif(not SET_V1.is_dir(), reason="repository goldens/ not available here")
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


@pytest.mark.skipif(not SET_V1.is_dir(), reason="repository goldens/ not available here")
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


# ---------------------------------------------------------------- Urdu (DEC-09 Urdu set)
SET_UR = GOLDENS / "sets" / "invoices-synthetic-ur" / "v1"
LRM, RLM = chr(0x200E), chr(0x200F)  # invisible direction marks that OCR engines emit


def test_reads_urdu_labels_in_logical_order() -> None:
    text = "انوائس\nمنجانب: گرینائٹ پراپرٹیز\nبل نمبر: SYN-15917\nتاریخ: 22/07/2026\n"
    text += "کرنسی: PKR\nکل رقم: PKR 162575.32"
    assert read_fields(text) == {
        "invoice_number": "SYN-15917",
        "invoice_date": "2026-07-22",
        "supplier": "گرینائٹ پراپرٹیز",
        "currency": "PKR",
        "total": "162575.32",
    }


def test_reads_visual_order_lines_direction_marks_and_urdu_digits() -> None:
    text = f"بل نمبر: SYN-15917{RLM}\nPKR کرنسی:{LRM}\nPKR 162575.32 کل رقم:{LRM}\n"
    text += "تاریخ: ۲۲/۰۷/۲۰۲۶"
    fields = read_fields(text)
    assert fields["invoice_number"] == "SYN-15917"
    assert fields["currency"] == "PKR"
    assert fields["total"] == "162575.32"
    assert fields["invoice_date"] == "2026-07-22"  # Urdu digits normalised


def test_arabic_letter_forms_become_urdu_forms() -> None:
    arabic_yeh_kaf = "منجانب: " + "كي"  # Arabic kaf + Arabic yeh
    assert read_fields(arabic_yeh_kaf)["supplier"] == "کی"  # Urdu kaf + Urdu yeh


def test_urdu_set_composition_and_determinism() -> None:
    from azinco_worker.goldens.synth_ur import generate_ur

    a, b = generate_ur(), generate_ur()
    assert [i.document_sha256 for i in a] == [i.document_sha256 for i in b]
    assert len(a) == 60
    assert sum(i.render_style == "nastaliq" for i in a) == 15 + 8 + 3
    assert all(i.language == "ur" and i.jurisdiction == "PK" for i in a)
    assert {f for i in a for f in i.expected.flags} == {
        "prompt_injection",
        "totals_mismatch",
        "duplicate",
    }


@pytest.mark.skipif(not SET_UR.is_dir(), reason="repository goldens/ not available here")
def test_urdu_pages_render_right_aligned_and_deterministic() -> None:
    golden = load_set(SET_UR)
    nastaliq = next(i for i in golden.items if i.render_style == "nastaliq")
    png = render_item(nastaliq)
    assert png == render_item(nastaliq)
    img = Image.open(io.BytesIO(png)).convert("L")
    # Urdu lines are right-aligned: ink in the right half of the top band, little on the left.
    top = img.crop((0, 60, PAGE_W, 260))
    left, right = top.crop((0, 0, PAGE_W // 2, 200)), top.crop((PAGE_W // 2, 0, PAGE_W, 200))

    def ink(im: Image.Image) -> int:
        histogram = im.histogram()  # 256 bins for an "L" image
        return sum(histogram[:128])

    assert ink(right) > 5 * max(ink(left), 1)


@pytest.mark.skipif(not SET_UR.is_dir(), reason="repository goldens/ not available here")
def test_mock_engine_trial_on_the_urdu_set_is_perfect() -> None:
    golden = load_set(SET_UR)
    report = run_trial(golden, lambda item: MockEngine(item.document), "t")
    assert report.metrics["field_accuracy.overall"] == 1.0
    assert report.metrics["evidence_locatable"] == 1.0
    assert set(report.by_style) == {"naskh", "nastaliq"}


def test_non_tsv_output_is_an_error_not_an_empty_page(tmp_path: Path) -> None:
    if sys.platform == "win32":
        fake = tmp_path / "tesseract.bat"
        fake.write_text("@echo off\r\necho tesseract 0.0\r\nexit /b 0\r\n", encoding="utf-8")
    else:
        fake = tmp_path / "tesseract"
        fake.write_text("#!/bin/sh\necho 'tesseract 0.0'\nexit 0\n", encoding="utf-8")
        fake.chmod(0o755)
        try:
            subprocess.run([str(fake)], capture_output=True, check=False)
        except PermissionError:
            pytest.skip("tmp_path is mounted noexec (hardened container /tmp)")
    engine = TesseractEngine(binary=str(fake))
    with pytest.raises(OcrError, match="no TSV"):
        engine.recognize(b"png")


def _has_urdu() -> bool:
    binary = shutil.which("tesseract")
    if binary is None:
        return False
    langs = subprocess.run(
        [binary, "--list-langs"], capture_output=True, text=True, check=False
    ).stdout
    return "urd" in langs.split()


@pytest.mark.skipif(not _has_urdu(), reason="tesseract Urdu data (urd) not installed")
@pytest.mark.skipif(not SET_UR.is_dir(), reason="repository goldens/ not available here")
def test_tesseract_reads_a_clean_naskh_bill() -> None:
    golden = load_set(SET_UR)
    item = next(
        i for i in golden.items if i.render_style == "naskh" and i.difficulty is Difficulty.CLEAN
    )
    result = TesseractEngine(languages="urd+eng").recognize(render_item(item))
    assert read_fields(result.text).get("invoice_date") == str(item.expected.fields.invoice_date)


def test_reader_falls_back_to_value_shapes_when_labels_are_unreadable() -> None:
    # Urdu labels garbled by OCR; values still have their usual shapes.
    text = "SYN-68662: ب\n28/03_ /2026\nPKR : رنسی\nPKR 310041.65 طا رق"
    assert read_fields(text) == {
        "invoice_number": "SYN-68662",
        "invoice_date": "2026-03-28",
        "currency": "PKR",
        "total": "310041.65",
    }


def test_labelled_values_win_over_fallback_shapes() -> None:
    text = "Invoice No: INV-1001\nRef: ABC-999\nDate: 05/11/2026\nTotal: GBP 10.00\nUSD 99.00"
    fields = read_fields(text)
    assert (fields["invoice_number"], fields["total"], fields["currency"]) == (
        "INV-1001",
        "10.00",
        "GBP",
    )


def test_fallback_ignores_impossible_dates_and_unknown_codes() -> None:
    assert read_fields("31/02/2026\nXYZ 10.00") == {}


def test_vowel_marks_are_ignored_in_names() -> None:
    assert read_fields("منجانب : ساحل ٹُریڈرز")["supplier"] == "ساحل ٹریڈرز"


def test_table_rules_and_end_punctuation_are_not_part_of_a_name() -> None:
    assert read_fields("منجانب : کریسنٹ | اسٹیٹس .")["supplier"] == "کریسنٹ اسٹیٹس"


def test_reader_tolerates_common_ocr_damage_to_dates_and_the_supplier_label() -> None:
    fields = read_fields("منجاب : ساحل ٹریڈرز\nتاریخ 28/05,_/2026:&,t")
    assert fields["supplier"] == "ساحل ٹریڈرز"
    assert fields["invoice_date"] == "2026-05-28"


def test_voting_takes_the_majority_then_the_earliest_reading() -> None:
    texts = ["Invoice No: INV-1\nTotal: GBP 10.00", "Invoice No: INV-7", "Invoice No: INV-7"]
    assert read_fields_voted(texts) == {
        "invoice_number": "INV-7",
        "total": "10.00",
        "currency": "GBP",
    }
    assert read_fields_voted(["Total: GBP 1.00", "Total: GBP 2.00"])["total"] == "1.00"
    assert read_fields_voted(["Invoice No: INV-1"]) == read_fields("Invoice No: INV-1")


def test_pre_rendered_pages_are_hash_checked(tmp_path: Path) -> None:
    import dataclasses

    from azinco_worker.ocr.pages import PageStore, write_pages

    golden = load_set(SET_V1)
    small = dataclasses.replace(golden, items=golden.items[:2])
    assert write_pages(small, tmp_path, "render-test") == 2
    store = PageStore(tmp_path, small, "render-test")
    item = small.items[0]
    assert store.page(item) == render_item(item)
    with pytest.raises(OcrError, match="render_version"):
        PageStore(tmp_path, small, "render-other")
    assert store.check_all() == []
    # Re-compressing a page keeps its pixels, so it still passes.
    path = tmp_path / f"{item.item_id}.png"
    with Image.open(path) as img:
        img.save(path, format="PNG", compress_level=9)
    assert store.page(item) != b"" and store.check_all() == []
    blank = Image.new("L", (PAGE_W, PAGE_H), 255)
    blank.save(path, format="PNG")
    assert store.check_all() == [item.item_id]
    with pytest.raises(OcrError, match="hash mismatch"):
        store.page(item)
    with pytest.raises(OcrError, match="no page"):
        store.page(golden.items[5])

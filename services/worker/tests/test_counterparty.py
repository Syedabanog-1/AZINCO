from __future__ import annotations

from azinco_worker.validation import match_counterparty

KNOWN = ["گرینائٹ ہول سیل", "گرینائٹ سپلائیز", "جونیپر پراپرٹیز", "Harbor Traders Ltd"]


def test_ocr_damage_is_matched_to_the_known_name() -> None:
    m = match_counterparty("کرینانٹ ہول سیل", KNOWN)  # kaf for gaf, nun for hamza
    assert m is not None and m.name == "گرینائٹ ہول سیل"
    m = match_counterparty("جونیپرپراپرٹیز", KNOWN)  # missing space
    assert m is not None and m.name == "جونیپر پراپرٹیز"
    m = match_counterparty("HARBOR TRADERS LTD.", KNOWN)
    assert m is not None and m.name == "Harbor Traders Ltd"


def test_unclear_or_unknown_names_are_not_matched() -> None:
    assert match_counterparty("گرینائٹ", KNOWN) is None  # equally close to two names
    assert match_counterparty("ساحل ٹریڈرز", KNOWN) is None  # new counterparty
    assert match_counterparty("", KNOWN) is None
    assert match_counterparty("گرینائٹ ہول سیل", []) is None

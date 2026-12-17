"""Unit tests for onboarding CoA profile selection and Client Mapping CSV validation."""

from __future__ import annotations

import pytest

from azinco_api.onboarding.coa import (
    CoaOnboardingError,
    ledger_account_payloads,
    load_coa_template,
    parse_client_mapping_csv,
)


def test_load_v1_template_and_select_for_profile() -> None:
    tpl = load_coa_template("v1")
    assert tpl.usable_for_clients is True
    selected = tpl.select_for_profile(
        entity_type="private_limited",
        business_type="services",
        sales_tax_registered=True,
    )
    assert len(selected) > 0
    assert all(a.ledger_class is not None for a in selected)
    payloads = ledger_account_payloads(selected, "00000000-0000-0000-0000-000000000001", "PKR")
    assert len(payloads) == len(selected)
    assert payloads[0]["currency"] == "PKR"


def test_draft_template_is_refused_for_onboarding() -> None:
    tpl = load_coa_template("v3")
    assert tpl.usable_for_clients is False
    with pytest.raises(CoaOnboardingError, match="Reviewer of Record"):
        tpl.select_for_profile(
            entity_type="private_limited",
            business_type="shop",
            sales_tax_registered=False,
        )


def test_memorandum_and_unknown_codes_rejected() -> None:
    tpl = load_coa_template("v1")
    with pytest.raises(CoaOnboardingError, match="Unknown template codes"):
        tpl.select_for_profile(
            entity_type="private_limited",
            business_type="shop",
            sales_tax_registered=False,
            include=["99999"],
        )
    memo_code = next(a.code for a in tpl.accounts if a.ledger_class is None)
    with pytest.raises(CoaOnboardingError, match="Memorandum codes"):
        tpl.select_for_profile(
            entity_type="private_limited",
            business_type="shop",
            sales_tax_registered=False,
            include=[memo_code],
        )


def test_parse_client_mapping_csv_valid() -> None:
    tpl = load_coa_template("v1")
    first_postable = next(a for a in tpl.accounts if a.ledger_class is not None)
    csv_text = (
        "Client GL code,Client account name,Master GL code\n"
        f"100-CASH,Petty Cash,{first_postable.code}\n"
    )
    entries = parse_client_mapping_csv(csv_text, tpl)
    assert len(entries) == 1
    assert entries[0].client_gl_code == "100-CASH"
    assert entries[0].master_gl_code == first_postable.code
    assert entries[0].ledger_class == first_postable.ledger_class


def test_parse_client_mapping_csv_rejects_bad_rows() -> None:
    tpl = load_coa_template("v1")
    memo_code = next(a.code for a in tpl.accounts if a.ledger_class is None)
    first_postable = next(a for a in tpl.accounts if a.ledger_class is not None)

    with pytest.raises(CoaOnboardingError, match="missing columns"):
        parse_client_mapping_csv("Code,Name\n1,Cash\n", tpl)

    bad_csv = (
        "Client GL code,Client account name,Master GL code\n"
        f"100-A,Cash,{first_postable.code}\n"
        "100-A,Cash Duplicate,99999\n"
        f"100-B,Memo,{memo_code}\n"
    )
    with pytest.raises(CoaOnboardingError) as exc_info:
        parse_client_mapping_csv(bad_csv, tpl)
    msg = str(exc_info.value)
    assert "mapped twice" in msg
    assert "memorandum code" in msg

"""Onboarding chart-of-accounts selection and Client Mapping validation (Step 1.7, ADR-0017)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from azinco_api.onboarding import coa
from azinco_api.onboarding.coa import (
    CoaOnboardingError,
    load_master_template,
    parse_client_mapping_csv,
    select_for_profile,
)

HEADER = "Client GL code,Client account name,Master GL code\n"


@pytest.fixture
def approved_v3(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A copy of the rule packs where v3 carries a (test) approval record."""
    root = tmp_path / "rule-packs"
    shutil.copytree(coa.rule_packs_dir() / "coa", root / "coa")
    meta_path = root / "coa" / "master" / "v3" / "template.json"
    meta = json.loads(meta_path.read_text("utf-8"))
    meta["status"] = "provisional"
    meta["approval"].update(approved_by="Test Reviewer", licence="TEST", approved_on="2026-12-18")
    meta_path.write_text(json.dumps(meta), "utf-8")
    monkeypatch.setenv("AZINCO_RULE_PACKS_DIR", str(root))
    return root


def codes(selection: coa.Selection) -> set[str]:
    return {a.code for a in selection.accounts}


def test_v1_gives_core_plus_includes_with_a_note() -> None:
    sel = select_for_profile(
        load_master_template("v1"),
        entity_type="private_limited",
        business_type="services",
        sales_tax_registered=True,
        include=["31001", " 31009 "],
    )
    assert len(sel.accounts) == 53 and {"31001", "31009"} <= codes(sel)
    assert any("no profile rules" in n for n in sel.notes)
    assert all(a.ledger_class is not None for a in sel.accounts)


def test_draft_template_is_refused() -> None:
    with pytest.raises(CoaOnboardingError, match="Reviewer of Record"):
        select_for_profile(
            load_master_template("v3"),
            entity_type="private_limited",
            business_type="shop",
            sales_tax_registered=False,
        )


@pytest.mark.parametrize(
    ("entity", "business", "registered", "present", "absent"),
    [
        ("private_limited", "factory", True, {"31001", "31009", "21601", "51010"}, {"31005"}),
        ("llc", "mall", False, {"31001", "41008", "51011"}, {"21601", "12201"}),
        ("sole_proprietorship", "shop", False, {"31005", "31006", "22205"}, {"31001", "81001"}),
        ("partnership", "services", True, {"31007", "31008", "21602"}, {"51010"}),
    ],
)
def test_profile_rules_with_an_approved_template(
    approved_v3: Path,
    entity: str,
    business: str,
    registered: bool,
    present: set[str],
    absent: set[str],
) -> None:
    sel = select_for_profile(
        load_master_template("v3"),
        entity_type=entity,
        business_type=business,
        sales_tax_registered=registered,
    )
    assert present <= codes(sel) and not (absent & codes(sel))
    assert sel.notes == ()


def test_entity_type_other_is_not_treated_as_a_company(approved_v3: Path) -> None:
    sel = select_for_profile(
        load_master_template("v3"),
        entity_type="other",
        business_type="other",
        sales_tax_registered=False,
    )
    assert not ({"31001", "31009", "21606", "81001"} & codes(sel))
    assert any("Entity type 'other'" in n for n in sel.notes)


def test_template_that_fails_validation_is_refused(
    approved_v3: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    csv_path = approved_v3 / "coa" / "master" / "v3" / "accounts.csv"
    csv_path.write_text(csv_path.read_text("utf-8").replace(",Liabilities,", ",Assets,", 1))
    with pytest.raises(CoaOnboardingError, match="failed validation"):
        load_master_template("v3")


@pytest.mark.parametrize("version", ["v0", "v1/../v2", "latest", "v9999"])
def test_bad_or_unknown_versions_are_refused(version: str) -> None:
    with pytest.raises(CoaOnboardingError):
        load_master_template(version)


def test_unknown_profile_values_are_refused() -> None:
    with pytest.raises(CoaOnboardingError, match="entity type"):
        select_for_profile(
            load_master_template("v1"),
            entity_type="trust",
            business_type="shop",
            sales_tax_registered=False,
        )


def test_client_mapping_accepts_selected_codes() -> None:
    tpl = load_master_template("v1")
    entries = parse_client_mapping_csv(
        "\ufeff" + HEADER + "1000,Main bank,11003\n1010,Cash,11001\n1000,Main bank,11003\n,,\n",
        tpl,
        ["11003", "11001"],
    )
    assert [(e.client_gl_code, e.master_gl_code) for e in entries] == [
        ("1000", "11003"),
        ("1010", "11001"),
    ]
    assert entries[0].master_account_name == "Bank current accounts"


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("A,B\n1,2\n", "missing columns"),
        (HEADER, "no rows"),
        (HEADER + "1000,Bank,\n", "both required"),
        (HEADER + "1000,Bank,11003\n1000,Bank,11001\n", "mapped twice"),
        (HEADER + "1000,Bank,99999\n", "not in chart template"),
        (HEADER + "1000,Bank,91001\n", "memorandum"),
        (HEADER + "1000,Stock,12003\n", "not in this client's selected chart"),
        (HEADER + "1000;DROP,Bank,11003\n", "unsupported characters"),
    ],
)
def test_client_mapping_problems_are_refused(body: str, message: str) -> None:
    with pytest.raises(CoaOnboardingError, match=message):
        parse_client_mapping_csv(body, load_master_template("v1"), ["11003", "11001"])


def test_client_mapping_lists_every_problem() -> None:
    with pytest.raises(CoaOnboardingError) as err:
        parse_client_mapping_csv(
            HEADER + "1,a,99999\n2,b,91001\n3,c,12003\n",
            load_master_template("v1"),
            ["11003"],
        )
    assert len(err.value.problems) == 3

"""Chart-of-accounts template (ADR-0017): the provided master list loads and is used safely."""

from __future__ import annotations

import csv
import hashlib
import json
import shutil
from pathlib import Path

import pytest

from azinco_ledger.coa import (
    ClientProfile,
    CoaTemplateError,
    account_payloads,
    load_template,
)

MASTER = Path(__file__).resolve().parents[3] / "rule-packs" / "coa" / "master" / "v1"


def test_master_template_loads_and_matches_the_source_workbook() -> None:
    t = load_template(MASTER)
    assert (t.template_id, t.version, t.status) == ("azinco-master-coa", "v1", "provisional")
    assert len(t.accounts) == 283
    classes = {a.template_class for a in t.accounts}
    assert "Memorandum" in classes and "Clearing" in classes


def test_core_selection_has_no_memorandum_and_maps_every_class() -> None:
    t = load_template(MASTER)
    core = t.select()
    assert len(core) == sum(a.core for a in t.accounts) == 51
    assert all(a.ledger_class is not None for a in core)
    by_code = t.by_code()
    assert by_code["11001"].ledger_class == "asset"
    assert by_code["21601"].ledger_class == "liability"
    assert by_code["41001"].ledger_class == "revenue"
    assert by_code["51001"].ledger_class == "cogs"
    assert by_code["81001"].ledger_class == "tax"
    assert by_code["22205"].ledger_class == "clearing"
    assert by_code["91001"].ledger_class is None


def test_suspense_is_the_clearing_suspense_account() -> None:
    t = load_template(MASTER)
    assert [a.code for a in t.accounts if a.is_suspense] == ["22206"]


def test_selection_adds_chosen_codes_and_refuses_memo_or_unknown() -> None:
    t = load_template(MASTER)
    chosen = t.select(include=["22205", "22206", "12003"])
    codes = {a.code for a in chosen}
    assert {"22205", "22206", "12003"} <= codes and len(chosen) == 54
    assert [a.code for a in t.select(core=False, include=["22206"])] == ["22206"]
    with pytest.raises(CoaTemplateError, match="memorandum"):
        t.select(include=["91003"])
    with pytest.raises(CoaTemplateError, match="unknown"):
        t.select(include=["99999"])


def test_payloads_are_ledger_api_bodies() -> None:
    t = load_template(MASTER)
    body = account_payloads(t.select(core=False, include=["22206"]), "e-1", "PKR")
    assert body == [
        {
            "entity_id": "e-1",
            "code": "22206",
            "name": "Suspense",
            "account_class": "clearing",
            "is_suspense": True,
            "currency": "PKR",
        }
    ]


def _copy(tmp_path: Path) -> Path:
    target = tmp_path / "v1"
    shutil.copytree(MASTER, target)
    return target


def _edit_rows(version_dir: Path, change: dict[str, dict[str, str]]) -> None:
    path = version_dir / "accounts.csv"
    with path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    fields = list(rows[0].keys())
    for row in rows:
        row.update(change.get(row["GL code"], {}))
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"11001": {"Class": "Revenue"}}, "outside code range"),
        ({"11001": {"GL code": "11002"}}, "duplicate code"),
        ({"11001": {"GL code": "1100"}}, "5 digits"),
        ({"11001": {"Normal side": "Either"}}, "normal side"),
        ({"22205": {"Normal side": "Dr"}}, "normal side"),
        ({"11001": {"Setup": "Maybe"}}, "setup"),
        ({"11001": {"Class": "Unknown class"}}, "no ledger mapping"),
    ],
)
def test_broken_templates_are_refused(
    tmp_path: Path, change: dict[str, dict[str, str]], message: str
) -> None:
    v = _copy(tmp_path)
    _edit_rows(v, change)
    with pytest.raises(CoaTemplateError, match=message):
        load_template(v)


def test_changed_source_workbook_or_metadata_is_refused(tmp_path: Path) -> None:
    v = _copy(tmp_path)
    (v / "source" / "General_Chart_of_Accounts.xlsx").write_bytes(b"changed")
    with pytest.raises(CoaTemplateError, match="source_sha256"):
        load_template(v)
    v = _copy(tmp_path / "b")
    meta = json.loads((v / "template.json").read_text("utf-8"))
    meta["suspense_codes"] = ["11001"]
    (v / "template.json").write_text(json.dumps(meta), "utf-8")
    with pytest.raises(CoaTemplateError, match="suspense code must be a Clearing"):
        load_template(v)


# ------------------------------------------------------------------ v2 (draft proposal)
V2 = MASTER.parent / "v2"


def _approve(version_dir: Path) -> None:
    meta = json.loads((version_dir / "template.json").read_text("utf-8"))
    meta["status"] = "provisional"
    meta["approval"].update(approved_by="Test Reviewer", licence="TEST", approved_on="2026-12-03")
    (version_dir / "template.json").write_text(json.dumps(meta), "utf-8")


def test_v2_adds_accounts_without_changing_any_v1_account() -> None:
    v1, v2 = load_template(MASTER), load_template(V2)
    assert len(v2.accounts) == 288
    old = v1.by_code()
    new = v2.by_code()
    assert set(new) - set(old) == {"41008", "51010", "51011", "11613", "21808"}
    for code, a in old.items():
        b = new[code]
        assert (a.name, a.template_class, a.ledger_class, a.core) == (
            b.name,
            b.template_class,
            b.ledger_class,
            b.core,
        )


def test_v2_draft_cannot_be_used_for_a_client(tmp_path: Path) -> None:
    v2 = load_template(V2)
    assert v2.status == "draft" and not v2.usable_for_clients
    with pytest.raises(CoaTemplateError, match="approval by the Reviewer of Record"):
        v2.select()
    v = tmp_path / "v2"
    shutil.copytree(V2, v)
    meta = json.loads((v / "template.json").read_text("utf-8"))
    meta["status"] = "provisional"  # approval fields still empty
    (v / "template.json").write_text(json.dumps(meta), "utf-8")
    with pytest.raises(CoaTemplateError, match="approved_by"):
        load_template(v)


@pytest.mark.parametrize(
    ("profile", "must_have", "must_not_have"),
    [
        (
            ClientProfile("company", "factory", sales_tax_registered=True),
            {"31001", "31009", "21606", "81001", "12201", "21601", "51010", "51009", "12003"},
            {"31005", "41008"},
        ),
        (
            ClientProfile("sole_proprietor", "shop", sales_tax_registered=False),
            {"31005", "31006", "51201", "22205"},
            {"31001", "81001", "21601"},
        ),
        (
            ClientProfile("partnership", "mall", sales_tax_registered=True),
            {"31007", "31008", "41006", "41008", "51011", "21402", "21602"},
            {"51010"},
        ),
        (
            ClientProfile("company", "corporate", sales_tax_registered=False),
            {"11611", "21807", "11613", "21808", "31009"},
            {"12201"},
        ),
    ],
)
def test_onboarding_rules_add_equity_tax_and_industry_accounts(
    tmp_path: Path, profile: ClientProfile, must_have: set[str], must_not_have: set[str]
) -> None:
    v = tmp_path / "v2"
    shutil.copytree(V2, v)
    _approve(v)
    chosen = {a.code for a in load_template(v).for_client(profile)}
    core = {a.code for a in load_template(v).accounts if a.core}
    assert core <= chosen
    assert must_have <= chosen
    assert not (must_not_have & chosen)


def test_onboarding_rules_refuse_unknown_profiles_and_bad_codes(tmp_path: Path) -> None:
    v = tmp_path / "v2"
    shutil.copytree(V2, v)
    _approve(v)
    t = load_template(v)
    with pytest.raises(CoaTemplateError, match="entity type"):
        t.for_client(ClientProfile("trust", "shop", sales_tax_registered=False))
    meta = json.loads((v / "template.json").read_text("utf-8"))
    meta["onboarding_rules"]["sales_tax_registered"] = ["91001"]
    (v / "template.json").write_text(json.dumps(meta), "utf-8")
    with pytest.raises(CoaTemplateError, match="memorandum code 91001"):
        load_template(v)


# ------------------------------------------------------------------ v3 (Founder revision)
V3 = MASTER.parent / "v3"
COMPARE = MASTER.parents[1] / "compare_workbook.py"


def test_v3_renames_21601_only_and_keeps_21605_a_liability() -> None:
    v2, v3 = load_template(V2).by_code(), load_template(V3).by_code()
    assert set(v2) == set(v3) and len(v3) == 288
    assert v3["21601"].name == "Sales Tax / VAT"
    assert (v3["21605"].template_class, v3["21605"].ledger_class) == ("Liabilities", "liability")
    changed = {
        c
        for c in v2
        if (v2[c].name, v2[c].template_class, v2[c].normal_side, v2[c].core, v2[c].posting_note)
        != (v3[c].name, v3[c].template_class, v3[c].normal_side, v3[c].core, v3[c].posting_note)
    }
    assert changed == {"21601"}
    for code in v2:  # one-to-one mapping for clients on v2
        assert (v2[code].template_class, v2[code].ledger_class) == (
            v3[code].template_class,
            v3[code].ledger_class,
        )


def test_v3_is_a_draft_and_records_the_received_workbook() -> None:
    t = load_template(V3)
    assert t.status == "draft" and not t.usable_for_clients
    changes = json.loads((V3 / "changes.json").read_text("utf-8"))
    received = V3 / changes["received_workbook"]["file"]
    assert (
        hashlib.sha256(received.read_bytes()).hexdigest()
        == (changes["received_workbook"]["sha256"])
    )
    applied = {e["code"]: e["applied"] for e in changes["received_workbook"]["edits"]}
    assert applied == {"21601": "Sales Tax / VAT", "21605": False}


def test_received_workbook_edit_to_21605_is_refused_by_the_template_rules(tmp_path: Path) -> None:
    v = tmp_path / "v3"
    shutil.copytree(V3, v)
    _edit_rows(v, {"21605": {"Class": "Assets"}})
    with pytest.raises(CoaTemplateError, match="outside code range") as err:
        load_template(v)
    assert "does not fit class" in str(err.value)


def test_statement_section_must_fit_the_class(tmp_path: Path) -> None:
    v = _copy(tmp_path)
    _edit_rows(v, {"11001": {"Statement section": "Current liabilities"}})
    with pytest.raises(CoaTemplateError, match="statement section"):
        load_template(v)


def test_compare_workbook_reports_the_founder_edits() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("compare_workbook", COMPARE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    received = V3 / "received" / "General_Chart_of_Accounts_3.xlsx"
    diffs, rules = module.compare(V2 / "source" / "General_Chart_of_Accounts.xlsx", received)
    assert "Master COA: 21601 Account name: 'Output indirect tax on sales' -> 'Sales Tax'" in diffs
    assert "21605: class 'Assets' is outside code range 2xxxx" in rules
    diffs, rules = module.compare(
        V2 / "source" / "General_Chart_of_Accounts.xlsx",
        V3 / "source" / "General_Chart_of_Accounts.xlsx",
    )
    assert rules == []

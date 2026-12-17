"""Opening trial balance -> draft opening journal (step 1.7): mapping, balance, warnings."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from azinco_ledger.coa import load_template
from azinco_ledger.domain import EvidenceType, prepare_lines
from azinco_ledger.opening_balances import (
    OpeningBalanceError,
    TrialBalanceLine,
    build_opening_journal,
    read_client_mapping,
    read_trial_balance,
)

MASTER = Path(__file__).resolve().parents[3] / "rule-packs" / "coa" / "master"
V1 = load_template(MASTER / "v1")
ENTITY, DOC = uuid.uuid4(), uuid.uuid4()
CODES = ("11003", "12001", "21001", "31001", "31009", "41001", "22206", "11001")
IDS = {c: uuid.uuid4() for c in CODES}
MAPPING = {
    "1000": "11003",  # bank
    "1200": "12001",  # stock
    "2000": "21001",  # suppliers
    "3000": "31001",  # share capital
    "3100": "31009",  # retained earnings
    "4000": "41001",  # sales
    "2900": "22206",  # suspense
    "1010": "11001",  # cash
    "9000": "91001",  # memorandum
    "8888": "11005",  # in template, but the entity has no such account
}


def tb(code: str, debit: str = "0", credit: str = "0") -> TrialBalanceLine:
    return TrialBalanceLine(
        code, f"Account {code}", Decimal(debit.replace(",", "")), Decimal(credit.replace(",", ""))
    )


def build(lines: list[TrialBalanceLine]):  # type: ignore[no-untyped-def]
    return build_opening_journal(
        lines=lines,
        mapping=MAPPING,
        template=V1,
        account_ids=IDS,
        entity_id=ENTITY,
        functional_currency="PKR",
        opening_date=date(2026, 6, 30),
        document_id=DOC,
    )


def test_balanced_trial_balance_becomes_a_balanced_draft_with_evidence() -> None:
    j = build(
        [
            tb("1000", debit="1,500,000.50"),
            tb("1200", debit="250000"),
            tb("2000", credit="300000.50"),
            tb("3000", credit="1000000"),
            tb("3100", credit="450000"),
            tb("1010"),  # zero line skipped
        ]
    )
    assert j.total_debit == j.total_credit == Decimal("1750000.50")
    assert j.skipped_zero_lines == ("1010",)
    assert j.warnings == ()
    assert j.draft.source == "opening" and j.draft.journal_date == date(2026, 6, 30)
    assert len(j.draft.lines) == 5
    for line in j.draft.lines:
        assert line.evidence_type is EvidenceType.OPENING and line.document_id == DOC
        assert line.memo and line.memo.startswith("Opening balance: ")
    assert {line.account_id for line in j.draft.lines} == {
        IDS[c] for c in ("11003", "12001", "21001", "31001", "31009")
    }
    prepare_lines(j.draft, "PKR")  # the Ledger Service accepts it


def test_unbalanced_trial_balance_is_refused_not_sent_to_suspense() -> None:
    with pytest.raises(OpeningBalanceError, match=r"does not balance.*difference 0\.01"):
        build([tb("1000", debit="100.01"), tb("3000", credit="100")])


@pytest.mark.parametrize(
    ("lines", "message"),
    [
        ([tb("7777", debit="5"), tb("3000", credit="5")], "no master GL code"),
        ([tb("9000", debit="5"), tb("3000", credit="5")], "memorandum code 91001"),
        ([tb("8888", debit="5"), tb("3000", credit="5")], "has no ledger account 11005"),
        ([tb("1000", debit="5", credit="5"), tb("3000", credit="5")], "both a debit and a credit"),
        ([tb("1000", debit="5"), tb("1000", debit="5")], "appears twice"),
        ([tb("1000", debit="5")], "does not balance"),
    ],
)
def test_problems_are_refused(lines: list[TrialBalanceLine], message: str) -> None:
    with pytest.raises(OpeningBalanceError, match=message):
        build(lines)


def test_every_problem_is_listed_at_once() -> None:
    with pytest.raises(OpeningBalanceError) as err:
        build([tb("7777", debit="5"), tb("9000", credit="5"), tb("8888", debit="1")])
    assert len(err.value.problems) == 3


def test_reviewer_warnings_for_profit_or_loss_suspense_and_opposite_side() -> None:
    j = build(
        [
            tb("1000", credit="200"),  # overdrawn bank: Cr on a Dr account
            tb("4000", credit="100"),  # sales in an opening balance
            tb("2900", debit="300"),  # suspense balance
        ]
    )
    text = " | ".join(j.warnings)
    assert len(j.warnings) == 3
    assert "Cr balance on a Dr account" in text
    assert "profit-or-loss balance" in text
    assert "clearing or suspense balance" in text


def test_draft_template_cannot_be_used(tmp_path: Path) -> None:
    v3 = load_template(MASTER / "v3")
    with pytest.raises(OpeningBalanceError, match="needs approval"):
        build_opening_journal(
            lines=[tb("1000", debit="1"), tb("3000", credit="1")],
            mapping=MAPPING,
            template=v3,
            account_ids=IDS,
            entity_id=ENTITY,
            functional_currency="PKR",
            opening_date=date(2026, 6, 30),
            document_id=DOC,
        )


def test_csv_readers(tmp_path: Path) -> None:
    tb_file = tmp_path / "tb.csv"
    tb_file.write_text(
        "\ufeffClient GL code,Client account name,Debit,Credit,Note\n"
        '1000,Bank,"1,000.25",,x\n'
        "3000,Capital,,1000.25,\n"
        ",,,,\n",
        "utf-8",
    )
    lines = read_trial_balance(tb_file)
    assert [(x.client_code, x.debit, x.credit) for x in lines] == [
        ("1000", Decimal("1000.25"), Decimal(0)),
        ("3000", Decimal(0), Decimal("1000.25")),
    ]
    map_file = tmp_path / "map.csv"
    map_file.write_text(
        "Client GL code,Client account name,Master GL code,Master account name\n"
        "1000,Bank,11003,Bank current accounts\n3000,Capital,31001,\n",
        "utf-8",
    )
    assert read_client_mapping(map_file) == {"1000": "11003", "3000": "31001"}


@pytest.mark.parametrize("amount", ["-5", "1e3", "12.34567", "abc", "1.5.2"])
def test_csv_amounts_must_be_plain_decimals(tmp_path: Path, amount: str) -> None:
    f = tmp_path / "tb.csv"
    f.write_text(f"Client GL code,Client account name,Debit,Credit\n1000,Bank,{amount},\n", "utf-8")
    with pytest.raises(OpeningBalanceError, match="plain positive number"):
        read_trial_balance(f)


def test_csv_mapping_refuses_conflicts(tmp_path: Path) -> None:
    f = tmp_path / "map.csv"
    f.write_text(
        "Client GL code,Client account name,Master GL code\n1000,Bank,11003\n1000,Bank,11004\n",
        "utf-8",
    )
    with pytest.raises(OpeningBalanceError, match="mapped twice"):
        read_client_mapping(f)


amounts = st.decimals(min_value=Decimal("0.0001"), max_value=Decimal("999999999"), places=4)


@given(st.lists(amounts, min_size=1, max_size=5), st.lists(amounts, min_size=1, max_size=5))
def test_property_balanced_input_always_gives_a_ledger_valid_draft(
    debits: list[Decimal], credits: list[Decimal]
) -> None:
    # Make credits equal debits by adding the difference to the side that is short.
    diff = sum(debits, Decimal(0)) - sum(credits, Decimal(0))
    if diff > 0:
        credits = [*credits, diff]
    elif diff < 0:
        debits = [*debits, -diff]
    codes = [f"D{i}" for i in range(len(debits))] + [f"C{i}" for i in range(len(credits))]
    mapping = dict.fromkeys(codes, "11003") | {c: "21001" for c in codes if c.startswith("C")}
    lines = [tb(f"D{i}", debit=str(d)) for i, d in enumerate(debits)] + [
        tb(f"C{i}", credit=str(c)) for i, c in enumerate(credits)
    ]
    j = build_opening_journal(
        lines=lines,
        mapping=mapping,
        template=V1,
        account_ids=IDS,
        entity_id=ENTITY,
        functional_currency="PKR",
        opening_date=date(2026, 6, 30),
        document_id=DOC,
    )
    assert j.total_debit == j.total_credit
    prepared = prepare_lines(j.draft, "PKR")
    assert sum(p.base_debit for p in prepared) == sum(p.base_credit for p in prepared)

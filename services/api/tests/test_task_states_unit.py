"""Task state machine, quote arithmetic and checklist (Step 1.5, ADR-0026). No database."""

from __future__ import annotations

import importlib.util
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from azinco_api.db.migrations.versions import __path__ as versions_path
from azinco_api.tasks.checklist import lines_for, load_pack
from azinco_api.tasks.pricing import QuoteIn, QuoteLineIn, compute, money, quote_sha256
from azinco_api.tasks.states import (
    LABELS,
    MODELS,
    STATES,
    TRANSITIONS,
    allowed_from,
    find,
    reachable,
)


def _migration() -> Any:
    path = Path(versions_path[0]) / "0020_tasks_quotes.py"
    spec = importlib.util.spec_from_file_location("m0020", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_database_table_is_the_code_table() -> None:
    in_code = {
        (t.source, t.target, m, t.actor, t.reason_required) for t in TRANSITIONS for m in t.models
    }
    assert set(_migration().TRANSITIONS) == in_code


def test_base_standard_4_3_paths() -> None:
    # Main path (advance and balance).
    assert find("draft", "pending_advance", "advance_balance")
    advance = find("pending_advance", "in_escrow", "advance_balance")
    assert advance is not None and advance.actor == "payment"
    assert find("in_review", "pending_balance_approval", "advance_balance")
    settle = find("pending_balance_approval", "completed_settled", "advance_balance")
    assert settle is not None and settle.actor == "payment"
    # Pay-on-completion variant: Engagement Confirmed and Pending Payment instead.
    assert find("draft", "pending_advance", "pay_on_completion") is None
    assert find("draft", "engagement_confirmed", "pay_on_completion")
    assert find("in_review", "pending_payment", "pay_on_completion")
    assert find("in_review", "pending_balance_approval", "pay_on_completion") is None
    assert reachable("advance_balance") == set(STATES) - {"engagement_confirmed", "pending_payment"}
    assert reachable("pay_on_completion") == set(STATES) - {
        "pending_advance",
        "pending_balance_approval",
    }
    # Disputed and Cancelled end in Closed; Completed & Settled in Archived.
    assert {t.target for t in allowed_from("disputed", "retainer")} == {"closed"}
    assert {t.target for t in allowed_from("completed_settled", "retainer")} == {"archived"}
    assert allowed_from("closed", "advance_balance") == []
    assert set(LABELS) == set(STATES)
    assert LABELS["in_escrow"] == "In Escrow (Work Active)"


@settings(max_examples=400, deadline=None)
@given(
    model=st.sampled_from(MODELS),
    targets=st.lists(st.sampled_from(STATES), min_size=1, max_size=25),
)
def test_no_work_before_payment_or_confirmation_and_no_release_before_payment(
    model: str, targets: list[str]
) -> None:
    """Walk the table with random requested moves; illegal ones are refused (state unchanged)."""
    state = "draft"
    seen_actors: list[str] = []
    for target in targets:
        t = find(state, target, model)
        if t is None:
            continue  # refused: the state does not change
        if t.target == "in_escrow" and state in ("pending_advance", "engagement_confirmed"):
            # Work starts only after the advance, or a confirmed engagement under pay on completion.
            assert (t.actor == "payment") if model != "pay_on_completion" else (t.actor == "staff")
            assert "quote" in seen_actors
        if t.target == "completed_settled":
            assert t.actor == "payment"
            assert any(a == "reviewer_licensed" for a in seen_actors)
        if t.target in ("pending_balance_approval", "pending_payment"):
            assert t.actor == "reviewer_licensed"
        seen_actors.append(t.actor)
        state = t.target
    assert state in STATES


def test_reasons_are_required_where_a_person_stops_or_disputes() -> None:
    needs = {(t.source, t.target) for t in TRANSITIONS if t.reason_required}
    assert ("in_escrow", "awaiting_client_info") in needs
    assert ("in_review", "in_escrow") in needs
    assert all(
        t.target in ("cancelled", "disputed", "closed") or t.source in ("in_escrow", "in_review")
        for t in TRANSITIONS
        if t.reason_required
    )


def test_money_rounds_half_up_and_totals_add() -> None:
    assert money(Decimal("0.005")) == Decimal("0.01")
    assert money(Decimal("2.675")) == Decimal("2.68")
    out = compute(
        [
            QuoteLineIn(
                description="Documents processed",
                quantity=Decimal("120"),
                unit_price=Decimal("150.50"),
            ),
            QuoteLineIn(
                description="Bank reconciliation", quantity=Decimal("1"), unit_price=Decimal("5000")
            ),
            QuoteLineIn(
                description="Rush handling", quantity=Decimal("0.333"), unit_price=Decimal("1000")
            ),
        ],
        Decimal("50"),
    )
    assert [line["amount"] for line in out["lines"]] == ["18060.00", "5000.00", "333.00"]
    assert out["subtotal"] == Decimal("23393.00") and out["advance_amount"] == Decimal("11696.50")
    assert (
        compute(
            [QuoteLineIn(description="Retainer cover", quantity=Decimal(1), unit_price=Decimal(0))],
            None,
        )["advance_amount"]
        is None
    )


@settings(max_examples=200, deadline=None)
@given(
    rows=st.lists(
        st.tuples(
            st.decimals(min_value=0, max_value=10_000, places=4),
            st.decimals(min_value=0, max_value=100_000, places=4),
        ),
        min_size=1,
        max_size=20,
    ),
    pct=st.decimals(min_value=1, max_value=100, places=2),
)
def test_quote_figures_recompute(rows: list[tuple[Decimal, Decimal]], pct: Decimal) -> None:
    lines = [QuoteLineIn(description="Line item", quantity=q, unit_price=p) for q, p in rows]
    out = compute(lines, pct)
    assert out["subtotal"] == sum(Decimal(line["amount"]) for line in out["lines"])
    assert out["advance_amount"] == money(out["subtotal"] * pct / 100)
    assert out["advance_amount"] <= out["subtotal"]


def test_quote_input_and_fingerprint() -> None:
    today = datetime.now(UTC).date()
    base: dict[str, Any] = {
        "pricing_model": "fixed_fee",
        "lines": [{"description": "Monthly bookkeeping", "quantity": "1", "unit_price": "100"}],
        "includes": "Bookkeeping for the period.",
        "requote_triggers": "More than 200 documents.",
        "valid_until": (today + timedelta(days=30)).isoformat(),
    }
    QuoteIn.model_validate(base)
    for change, msg in (
        ({"valid_until": (today + timedelta(days=91)).isoformat()}, "90 days"),
        ({"valid_until": (today - timedelta(days=1)).isoformat()}, "90 days"),
        ({"lines": []}, "at least 1"),
        ({"requote_triggers": "x"}, "at least 10"),
        ({"pricing_model": "hourly"}, "Input should be"),
        (
            {"lines": [{"description": "Bad", "quantity": "-1", "unit_price": "1"}]},
            "greater than or equal",
        ),
    ):
        with pytest.raises(ValidationError, match=msg):
            QuoteIn.model_validate({**base, **change})
    assert quote_sha256({"a": 1, "b": "2"}) == quote_sha256({"b": "2", "a": 1})


def test_checklist_is_the_union_of_the_services() -> None:
    pack = load_pack()
    assert pack.status == "draft"
    lines = {line.code: line for line in lines_for(pack, ["bookkeeping", "bank_reconciliation"])}
    assert lines["bank_statements"].required and lines["bank_statements"].services == (
        "bookkeeping",
        "bank_reconciliation",
    )
    assert lines["sales_invoices"].required and not lines["cash_records"].required
    assert "payroll_register" not in lines
    tax = {line.code: line for line in lines_for(pack, ["income_tax_records"])}
    assert tax["sales_invoices"].required is False  # optional for income tax records only

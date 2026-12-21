"""Engagement letter template and renderer (Step 1.4, ADR-0025). No database."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from azinco_api.db.migrations.versions import __path__ as versions_path
from azinco_api.engagement.letter import (
    REQUIRED_SECTIONS,
    EngagementTerms,
    LetterError,
    LetterTemplateError,
    load_template,
    money,
    parse_template,
    percent,
    render_letter,
    sha256_text,
)
from azinco_api.onboarding.coa import rule_packs_dir

BASE: dict[str, Any] = {
    "services": ["bank_reconciliation", "bookkeeping"],
    "period_start": "2026-07-01",
    "period_end": "2027-06-30",
    "delivery_mode": "mode_b",
    "payment_model": "advance_balance",
    "fee_currency": "PKR",
    "advance_percent": "50",
}


def _raw() -> dict[str, Any]:
    path = rule_packs_dir() / "engagement" / "letter" / "v1" / "template.json"
    data: dict[str, Any] = json.loads(path.read_bytes())
    return data


def _render(**terms: Any) -> str:
    return render_letter(
        load_template(),
        client_name="Synthetic Looms (Pvt) Ltd",
        jurisdiction="PK",
        terms=EngagementTerms.model_validate({**BASE, **terms}),
        letter_date=date(2026, 12, 20),
        draft=False,
    )


def test_template_is_complete_and_its_hash_is_the_one_in_eng01() -> None:
    template = load_template()
    keys = [s.key for s in template.sections]
    assert all(k in keys for k in REQUIRED_SECTIONS)
    assert template.status == "draft" and template.approvals_required == ["counsel", "founder"]
    migration = Path(versions_path[0]) / "0019_engagements.py"
    expected = f'TEMPLATE_SHA256 = "{template.sha256}"'
    hint = "the template changed: add a new template version and a new ENG-01 version"
    assert expected in migration.read_text(), hint


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda d: d["sections"].pop(), "9.1 sections"),
        (lambda d: d["sections"][0]["body"].append("Hello {nobody}"), "unknown placeholders"),
        (lambda d: d["blocks"]["payment_model"].pop("retainer"), "exactly the options"),
        (lambda d: d["services"].pop("bookkeeping"), "every service"),
        (lambda d: d["sections"][0]["body"].append({"list": "fees"}), "unknown list"),
        (lambda d: d["sections"][0]["body"].append("Bad {x:>3}"), "plain names"),
    ],
)
def test_a_broken_template_is_refused(change: Any, message: str) -> None:
    data = _raw()
    change(data)
    with pytest.raises(LetterTemplateError, match=message):
        parse_template(json.dumps(data).encode())


def test_every_clause_and_the_chosen_options_are_in_the_letter() -> None:
    text = _render()
    for clause in (
        "Period covered: 1 July 2026 to 30 June 2027.",
        "- Bookkeeping (general ledger, accounts payable and receivable)",
        "- Bank reconciliation statements",
        "Mode B - Prepare and Hand Over",
        "AI prepares, deterministic code calculates",
        "consents to the processing of its documents by the AI providers",
        "Aun Ali Zaidi, FCMA",
        "An advance of 50% of the quoted fee",
        "not held in a segregated client-money account",
        "does not mean that the money is held in escrow",
        "answers within 7 days",
        "1 round(s) of revisions",
        "change request and a revised quote",
        "limited to the fees paid for that task",
        "the laws of the Islamic Republic of Pakistan",
        "export of its records in open formats",
    ):
        assert clause in text, clause
    # Services come out in the canonical order, whatever order they were chosen in.
    assert text.index("- Bookkeeping") < text.index("- Bank and cash reconciliation")
    assert "DRAFT" not in text
    for provider in ("JazzCash", "EasyPaisa", "Stripe", "PayPal"):
        assert provider not in text  # no payment provider in a client document (PI §3)


def test_payment_models_and_money_formatting() -> None:
    text = _render(
        payment_model="retainer",
        advance_percent=None,
        monthly_fee="45000",
        included_documents=1200,
        overage_rate="150.5",
        notice_days=30,
    )
    assert "PKR 45,000.00 per month" in text and "up to 1,200 documents" in text
    assert "PKR 150.50 per document" in text and "30 days' written notice" in text

    text = _render(payment_model="pay_on_completion", credit_limit="250000", advance_percent="40")
    assert "may not exceed PKR 250,000.00" in text
    assert "advance of 40% of the quoted fee" in text  # fallback after a late payment

    assert money(Decimal("1234567.005"), "GBP") == "GBP 1,234,567.00"
    assert percent(Decimal("12.50")) == "12.5" and percent(Decimal("100")) == "100"


def test_draft_banner_and_jurisdiction_wording() -> None:
    template = load_template()
    terms = EngagementTerms.model_validate(BASE)
    draft = render_letter(
        template,
        client_name="A\nB  Ltd",
        jurisdiction="GB",
        terms=terms,
        letter_date=date(2026, 12, 20),
        draft=True,
    )
    assert draft.startswith("# AZINCO Engagement Letter\n\n> DRAFT")
    assert "Client: A B Ltd" in draft  # one line, whatever was stored
    assert "the laws of England and Wales" in draft
    with pytest.raises(LetterError, match="no approved wording for AE"):
        render_letter(
            template,
            client_name="X",
            jurisdiction="AE",
            terms=terms,
            letter_date=date(2026, 12, 20),
            draft=True,
        )
    assert sha256_text(draft) == sha256_text(draft) and len(sha256_text(draft)) == 64


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"period_end": "2026-06-30"}, "ends before it starts"),
        ({"period_end": "2030-07-01"}, "at most three years"),
        ({"advance_percent": None}, "advance_balance needs advance_percent"),
        ({"monthly_fee": "100"}, "does not use monthly_fee"),
        ({"payment_model": "retainer", "advance_percent": None}, "retainer needs monthly_fee"),
        ({"payment_model": "pay_on_completion"}, "needs credit_limit"),
        ({"services": ["bookkeeping", "bookkeeping"]}, "each service once"),
        ({"services": []}, "at least 1"),
        ({"services": ["tax_filing"]}, "Input should be"),
        ({"advance_percent": "120"}, "less than or equal to 100"),
        ({"fee_currency": "pkr"}, "pattern"),
        ({"funds_handling": "escrow"}, "Input should be"),
        ({"surprise": 1}, "Extra inputs"),
    ],
)
def test_terms_are_validated(change: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        EngagementTerms.model_validate({**BASE, **change})


def test_stored_terms_keep_decimals_as_text() -> None:
    stored = EngagementTerms.model_validate(
        {**BASE, "payment_model": "pay_on_completion", "credit_limit": "250000.50"}
    ).stored()
    assert stored["credit_limit"] == "250000.50" and stored["advance_percent"] == "50"
    assert "services" not in stored and "monthly_fee" not in stored

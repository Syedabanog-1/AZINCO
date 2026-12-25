"""Payment adapter, FX arithmetic and settlement matching (Step 1.6, ADR-0027). No database."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from datetime import date
from decimal import Decimal

import httpx
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import SecretStr, ValidationError

from azinco_api.core.config import Settings
from azinco_api.fx.rates import Conversion, cross
from azinco_api.payments.providers import (
    DISPLAY,
    CheckoutRequest,
    MockBankingProvider,
    ProviderUnavailableError,
    StripeProvider,
    WebhookRejectedError,
    sign,
    signature_header,
    verify_signature,
)
from azinco_api.payments.service import PaymentError, ReportLine, parse_report_csv, reconcile
from tests.conftest import make_settings

SECRET = "whsec_test_" + "x" * 24


def _settings(**update: object) -> Settings:
    return make_settings().model_copy(update=update)


def test_signature_is_verified_like_stripe_documents_it() -> None:
    body = b'{"id":"evt_1"}'
    now = 1_800_000_000
    header = signature_header(SECRET, body, timestamp=now)
    verify_signature(header, body, SECRET, now=now + 10)
    # A second scheme value (as during secret rotation) is accepted if one matches.
    verify_signature(f"t={now},v1={'0' * 64},v1={sign(SECRET, now, body)}", body, SECRET, now=now)
    for bad_header, bad_body, at, why in (
        (header, b'{"id":"evt_2"}', now, "does not match"),
        (header, body, now + 301, "tolerance"),
        (f"t={now}", body, now, "malformed"),
        (None, body, now, "missing"),
        (signature_header("other-secret", body, timestamp=now), body, now, "does not match"),
    ):
        with pytest.raises(WebhookRejectedError, match=why):
            verify_signature(bad_header, bad_body, SECRET, now=at)


def test_mock_banking_round_trip_and_client_labels() -> None:
    mock = MockBankingProvider(_settings(payments_mock_secret=SecretStr(SECRET)))
    assert mock.configured()
    tenant, invoice = uuid.uuid4(), uuid.uuid4()
    body, header = mock.sandbox_event(
        checkout_ref="mockpay_1",
        tenant_id=tenant,
        invoice_id=invoice,
        amount=Decimal("11530"),
        currency="PKR",
    )
    mock.verify(header, body)
    ev = mock.parse(body)
    assert ev.paid and ev.provider_ref == "mockpay_1" and ev.tenant_id == tenant
    assert ev.amount == Decimal("11530.00") and ev.currency == "PKR"
    assert not MockBankingProvider(_settings(payments_mock_secret=None)).configured()
    # Client-facing names: the domestic group is "Banking Channels"; no provider is named.
    assert DISPLAY == {"banking_channels": "Banking Channels", "card": "Card (processed by Stripe)"}
    for name in ("JazzCash", "EasyPaisa", "Bank Transfer"):
        assert name not in " ".join(DISPLAY.values())


def test_stripe_checkout_completed_event_is_read() -> None:
    stripe = StripeProvider(
        _settings(
            stripe_secret_key=SecretStr("sk_test_abc"), stripe_webhook_secret=SecretStr(SECRET)
        )
    )
    tenant, invoice = uuid.uuid4(), uuid.uuid4()
    body = json.dumps(
        {
            "id": "evt_123",
            "type": "checkout.session.completed",
            "created": int(time.time()),
            "data": {
                "object": {
                    "id": "cs_test_1",
                    "payment_status": "paid",
                    "amount_total": 1153000,
                    "currency": "pkr",
                    "metadata": {"tenant_id": str(tenant), "invoice_id": str(invoice)},
                }
            },
        }
    ).encode()
    stripe.verify(signature_header(SECRET, body), body)
    ev = stripe.parse(body)
    assert ev.paid and ev.provider_ref == "cs_test_1"
    assert (ev.amount, ev.currency, ev.invoice_id) == (Decimal("11530"), "PKR", invoice)
    unpaid = json.loads(body)
    unpaid["data"]["object"]["payment_status"] = "unpaid"
    assert not stripe.parse(json.dumps(unpaid).encode()).paid


def test_live_stripe_keys_are_refused_in_phase_1() -> None:
    with pytest.raises(ValidationError, match="test-mode key"):
        make_settings(stripe_secret_key=SecretStr("sk_live_x"))


def test_unreachable_card_provider_is_reported_as_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def no_network(*_: object, **__: object) -> httpx.Response:
        raise httpx.ConnectError("no route")

    monkeypatch.setattr(httpx.AsyncClient, "post", no_network)
    stripe = StripeProvider(_settings(stripe_secret_key=SecretStr("sk_test_abc")))
    assert not stripe.configured()  # the webhook secret is missing
    req = CheckoutRequest(
        checkout_id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        invoice_id=uuid.uuid4(),
        invoice_number="INV-2026-00001",
        amount=Decimal("1.00"),
        currency="USD",
        success_url="http://localhost:3000/",
        cancel_url="http://localhost:3000/",
    )
    with pytest.raises(ProviderUnavailableError, match="could not be reached"):
        asyncio.run(stripe.start(req))


def test_stripe_refusal_keeps_the_reason_out_of_the_client_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = [
        httpx.Response(400, json={"error": {"message": "set a business name"}}),
        httpx.Response(502, text="<html>"),
    ]

    async def refuse(*_: object, **__: object) -> httpx.Response:
        return answers.pop(0)

    monkeypatch.setattr(httpx.AsyncClient, "post", refuse)
    stripe = StripeProvider(_settings(stripe_secret_key=SecretStr("sk_test_abc")))
    req = CheckoutRequest(
        checkout_id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        invoice_id=uuid.uuid4(),
        invoice_number="INV-2026-00001",
        amount=Decimal("1.00"),
        currency="USD",
        success_url="http://localhost:3000/",
        cancel_url="http://localhost:3000/",
    )
    with pytest.raises(ProviderUnavailableError, match=r"\(400\)") as refused:
        asyncio.run(stripe.start(req))
    assert refused.value.reason == "set a business name"
    assert "business" not in str(refused.value)
    with pytest.raises(ProviderUnavailableError, match=r"\(502\)") as refused:
        asyncio.run(stripe.start(req))
    assert refused.value.reason is None


def test_cross_rates_and_converted_amounts() -> None:
    # PKR per unit: USD 280.50, GBP 355.25 -> GBP to USD is a cross rate computed in code.
    assert cross(Decimal("355.25"), Decimal("280.50")) == Decimal("1.2664884135")
    conv = Conversion(
        "PKR", cross(Decimal(1), Decimal("280.50")), Decimal(1), date(2026, 12, 20), "SANDBOX"
    )
    assert conv.rate_usd == Decimal("0.0035650624")
    usd, pkr = conv.amounts(Decimal("11530"))
    assert usd == Decimal("41.1052")  # 11530 x 0.0035650624 = 41.10516947, half-up to 4 places
    assert pkr == Decimal("11530.0000")


@settings(max_examples=200, deadline=None)
@given(
    amount=st.decimals(min_value=Decimal("0.01"), max_value=Decimal("10000000"), places=2),
    usd=st.decimals(min_value=Decimal("1"), max_value=Decimal("1000"), places=4),
)
def test_conversion_is_round_half_up_of_amount_times_rate(amount: Decimal, usd: Decimal) -> None:
    conv = Conversion("PKR", cross(Decimal(1), usd), Decimal(1), None, "SANDBOX")
    a_usd, a_pkr = conv.amounts(amount)
    assert a_pkr == amount
    assert abs(a_usd - amount / usd) < Decimal("0.0002") + amount * Decimal("1e-10")


def test_reconcile_finds_every_difference() -> None:
    ours = [
        ReportLine("a", Decimal("10.00"), "PKR"),
        ReportLine("b", Decimal("5.00"), "PKR"),
        ReportLine("c", Decimal("7.00"), "GBP"),
    ]
    theirs = [
        ReportLine("a", Decimal("10.00"), "PKR"),
        ReportLine("b", Decimal("4.00"), "PKR"),
        ReportLine("d", Decimal("1.00"), "PKR"),
    ]
    matched, exceptions = reconcile(theirs, ours)
    assert matched == 1
    assert {(e["provider_ref"], e["kind"]) for e in exceptions} == {
        ("b", "amount_mismatch"),
        ("d", "missing_in_platform"),
        ("c", "missing_in_report"),
    }
    assert reconcile(ours, ours) == (3, [])


def test_report_csv() -> None:
    lines = parse_report_csv("provider_ref,amount,currency\nmockpay_1,100.50,pkr\n")
    assert lines == [ReportLine("mockpay_1", Decimal("100.50"), "PKR")]
    with pytest.raises(PaymentError, match="columns"):
        parse_report_csv("ref,amount\nx,1\n")
    with pytest.raises(PaymentError, match="line 2"):
        parse_report_csv("provider_ref,amount,currency\nx,abc,PKR\n")

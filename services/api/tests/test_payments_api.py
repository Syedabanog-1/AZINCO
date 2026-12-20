"""Invoices, payments, webhooks and settlement against the real database (Step 1.6, migration 0021).

The full advance-and-balance path paid through the [MOCK] Banking Channels provider, FX recorded
at payment, idempotent and signature-checked webhooks, settlement reconciliation, the database's
own refusals, and the end of pay on completion after a late payment (Base Standard §5.1, §5.2,
§4.3, §9.3).
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import asyncpg
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from azinco_api.main import create_app
from azinco_api.payments.providers import signature_header
from azinco_api.payments.service import SYSTEM_USER_ID, today_pkt
from tests.db_helpers import DB_INTEGRATION, connect, set_context
from tests.engagement_support import accept_client, accept_letter, issue, staff
from tests.test_kyc_api import _client
from tests.test_onboarding import _csrf
from tests.test_onboarding_entity import _settings
from tests.test_tasks_api import TASK, _quote

pytestmark = [pytest.mark.integration, DB_INTEGRATION]

MOCK_SECRET = "test-mock-webhook-secret-" + "z" * 16
PKR_PER_USD = Decimal("280.50")
WEBHOOK = "/api/v1/payments/webhooks/mock_banking"


def _paying_settings() -> Any:
    return _settings().model_copy(update={"payments_mock_secret": SecretStr(MOCK_SECRET)})


async def _seed_rates() -> None:
    conn = await connect()
    try:
        async with conn.transaction():
            await set_context(conn, None, None)
            for code, rate in (("USD", PKR_PER_USD), ("GBP", Decimal("355.25"))):
                await conn.execute(
                    "INSERT INTO app.fx_rates (rate_date, currency, pkr_per_unit, source) "
                    "VALUES ($1, $2, $3, 'SANDBOX') "
                    "ON CONFLICT (rate_date, currency, source) DO NOTHING",
                    today_pkt() - timedelta(days=1),
                    code,
                    rate,
                )
    finally:
        await conn.close()


@dataclass
class World:
    owner: TestClient
    rev: TestClient
    admin: TestClient
    tenant_id: str


@pytest.fixture
def world() -> Iterator[Any]:
    asyncio.run(_seed_rates())
    with (
        TestClient(create_app(_paying_settings(), readiness_checks=[])) as owner,
        staff() as (
            rev,
            adm,
        ),
    ):

        def make(**terms: Any) -> World:
            tenant_id = _client(owner)
            accept_client(owner, rev, adm, tenant_id)
            r = issue(adm, tenant_id, **terms)
            assert r.status_code == 201, r.text
            assert accept_letter(owner, tenant_id, r.json()).status_code == 200
            return World(owner, rev, adm, tenant_id)

        yield make


def _post(c: TestClient, url: str, body: dict[str, Any] | None = None) -> Any:
    return c.post(url, headers=_csrf(c), json=body or {})


def _task_with_accepted_quote(w: World, **quote: Any) -> tuple[str, dict[str, Any]]:
    t = _post(w.owner, f"/api/v1/tenants/{w.tenant_id}/tasks", TASK).json()["task"]
    admin_url = f"/api/v1/platform/clients/{w.tenant_id}/tasks/{t['id']}"
    q = _post(w.admin, f"{admin_url}/quotes", _quote(**quote)).json()["quotes"][0]
    url = f"/api/v1/tenants/{w.tenant_id}/tasks/{t['id']}"
    d = _post(w.owner, f"{url}/quotes/{q['id']}/accept", {"quote_sha256": q["quote_sha256"]})
    assert d.status_code == 200, d.text
    return url, d.json()


def _pay(w: World, invoice_id: str) -> dict[str, Any]:
    base = f"/api/v1/tenants/{w.tenant_id}"
    r = _post(w.owner, f"{base}/invoices/{invoice_id}/checkout", {"method": "banking_channels"})
    assert r.status_code == 201, r.text
    assert r.json()["label"] == "Banking Channels" and r.json()["sandbox"] is True
    r = _post(w.owner, f"{base}/checkouts/{r.json()['checkout_id']}/sandbox-complete")
    assert r.status_code == 200, r.text
    result: dict[str, Any] = r.json()
    assert result["status"] == "processed"
    return result


def _event(
    tenant_id: str,
    invoice_id: str,
    ref: str,
    amount: str,
    created: int | None = None,
    event_id: str | None = None,
) -> bytes:
    return json.dumps(
        {
            "id": event_id or f"mockevt_{uuid.uuid4().hex}",
            "type": "payment.succeeded",
            "created": created or int(time.time()),
            "data": {
                "checkout_ref": ref,
                "tenant_id": tenant_id,
                "invoice_id": invoice_id,
                "amount": amount,
                "currency": "PKR",
            },
        }
    ).encode()


def test_advance_and_balance_paid_through_banking_channels(world: Any) -> None:
    w: World = world()
    url, d = _task_with_accepted_quote(w)
    assert d["task"]["state"] == "pending_advance"
    [adv] = d["invoices"]
    assert (adv["kind"], adv["status"], adv["amount"], adv["currency"]) == (
        "advance",
        "issued",
        "11530.00",
        "PKR",
    )
    assert adv["number"].startswith("INV-")

    base = f"/api/v1/tenants/{w.tenant_id}"
    listing = w.owner.get(f"{base}/invoices").json()
    methods = {m["method"]: m for m in listing["methods"]}
    assert methods["banking_channels"]["available"] is True
    assert methods["card"]["available"] is False  # no Stripe test account yet (GAP-PAY-05)
    assert "stripe" not in json.dumps(listing["methods"]).replace("processed by Stripe", "")
    assert "mock" not in json.dumps(listing)  # no provider code reaches the client

    r = _post(w.owner, f"{base}/invoices/{adv['id']}/checkout", {"method": "card"})
    assert r.status_code == 409 and r.json()["code"] == "payment_method_unavailable"
    r = _post(w.rev, f"{base}/invoices/{adv['id']}/checkout", {"method": "banking_channels"})
    assert r.status_code == 404  # reviewers do not pay for the client

    paid = _pay(w, adv["id"])
    d = w.rev.get(url).json()
    assert d["task"]["state"] == "in_escrow" and d["task"]["processing_allowed"] is True
    [adv] = d["invoices"]
    assert adv["status"] == "paid" and adv["paid_with"] == "Banking Channels"
    rate = (Decimal(1) / PKR_PER_USD).quantize(Decimal("1e-10"), rounding=ROUND_HALF_UP)
    assert Decimal(adv["payment"]["fx_rate_usd"]) == rate
    assert Decimal(adv["payment"]["amount_usd"]) == (Decimal("11530") * rate).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP
    )
    assert adv["payment"]["fx_source"] == "SANDBOX"
    assert "payment" not in w.owner.get(url).json()["invoices"][0]  # FX detail is staff-only
    assert paid["payment_id"]

    # Review and approval raise the balance invoice: quote total minus the advance paid.
    for to in ("in_review", "pending_balance_approval"):
        r = _post(w.rev, f"{url}/transitions", {"to_state": to})
        assert r.status_code == 200, r.text
    bal = next(i for i in r.json()["invoices"] if i["kind"] == "balance")
    assert (bal["amount"], bal["status"]) == ("11530.00", "issued")
    _pay(w, bal["id"])
    d = w.owner.get(url).json()
    assert d["task"]["state"] == "completed_settled"
    assert [h["to_state"] for h in d["history"]][-4:] == [
        "in_escrow",
        "in_review",
        "pending_balance_approval",
        "completed_settled",
    ]

    # Daily reconciliation against the provider's report (§5.2).
    run = _post(
        w.admin,
        "/api/v1/platform/payments/settlements",
        {"provider_code": "mock_banking", "settlement_date": today_pkt().isoformat()},
    )
    assert run.status_code == 201, run.text
    assert run.json()["report_source"] == "mock"
    assert run.json()["matched"] >= 2
    csv = "provider_ref,amount,currency\nunknown_ref,5.00,PKR\n"
    run = _post(
        w.admin,
        "/api/v1/platform/payments/settlements",
        {
            "provider_code": "mock_banking",
            "settlement_date": today_pkt().isoformat(),
            "report_csv": csv,
        },
    )
    kinds = {e["kind"] for e in run.json()["exceptions"]}
    assert run.json()["status"] == "exceptions"
    assert {"missing_in_platform", "missing_in_report"} <= kinds
    overview = w.admin.get("/api/v1/platform/payments").json()
    assert {p["code"] for p in overview["providers"]} == {"mock_banking", "stripe"}
    assert w.owner.get("/api/v1/platform/payments").status_code == 404


def test_webhooks_are_signed_idempotent_and_exact(world: Any) -> None:
    w: World = world()
    url, d = _task_with_accepted_quote(w)
    inv = d["invoices"][0]
    base = f"/api/v1/tenants/{w.tenant_id}"
    co = _post(w.owner, f"{base}/invoices/{inv['id']}/checkout", {"method": "banking_channels"})
    ref = asyncio.run(_checkout_ref(w.tenant_id, co.json()["checkout_id"]))
    c = w.owner

    def send(body: bytes, header: str | None = None) -> Any:
        h = header if header is not None else signature_header(MOCK_SECRET, body)
        return c.post(
            WEBHOOK,
            content=body,
            headers={"x-azinco-signature": h, "content-type": "application/json"},
        )

    good = _event(
        w.tenant_id, inv["id"], ref, inv["amount"], event_id=f"mockevt_once_{uuid.uuid4().hex}"
    )
    # Forged, stale and unsigned events are refused and change nothing.
    assert send(good, signature_header("wrong-secret", good)).status_code == 400
    assert (
        send(good, signature_header(MOCK_SECRET, good, int(time.time()) - 3600)).status_code == 400
    )
    assert send(good, "").status_code == 400
    assert w.owner.get(url).json()["task"]["state"] == "pending_advance"

    # Wrong amount: recorded as an exception for a person; the task does not move.
    wrong = _event(w.tenant_id, inv["id"], ref, "100.00")
    r = send(wrong)
    assert r.status_code == 200 and r.json()["status"] == "exception"
    assert "invoice is 11530.00" in r.json()["reason"]
    # No rate on or before the payment day: 503, so the provider retries after rates are loaded.
    old = _event(w.tenant_id, inv["id"], ref, inv["amount"], created=946_684_800)
    r = send(old)
    assert r.status_code == 503 and r.json()["status"] == "exception"

    r = send(good)
    assert r.status_code == 200 and r.json()["status"] == "processed", r.text
    again = send(good)
    assert again.status_code == 200 and again.json()["status"] == "duplicate"
    assert w.owner.get(url).json()["task"]["state"] == "in_escrow"
    # The same money announced under another event id cannot pay twice.
    r = send(_event(w.tenant_id, inv["id"], "other_ref", inv["amount"]))
    assert r.json()["status"] == "exception" and "already paid" in r.json()["reason"]


async def _checkout_ref(tenant_id: str, checkout_id: str) -> str:
    conn = await connect()
    try:
        async with conn.transaction():
            await set_context(conn, uuid.UUID(tenant_id), None)
            return str(
                await conn.fetchval(
                    "SELECT provider_ref FROM app.checkouts WHERE id = $1", uuid.UUID(checkout_id)
                )
            )
    finally:
        await conn.close()


def _refused(tenant_id: str, user_id: uuid.UUID, sql: str, *args: Any) -> str:
    async def go() -> None:
        conn = await connect()
        try:
            async with conn.transaction():
                await set_context(conn, uuid.UUID(tenant_id), user_id)
                await conn.fetchval(sql, *args)
        finally:
            await conn.close()

    with pytest.raises(asyncpg.PostgresError) as err:
        asyncio.run(go())
    return str(err.value)


def test_database_refuses_payments_and_invoices_by_hand(world: Any) -> None:
    w: World = world()
    _, d = _task_with_accepted_quote(w)
    inv = uuid.UUID(d["invoices"][0]["id"])
    owner_id = uuid.UUID(w.owner.get("/api/v1/me").json()["id"])
    tid = uuid.UUID(w.tenant_id)
    pay = (
        "INSERT INTO app.payments (tenant_id, invoice_id, provider_code, provider_ref, event_id, "
        "amount, currency, fx_rate_usd, fx_rate_pkr, fx_source, amount_base, amount_pkr, "
        "received_at) VALUES ($1, $2, 'mock_banking', $3, 'e', $4, 'PKR', 1, 1, 'SANDBOX', $4, $4, "
        "now()) RETURNING id"
    )
    assert "verified provider event" in _refused(
        w.tenant_id, owner_id, pay, tid, inv, "r1", Decimal("11530")
    )
    assert "does not match the invoice" in _refused(
        w.tenant_id, SYSTEM_USER_ID, pay, tid, inv, "r2", Decimal("100")
    )
    assert "permission denied" in _refused(
        w.tenant_id,
        owner_id,
        "UPDATE app.invoices SET status = 'paid' WHERE id = $1 RETURNING id",
        inv,
    )
    assert "permission denied" in _refused(
        w.tenant_id,
        owner_id,
        "INSERT INTO app.invoices (tenant_id, task_id, number, kind, currency, amount, due_at) "
        "SELECT tenant_id, task_id, 'X-1', 'balance', currency, 1, now() FROM app.invoices "
        "WHERE id = $1 RETURNING id",
        inv,
    )


@pytest.mark.skipif(not os.environ.get("POSTGRES_SUPERUSER"), reason="needs the superuser")
def test_a_late_payment_ends_pay_on_completion(world: Any) -> None:
    w: World = world(payment_model="pay_on_completion", credit_limit="100000")
    url, d = _task_with_accepted_quote(
        w,
        pricing_model="fixed_fee",
        lines=[{"description": "July package", "quantity": "1", "unit_price": "20000"}],
    )
    assert d["task"]["state"] == "engagement_confirmed" and d["invoices"] == []
    for to in ("in_escrow", "in_review", "pending_payment"):
        r = _post(w.rev, f"{url}/transitions", {"to_state": to})
        assert r.status_code == 200, r.text
    [full] = r.json()["invoices"]
    assert (full["kind"], full["amount"]) == ("full", "20000.00")

    async def backdate() -> None:
        conn = await connect(
            os.environ["POSTGRES_SUPERUSER"],
            os.environ.get("POSTGRES_SUPERUSER_PASSWORD", "unused"),
        )
        try:
            await conn.execute(
                "UPDATE app.invoices SET due_at = $2 WHERE id = $1",
                uuid.UUID(full["id"]),
                datetime.now(UTC) - timedelta(days=1),
            )
        finally:
            await conn.close()

    asyncio.run(backdate())
    t2 = _post(
        w.owner,
        f"/api/v1/tenants/{w.tenant_id}/tasks",
        {**TASK, "title": "August 2026", "period_start": "2026-08-01", "period_end": "2026-08-31"},
    ).json()["task"]
    admin_url = f"/api/v1/platform/clients/{w.tenant_id}/tasks/{t2['id']}"
    q = _post(
        w.admin,
        f"{admin_url}/quotes",
        _quote(
            pricing_model="fixed_fee",
            lines=[{"description": "August package", "quantity": "1", "unit_price": "1000"}],
        ),
    ).json()["quotes"][0]
    r = _post(
        w.owner,
        f"/api/v1/tenants/{w.tenant_id}/tasks/{t2['id']}/quotes/{q['id']}/accept",
        {"quote_sha256": q["quote_sha256"]},
    )
    assert r.status_code == 409 and "late payment" in r.json()["detail"]

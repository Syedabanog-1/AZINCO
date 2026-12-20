"""Tasks, checklist, quotes, change requests and the state machine against the real database
(Step 1.5, migration 0020).

Covers both payment paths of Base Standard §4.3, the credit limit of §9.3, change requests (§9.4),
the paused clock (§9.5), and every refusal the database makes on its own, including that no task
reaches In Escrow (Work Active) before the advance is recorded.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import asyncpg
import pytest
from fastapi.testclient import TestClient

from azinco_api.main import create_app
from azinco_api.tasks.states import STATES, find
from tests.db_helpers import DB_INTEGRATION, connect, set_context
from tests.engagement_support import accept_client, accept_letter, issue, staff
from tests.test_kyc_api import _clean_document, _client, _email_of
from tests.test_onboarding import _csrf
from tests.test_onboarding_entity import _settings

pytestmark = [pytest.mark.integration, DB_INTEGRATION]

POC = {
    "payment_model": "pay_on_completion",
    "credit_limit": "30000",
}


@dataclass
class World:
    owner: TestClient
    rev: TestClient
    admin: TestClient
    tenant_id: str


@pytest.fixture
def world_factory() -> Iterator[Any]:
    with TestClient(create_app(_settings(), readiness_checks=[])) as owner, staff() as (rev, adm):

        def make(**terms: Any) -> World:
            tenant_id = _client(owner)
            accept_client(owner, rev, adm, tenant_id)
            r = issue(adm, tenant_id, **terms)
            assert r.status_code == 201, r.text
            assert accept_letter(owner, tenant_id, r.json()).status_code == 200
            return World(owner, rev, adm, tenant_id)

        yield make


def _t(w: World) -> str:
    return f"/api/v1/tenants/{w.tenant_id}/tasks"


def _a(w: World) -> str:
    return f"/api/v1/platform/clients/{w.tenant_id}/tasks"


TASK = {
    "title": "July 2026 bookkeeping",
    "services": ["bank_reconciliation", "bookkeeping"],
    "period_start": "2026-07-01",
    "period_end": "2026-07-31",
}


def _quote(**extra: Any) -> dict[str, Any]:
    return {
        "pricing_model": "per_document",
        "lines": [
            {"description": "Documents processed", "quantity": "120", "unit_price": "150.50"},
            {
                "description": "Bank reconciliation, one account",
                "quantity": "1",
                "unit_price": "5000",
            },
        ],
        "factors": {"document_count": 120, "bank_accounts": 1},
        "includes": "Bookkeeping and one bank reconciliation for July 2026.",
        "requote_triggers": "More than 150 documents or a second bank account.",
        "valid_until": (datetime.now(UTC).date() + timedelta(days=30)).isoformat(),
        **extra,
    }


def _post(c: TestClient, url: str, body: dict[str, Any] | None = None) -> Any:
    return c.post(url, headers=_csrf(c), json=body or {})


def _move(c: TestClient, url: str, to: str, reason: str | None = None) -> Any:
    return _post(c, f"{url}/transitions", {"to_state": to, "reason": reason})


async def _sql(tenant_id: str, user_id: str | None, sql: str, *args: Any) -> Any:
    conn = await connect()
    try:
        async with conn.transaction():
            await set_context(conn, uuid.UUID(tenant_id), uuid.UUID(user_id) if user_id else None)
            return await conn.fetchval(sql, *args)
    finally:
        await conn.close()


def _refused(tenant_id: str, user_id: str | None, sql: str, *args: Any) -> str:
    with pytest.raises(asyncpg.PostgresError) as err:
        asyncio.run(_sql(tenant_id, user_id, sql, *args))
    return str(err.value)


def _me(c: TestClient) -> str:
    return str(c.get("/api/v1/me").json()["id"])


def test_advance_path_quote_and_no_work_before_the_advance(world_factory: Any) -> None:
    w: World = world_factory()
    o, adm = w.owner, w.admin

    r = _post(o, _t(w), {**TASK, "services": ["payroll_records"]})
    assert r.status_code == 422 and r.json()["code"] == "task_outside_engagement"
    r = _post(o, _t(w), {**TASK, "period_end": "2027-07-31"})
    assert r.status_code == 422

    r = _post(o, _t(w), TASK)
    assert r.status_code == 201, r.text
    d = r.json()
    task = d["task"]
    url = f"{_t(w)}/{task['id']}"
    assert (task["state"], task["state_label"], task["processing_allowed"]) == (
        "draft",
        "Draft",
        False,
    )
    codes = {i["code"]: i for i in d["checklist"]["items"]}
    assert codes["bank_statements"]["required"] and codes["sales_invoices"]["required"]
    assert d["checklist"]["complete"] is False and d["checklist"]["pack"]["status"] == "draft"
    assert [h["to_state"] for h in d["history"]] == ["draft"]
    assert {m["to_state"] for m in d["moves"]} == {"cancelled"}
    assert {m["to_state"] for m in d["waiting_for"]} == {"pending_advance"}

    # Only a platform administrator prices; the figures are computed by code.
    assert _post(o, f"{_a(w)}/{task['id']}/quotes", _quote()).status_code == 404
    p = _post(adm, f"{_a(w)}/{task['id']}/quotes/preview", _quote())
    assert p.status_code == 200, p.text
    assert (p.json()["subtotal"], p.json()["advance_amount"], p.json()["currency"]) == (
        "23060.00",
        "11530.00",
        "PKR",
    )
    r = _post(adm, f"{_a(w)}/{task['id']}/quotes", _quote())
    assert r.status_code == 201, r.text
    q = r.json()["quotes"][0]
    assert q["status"] == "issued" and q["advance_percent"] == "50.00"
    assert q["lines"][0]["amount"] == "18060.00"

    # A scope change supersedes the open quote; the client can accept only a current one.
    r = o.put(url, headers=_csrf(o), json={**TASK, "title": "July 2026 books and bank"})
    assert r.status_code == 200 and r.json()["task"]["scope_version"] == 2
    assert r.json()["quotes"] == []  # superseded quotes are not shown to the client
    r = _post(o, f"{url}/quotes/{q['id']}/accept", {"quote_sha256": q["quote_sha256"]})
    assert r.status_code == 409 and r.json()["code"] == "quote_not_open"
    q = _post(adm, f"{_a(w)}/{task['id']}/quotes", _quote()).json()["quotes"][0]
    assert q["version"] == 2

    r = _post(o, f"{url}/quotes/{q['id']}/accept", {"quote_sha256": "0" * 64})
    assert r.status_code == 409 and r.json()["code"] == "quote_changed"
    r = _post(w.rev, f"{url}/quotes/{q['id']}/accept", {"quote_sha256": q["quote_sha256"]})
    assert r.status_code == 404  # reviewers do not accept quotes for the client
    r = _post(o, f"{url}/quotes/{q['id']}/accept", {"quote_sha256": q["quote_sha256"]})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["task"]["state"] == "pending_advance"
    assert [h["to_state"] for h in d["history"]] == ["draft", "pending_advance"]
    assert d["escrow_disclosure"] and "not a segregated escrow account" in d["escrow_disclosure"]

    # No work before the advance: staff cannot start it, and neither can SQL.
    r = _move(w.rev, url, "in_escrow")
    assert r.status_code == 409 and r.json()["code"] == "transition_needs_payment"
    assert "payment is recorded" in _refused(
        w.tenant_id,
        _me(w.rev),
        "UPDATE app.tasks SET state = 'in_escrow' WHERE id = $1 RETURNING id",
        uuid.UUID(task["id"]),
    )
    r = o.put(url, headers=_csrf(o), json=TASK)
    assert r.status_code == 409 and r.json()["code"] == "task_not_draft"

    # Cancel needs a reason; then a platform administrator closes it.
    assert _move(o, url, "cancelled").status_code == 422
    r = _move(o, url, "cancelled", "Client postponed the work to next quarter.")
    assert r.status_code == 200 and r.json()["task"]["state"] == "cancelled"
    assert _move(o, url, "closed", "Closed after cancellation.").status_code == 403
    r = _move(adm, f"{_a(w)}/{task['id']}", "closed", "Closed after cancellation.")
    assert r.status_code == 200 and r.json()["task"]["state_label"] == "Closed"
    assert [h["to_state"] for h in r.json()["history"]] == [
        "draft",
        "pending_advance",
        "cancelled",
        "closed",
    ]


def test_pay_on_completion_path_clock_change_request_and_credit_limit(world_factory: Any) -> None:
    w: World = world_factory(**POC)
    o, rev, adm = w.owner, w.rev, w.admin

    t1 = _post(o, _t(w), TASK).json()["task"]
    url = f"{_t(w)}/{t1['id']}"
    big = _quote(
        lines=[{"description": "July package", "quantity": "1", "unit_price": "20000"}],
        pricing_model="fixed_fee",
    )
    q = _post(adm, f"{_a(w)}/{t1['id']}/quotes", big).json()["quotes"][0]
    assert q["advance_percent"] is None and q["advance_amount"] is None
    d = _post(o, f"{url}/quotes/{q['id']}/accept", {"quote_sha256": q["quote_sha256"]}).json()
    assert d["task"]["state"] == "engagement_confirmed"

    # Credit limit 30,000: a second task of 15,000 would exceed it (Base Standard 9.3).
    t2 = _post(
        o,
        _t(w),
        {
            **TASK,
            "title": "August 2026 bookkeeping",
            "period_start": "2026-08-01",
            "period_end": "2026-08-31",
        },
    ).json()["task"]
    over = _quote(
        lines=[{"description": "August package", "quantity": "1", "unit_price": "15000"}],
        pricing_model="fixed_fee",
    )
    q2 = _post(adm, f"{_a(w)}/{t2['id']}/quotes", over).json()["quotes"][0]
    r = _post(
        o, f"{_t(w)}/{t2['id']}/quotes/{q2['id']}/accept", {"quote_sha256": q2["quote_sha256"]}
    )
    assert r.status_code == 409 and "credit limit" in r.json()["detail"]

    # Under pay on completion staff start the work; the owner cannot.
    assert _move(o, url, "in_escrow").status_code == 403
    r = _move(rev, url, "in_escrow")
    assert r.status_code == 200, r.text
    assert r.json()["task"]["processing_allowed"] is True

    # Waiting for the client stops the clock and sets the response date (§9.5).
    assert _move(rev, url, "awaiting_client_info").status_code == 422
    r = _move(rev, url, "awaiting_client_info", "Bank statement for account 2 is missing.")
    clock = r.json()["task"]["clock"]
    assert clock["paused"] is True and clock["response_due_at"]
    due = datetime.fromisoformat(clock["response_due_at"]) - datetime.fromisoformat(
        clock["paused_at"]
    )
    assert due == timedelta(days=7)
    assert r.json()["task"]["processing_allowed"] is False
    r = _move(rev, url, "in_escrow")
    assert r.json()["task"]["clock"]["paused"] is False

    # Extra scope: a change request, priced and accepted before the extra work (§9.4).
    r = _post(
        o,
        f"{url}/change-requests",
        {"kind": "extra_scope", "description": "Add the petty cash account too."},
    )
    assert r.status_code == 201, r.text
    cr = r.json()["change_requests"][0]
    assert cr["status"] == "open"
    cq = _quote(
        lines=[{"description": "Petty cash account", "quantity": "1", "unit_price": "5000"}],
        pricing_model="fixed_fee",
        change_request_id=cr["id"],
    )
    r = _post(adm, f"{_a(w)}/{t1['id']}/quotes", cq)
    assert r.status_code == 201, r.text
    cqq = next(x for x in r.json()["quotes"] if x["change_request_id"] == cr["id"])
    r = _post(o, f"{url}/quotes/{cqq['id']}/accept", {"quote_sha256": cqq["quote_sha256"]})
    assert r.status_code == 200, r.text
    assert r.json()["change_requests"][0]["status"] == "accepted"
    assert r.json()["task"]["state"] == "in_escrow"  # a change quote does not move the task

    # Review, rework and approval by a licensed reviewer.
    assert _move(rev, url, "in_review").status_code == 200
    assert _move(rev, url, "in_escrow", "Bank charges were not categorised.").status_code == 200
    assert _move(rev, url, "in_review").status_code == 200
    r = _move(rev, url, "pending_payment")
    assert r.status_code == 200, r.text
    assert r.json()["task"]["state_label"] == "Pending Payment"
    assert r.json()["task"]["approved_by_name"]

    # Deliverables stay locked: settlement is made only by a payment (Step 1.6).
    r = _move(adm, f"{_a(w)}/{t1['id']}", "completed_settled")
    assert r.status_code == 409 and r.json()["code"] == "transition_needs_payment"

    # The client disputes; a platform administrator closes the dispute.
    r = _move(o, url, "disputed", "We disagree with the extra charge for petty cash.")
    assert r.status_code == 200
    r = _move(adm, f"{_a(w)}/{t1['id']}", "closed", "Dispute settled with the client.")
    assert r.json()["task"]["state"] == "closed"


def test_checklist_documents(world_factory: Any) -> None:
    w: World = world_factory()
    o = w.owner
    d = _post(o, _t(w), TASK).json()
    url = f"{_t(w)}/{d['task']['id']}"
    items = {i["code"]: i for i in d["checklist"]["items"]}
    doc = asyncio.run(_clean_document(w.tenant_id, _email_of(o), purpose="bookkeeping"))
    dirty = asyncio.run(
        _clean_document(w.tenant_id, _email_of(o), purpose="bookkeeping", status="quarantined")
    )

    bank = items["bank_statements"]
    r = _post(o, f"{url}/checklist/{bank['id']}/documents", {"document_id": str(dirty)})
    assert r.status_code == 409 and "clean" in r.json()["detail"]
    r = _post(o, f"{url}/checklist/{bank['id']}/documents", {"document_id": str(doc)})
    assert r.status_code == 201, r.text
    after = {i["code"]: i for i in r.json()["checklist"]["items"]}
    assert after["bank_statements"]["status"] == "provided"
    assert after["bank_statements"]["documents"][0]["file_name"] == "evidence.pdf"

    r = o.delete(f"{url}/checklist/{bank['id']}/documents/{doc}", headers=_csrf(o))
    assert r.status_code == 200
    assert {i["code"]: i for i in r.json()["checklist"]["items"]}["bank_statements"][
        "status"
    ] == "needed"

    cash = items["cash_records"]
    r = _post(o, f"{url}/checklist/{cash['id']}/status", {"status": "not_applicable"})
    assert r.status_code == 409 and "why" in r.json()["detail"]
    r = _post(
        o,
        f"{url}/checklist/{cash['id']}/status",
        {"status": "not_applicable", "note": "No cash takings."},
    )
    assert r.status_code == 200
    r = _post(
        o,
        f"{url}/checklist/{bank['id']}/status",
        {"status": "not_applicable", "note": "We have no bank."},
    )
    assert r.status_code == 409 and "required" in r.json()["detail"]


def test_database_refuses_what_the_api_would_never_send(world_factory: Any) -> None:
    w: World = world_factory()
    o, rev, adm = w.owner, w.rev, w.admin
    d = _post(o, _t(w), TASK).json()
    tid = uuid.UUID(d["task"]["id"])
    owner_id, rev_id, adm_id = _me(o), _me(rev), _me(adm)

    # A reviewer does not create tasks (client owner or support only).
    assert "client owner or support" in _refused(
        w.tenant_id,
        rev_id,
        "INSERT INTO app.tasks (tenant_id, engagement_id, title, services, period_start, "
        "period_end, checklist_pack_id, checklist_version, checklist_sha256) SELECT tenant_id, "
        "engagement_id, 'Another', services, period_start, period_end, checklist_pack_id, "
        "checklist_version, checklist_sha256 FROM app.tasks WHERE id = $1 RETURNING id",
        tid,
    )
    # From draft, every move but cancel (owner, with reason) is refused when made directly.
    for target in STATES:
        if target == "draft":
            continue
        msg = _refused(
            w.tenant_id,
            owner_id,
            "UPDATE app.tasks SET state = $2 WHERE id = $1 RETURNING id",
            tid,
            target,
        )
        allowed = find("draft", target, "advance_balance")
        if allowed is None:
            assert "cannot go from draft" in msg, target
        elif target == "cancelled":
            assert "reason" in msg
        else:
            assert "accepts the quote" in msg, target

    # Quotes: only a platform administrator, and only with figures that recompute.
    insert = (
        "INSERT INTO app.quotes (tenant_id, task_id, pricing_model, lines, includes, "
        "requote_triggers, currency, subtotal, advance_percent, advance_amount, valid_until, "
        "quote_sha256) VALUES ($1, $2, 'fixed_fee', $3::jsonb, 'Bookkeeping for July.', "
        "'More than 150 documents.', 'PKR', $4, 50, $5, current_date + 10, repeat('a', 64)) "
        "RETURNING id"
    )
    good = '[{"description":"July","quantity":"1","unit_price":"100","amount":"100.00"}]'
    bad = '[{"description":"July","quantity":"1","unit_price":"100","amount":"99.00"}]'
    tenant = uuid.UUID(w.tenant_id)

    assert "only a platform administrator" in _refused(
        w.tenant_id, owner_id, insert, tenant, tid, good, Decimal("100"), Decimal("50")
    )
    assert "does not recompute" in _refused(
        w.tenant_id, adm_id, insert, tenant, tid, bad, Decimal("99"), Decimal("49.50")
    )
    assert "advance does not recompute" in _refused(
        w.tenant_id, adm_id, insert, tenant, tid, good, Decimal("100"), Decimal("40")
    )
    # History is written by the database only.
    assert "permission denied" in _refused(
        w.tenant_id,
        owner_id,
        "INSERT INTO app.task_state_history (tenant_id, task_id, to_state) VALUES ($1, $2, "
        "'closed') RETURNING id",
        tenant,
        tid,
    )


def test_other_clients_cannot_see_tasks(world_factory: Any) -> None:
    w: World = world_factory()
    d = _post(w.owner, _t(w), TASK).json()
    with TestClient(create_app(_settings(), readiness_checks=[])) as other:
        _client(other)
        assert other.get(_t(w)).status_code == 404
        assert other.get(f"{_t(w)}/{d['task']['id']}").status_code == 404
    # Without an engagement in force a client cannot create tasks.
    with TestClient(create_app(_settings(), readiness_checks=[])) as fresh:
        tenant_id = _client(fresh)
        r = _post(fresh, f"/api/v1/tenants/{tenant_id}/tasks", TASK)
        assert r.status_code == 409 and r.json()["code"] == "engagement_required"

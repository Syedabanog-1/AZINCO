"""Engagements and the engagement letter against the real database (Step 1.4, migration 0019).

The full path (accepted client → letter issued by a platform administrator → accepted by the
owner), what may be offered for a jurisdiction, offers replaced, withdrawn and ended, and every
refusal the database makes on its own.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator
from typing import Any

import asyncpg
import pytest
from fastapi.testclient import TestClient

from azinco_api.main import create_app
from tests.db_helpers import DB_INTEGRATION, connect, set_context
from tests.engagement_support import (
    accept_client,
    accept_letter,
    admin_url,
    issue,
    staff,
    t,
)
from tests.test_kyc_api import _client
from tests.test_onboarding import _csrf
from tests.test_onboarding_entity import _settings

pytestmark = [pytest.mark.integration, DB_INTEGRATION]


@pytest.fixture
def three() -> Iterator[tuple[TestClient, TestClient, TestClient]]:
    with TestClient(create_app(_settings(), readiness_checks=[])) as owner, staff() as (rev, adm):
        yield owner, rev, adm


async def _db(tenant_id: str, user_id: str | None, sql: str, *args: Any) -> Any:
    conn = await connect()
    try:
        async with conn.transaction():
            await set_context(conn, uuid.UUID(tenant_id), uuid.UUID(user_id) if user_id else None)
            return await conn.fetchval(sql, *args)
    finally:
        await conn.close()


def _me(c: TestClient) -> str:
    return str(c.get("/api/v1/me").json()["id"])


def _refused(tenant_id: str, user_id: str | None, sql: str, *args: Any) -> str:
    with pytest.raises(asyncpg.PostgresError) as err:
        asyncio.run(_db(tenant_id, user_id, sql, *args))
    return str(err.value)


def test_letter_is_issued_after_acceptance_and_accepted_by_the_owner(
    three: tuple[TestClient, TestClient, TestClient],
) -> None:
    owner, rev, adm = three
    tenant_id = _client(owner)

    # Platform routes are not advertised to anyone else.
    assert owner.get("/api/v1/platform/clients").status_code == 404
    assert owner.get(admin_url(tenant_id)).status_code == 404

    # Before acceptance (Base Standard 9.6) nothing can be offered.
    ws = adm.get(admin_url(tenant_id)).json()
    assert ws["can_issue"] is False and ws["acceptance"] is None
    r = issue(adm, tenant_id)
    assert r.status_code == 409 and r.json()["code"] == "client_not_accepted"
    listed = adm.get("/api/v1/platform/clients").json()["clients"]
    mine = next(c for c in listed if c["tenant_id"] == tenant_id)
    assert (mine["acceptance"], mine["engagement"], mine["status"]) == (
        "pending",
        "none",
        "onboarding",
    )

    accept_client(owner, rev, adm, tenant_id)
    ws = adm.get(admin_url(tenant_id)).json()
    assert ws["can_issue"] is True and ws["acceptance"]["decision"] == "accepted"
    modes = {m["code"]: m for m in ws["availability"]["delivery_modes"]}
    # DEL-02 (draft) launches B and D in PK; A needs filing enabled; C is not in the launch plan.
    assert [c for c, m in modes.items() if m["available"]] == ["mode_b", "mode_d"]
    assert "Filing is disabled" in modes["mode_a"]["reason"]
    assert "DEL-02" in modes["mode_c"]["reason"]
    assert ws["availability"]["delivery_policy"]["status"] == "draft"
    assert ws["availability"]["production_ready"] is False
    funds = {f["code"]: f["available"] for f in ws["options"]["funds_handling"]}
    assert funds == {"ledger": True, "segregated": False}
    assert ws["options"]["defaults"]["fee_currency"] == "PKR"

    # Preview stores nothing; the letter is marked as a draft while ENG-01 is not active.
    p = adm.post(f"{admin_url(tenant_id)}/preview", headers=_csrf(adm), json=_terms())
    assert p.status_code == 200, p.text
    assert p.json()["draft"] is True and "> DRAFT" in p.json()["letter_text"]
    assert owner.get(f"{t(tenant_id)}/engagement").json()["offer"] is None

    r = issue(adm, tenant_id)
    assert r.status_code == 201, r.text
    offer = r.json()
    assert offer["status"] == "issued" and offer["production_ready"] is False
    assert offer["issued_by_name"] and len(offer["letter_sha256"]) == 64
    assert offer["terms"]["advance_percent"] == "50"

    # The client sees the offer and its letter, not the staff-only basis.
    seen = owner.get(f"{t(tenant_id)}/engagement").json()
    assert seen["acceptance"] == "accepted" and seen["in_force"] is None
    assert seen["offer"]["id"] == offer["id"] and seen["offer"]["expired"] is False
    assert "basis" not in seen["offer"] and "production_ready" not in seen["offer"]
    assert "Synthetic Looms (Pvt) Ltd" in seen["offer"]["letter_text"]

    # A reviewer reads it but cannot accept it for the client.
    assert rev.get(f"{t(tenant_id)}/engagement").status_code == 200
    assert accept_letter(rev, tenant_id, seen["offer"]).status_code == 404

    r = accept_letter(owner, tenant_id, seen["offer"], consent_ai=False)
    assert r.status_code == 400 and r.json()["code"] == "consent_required"
    r = accept_letter(owner, tenant_id, seen["offer"], letter_sha256="0" * 64)
    assert r.status_code == 409 and r.json()["code"] == "letter_changed"

    r = accept_letter(owner, tenant_id, seen["offer"])
    assert r.status_code == 200, r.text
    done = r.json()
    assert done["status"] == "accepted" and done["accepted_at"]
    sig = done["signature"]
    assert (sig["signer_name"], sig["signer_title"]) == ("Zarmeen Qoravani", "Director")
    assert len(sig["signature_sha256"]) == 64

    again = accept_letter(owner, tenant_id, seen["offer"])
    assert again.status_code == 409 and again.json()["code"] == "engagement_not_open"

    seen = owner.get(f"{t(tenant_id)}/engagement").json()
    assert seen["offer"] is None and seen["in_force"]["id"] == offer["id"]
    status = owner.get("/api/v1/onboarding/status").json()
    assert status["stage"] == "completed" and status["tenant"]["status"] == "active"
    assert asyncio.run(_db(tenant_id, None, "SELECT app.engagement_in_force($1)", _uuid(tenant_id)))

    actions = asyncio.run(
        _db(
            tenant_id,
            None,
            "SELECT array_agg(action ORDER BY occurred_at) FROM audit.audit_events "
            "WHERE tenant_id = $1 AND action IN ('engagement.issued', 'engagement.accepted', "
            "'tenant.activated')",
            _uuid(tenant_id),
        )
    )
    assert actions == ["engagement.issued", "engagement.accepted", "tenant.activated"]

    listed = adm.get("/api/v1/platform/clients").json()["clients"]
    mine = next(c for c in listed if c["tenant_id"] == tenant_id)
    assert (mine["acceptance"], mine["engagement"], mine["status"]) == (
        "accepted",
        "accepted",
        "active",
    )


def _terms(**extra: Any) -> dict[str, Any]:
    from tests.engagement_support import TERMS

    return {**TERMS, **extra}


def _uuid(value: str) -> uuid.UUID:
    return uuid.UUID(value)


def test_what_may_be_offered_and_offer_lifecycle(
    three: tuple[TestClient, TestClient, TestClient],
) -> None:
    owner, rev, adm = three
    tenant_id = _client(owner)
    accept_client(owner, rev, adm, tenant_id)

    for terms, field in (
        ({"delivery_mode": "mode_a"}, "delivery_mode"),
        ({"delivery_mode": "mode_c"}, "delivery_mode"),
        ({"funds_handling": "segregated"}, "funds_handling"),
    ):
        r = issue(adm, tenant_id, **terms)
        assert r.status_code == 422 and r.json()["code"] == "engagement_terms_refused", r.text
        assert [e["field"] for e in r.json()["errors"]] == [field]
    r = issue(adm, tenant_id, payment_model="retainer")
    assert r.status_code == 422  # retainer terms missing (schema)

    first = issue(adm, tenant_id).json()
    second = issue(
        adm,
        tenant_id,
        delivery_mode="mode_d",
        payment_model="retainer",
        advance_percent=None,
        monthly_fee="45000",
        included_documents=300,
        overage_rate="150",
        notice_days=30,
    )
    assert second.status_code == 201, second.text
    second_offer = second.json()
    ws = adm.get(admin_url(tenant_id)).json()
    assert ws["offer"]["id"] == second_offer["id"] and ws["in_force"] is None
    history = {h["id"]: h["status"] for h in ws["history"]}
    assert history[first["id"]] == "superseded" and history[second_offer["id"]] == "issued"
    assert "PKR 45,000.00 per month" in ws["offer"]["letter_text"]

    # The old letter cannot be accepted any more.
    r = accept_letter(owner, tenant_id, first)
    assert r.status_code == 409 and r.json()["code"] == "engagement_not_open"

    # Withdraw needs a reason; then nothing is open.
    url = f"{admin_url(tenant_id)}/{second_offer['id']}"
    assert adm.post(f"{url}/withdraw", headers=_csrf(adm), json={"reason": "x"}).status_code == 422
    r = adm.post(f"{url}/withdraw", headers=_csrf(adm), json={"reason": "Client asked for Mode B."})
    assert r.status_code == 200 and r.json()["status"] == "withdrawn"
    assert owner.get(f"{t(tenant_id)}/engagement").json()["offer"] is None
    r = adm.post(f"{url}/terminate", headers=_csrf(adm), json={"reason": "Not accepted yet."})
    assert r.status_code == 409

    # Accept one, then a renewal: the new acceptance supersedes the old engagement.
    one = issue(adm, tenant_id).json()
    assert accept_letter(owner, tenant_id, one).status_code == 200
    two = issue(adm, tenant_id, period_start="2027-07-01", period_end="2028-06-30").json()
    ws = adm.get(admin_url(tenant_id)).json()
    assert ws["in_force"]["id"] == one["id"] and ws["offer"]["id"] == two["id"]
    assert accept_letter(owner, tenant_id, two).status_code == 200
    ws = adm.get(admin_url(tenant_id)).json()
    assert ws["in_force"]["id"] == two["id"]
    assert {h["id"]: h["status"] for h in ws["history"]}[one["id"]] == "superseded"

    r = adm.post(
        f"{admin_url(tenant_id)}/{two['id']}/terminate",
        headers=_csrf(adm),
        json={"reason": "Client closed the business."},
    )
    assert r.status_code == 200 and r.json()["status"] == "terminated"
    assert not asyncio.run(
        _db(tenant_id, None, "SELECT app.engagement_in_force($1)", _uuid(tenant_id))
    )


def test_database_refuses_what_the_api_would_never_send(
    three: tuple[TestClient, TestClient, TestClient],
) -> None:
    owner, rev, adm = three
    tenant_id = _client(owner)
    accept_client(owner, rev, adm, tenant_id)
    offer = issue(adm, tenant_id).json()
    owner_id, rev_id, adm_id = _me(owner), _me(rev), _me(adm)
    tid = _uuid(tenant_id)

    insert = (
        "INSERT INTO app.engagements (tenant_id, jurisdiction, acceptance_decision_id, services, "
        "period_start, period_end, delivery_mode, payment_model, funds_handling, fee_currency, "
        "terms, template_id, template_version, template_sha256, letter_text, letter_sha256, "
        "production_ready) SELECT tenant_id, jurisdiction, acceptance_decision_id, services, "
        "period_start, period_end, $2, payment_model, $3, fee_currency, terms, template_id, "
        "template_version, template_sha256, letter_text || $4, letter_sha256, false "
        "FROM app.engagements WHERE id = $1 RETURNING id"
    )
    eid = _uuid(offer["id"])
    # Only a platform administrator issues.
    assert "only a platform administrator" in _refused(
        tenant_id, rev_id, insert, eid, "mode_b", "ledger", ""
    )
    # Mode A while filing is disabled; Option B while it is disabled; a tampered letter.
    assert "Mode A" in _refused(tenant_id, adm_id, insert, eid, "mode_a", "ledger", "")
    assert "Option B" in _refused(tenant_id, adm_id, insert, eid, "mode_b", "segregated", "")
    assert "hash does not match" in _refused(
        tenant_id, adm_id, insert, eid, "mode_b", "ledger", " (changed)"
    )

    # No status change except the allowed ones; never deleted.
    assert "only by the client" in _refused(
        tenant_id, adm_id, "UPDATE app.engagements SET status = 'accepted' WHERE id = $1", eid
    )
    assert "permission denied" in _refused(  # no DELETE grant; the guard refuses it too
        tenant_id, adm_id, "DELETE FROM app.engagements WHERE id = $1", eid
    )
    assert "permission denied" in _refused(
        tenant_id, adm_id, "UPDATE app.engagements SET letter_text = 'x' WHERE id = $1", eid
    )

    sign = (
        "INSERT INTO app.engagement_signatures (tenant_id, engagement_id, signer_name, "
        "signer_title, letter_sha256, consent_terms, consent_ai, ip_hash, user_agent_hash) "
        "VALUES ($1, $2, 'Someone', 'Director', $3, true, true, $4, $4) RETURNING id"
    )
    h = "sha256:" + "a" * 64
    assert "only an owner" in _refused(tenant_id, rev_id, sign, tid, eid, offer["letter_sha256"], h)
    assert "not the one issued" in _refused(tenant_id, owner_id, sign, tid, eid, "b" * 64, h)

    # The client's acceptance changes after the letter was issued: it can no longer be signed.
    r = rev.post(
        f"{t(tenant_id)}/acceptance/decisions",
        headers=_csrf(rev),
        json={
            "decision": "rejected",
            "conflict_check": "no_conflict",
            "reason": "New information about the business received.",
        },
    )
    assert r.status_code == 201, r.text
    assert "acceptance changed" in _refused(
        tenant_id, owner_id, sign, tid, eid, offer["letter_sha256"], h
    )
    assert issue(adm, tenant_id).json()["code"] == "client_not_accepted"


def test_other_clients_cannot_see_or_accept(
    three: tuple[TestClient, TestClient, TestClient],
) -> None:
    owner, rev, adm = three
    tenant_id = _client(owner)
    accept_client(owner, rev, adm, tenant_id)
    offer = issue(adm, tenant_id).json()
    with TestClient(create_app(_settings(), readiness_checks=[])) as other:
        _client(other)
        assert other.get(f"{t(tenant_id)}/engagement").status_code == 404
        assert accept_letter(other, tenant_id, offer).status_code == 404

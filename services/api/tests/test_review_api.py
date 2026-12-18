"""Reviewer of Record: review queue, approve-and-post, reject, periods (BS §7, §8.7, §8.8).

These run the real Ledger Service in-process against the same PostgreSQL, so the approval
trigger (signed-in human, active, MFA enabled, reviewer role), single-use approvals, open
periods and posting are the real ones. Skipped where `azinco_ledger` is not installed.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pyotp
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from azinco_api.ledger.client import HttpLedgerClient
from azinco_api.main import create_app
from tests.db_helpers import DB_INTEGRATION, connect, set_context
from tests.test_auth_flow import PASSWORD, _register_and_verify
from tests.test_onboarding import _csrf
from tests.test_onboarding_entity import LEDGER_TOKEN, _BridgeToTestClient, _settings
from tests.test_opening_balances_api import OPENING, TB, _ready, _upload

pytestmark = [
    pytest.mark.integration,
    DB_INTEGRATION,
    pytest.mark.skipif(
        not os.environ.get("AZINCO_DB_LEDGER_PASSWORD"), reason="needs AZINCO_DB_LEDGER_PASSWORD"
    ),
]


@dataclass
class World:
    owner: TestClient
    reviewer: TestClient
    officer: TestClient
    led: TestClient


@pytest.fixture
def world() -> Iterator[World]:
    ledger_api = pytest.importorskip("azinco_ledger.api")
    ledger_config = pytest.importorskip("azinco_ledger.config")
    led_settings = ledger_config.LedgerSettings.model_validate(
        {
            "AZINCO_ENV": "ci",
            "POSTGRES_HOST": os.environ.get("POSTGRES_HOST", "postgres"),
            "POSTGRES_PORT": os.environ.get("POSTGRES_PORT", "5432"),
            "POSTGRES_DB": os.environ.get("POSTGRES_DB", "azinco"),
            "AZINCO_DB_LEDGER_PASSWORD": os.environ["AZINCO_DB_LEDGER_PASSWORD"],
            "AZINCO_LEDGER_API_TOKEN": LEDGER_TOKEN,
        }
    )
    api_settings = _settings().model_copy(
        update={"ledger_api_token": SecretStr(LEDGER_TOKEN), "ledger_url": "http://ledger"}
    )
    with TestClient(ledger_api.create_app(led_settings)) as led:
        real = HttpLedgerClient(api_settings, transport=_BridgeToTestClient(led))
        # Two apps on the same database: one browser for the client, one for the reviewer.
        # Three browsers on the same database: the client, the reviewer, the licence officer.
        with (
            TestClient(create_app(api_settings, readiness_checks=[], ledger_client=real)) as owner,
            TestClient(create_app(api_settings, readiness_checks=[], ledger_client=real)) as rev,
            TestClient(create_app(api_settings, readiness_checks=[], ledger_client=real)) as off,
        ):
            yield World(owner=owner, reviewer=rev, officer=off, led=led)


async def _add_member(tenant_id: str, email: str, role: str) -> None:
    conn = await connect()
    try:
        async with conn.transaction():
            await set_context(conn, None)
            user_id = await conn.fetchval("SELECT id FROM app.auth_find_user($1)", email)
            await set_context(conn, uuid.UUID(tenant_id), user_id)
            await conn.execute(
                "INSERT INTO app.tenant_memberships (tenant_id, user_id, role) VALUES ($1, $2, $3)",
                uuid.UUID(tenant_id),
                user_id,
                role,
            )
    finally:
        await conn.close()


def _mfa(c: TestClient) -> None:
    secret = c.post("/api/v1/auth/mfa/setup", headers=_csrf(c)).json()["secret"]
    r = c.post(
        "/api/v1/auth/mfa/confirm", headers=_csrf(c), json={"code": pyotp.TOTP(secret).now()}
    )
    assert r.status_code == 204, r.text


async def _grant_platform_role(email: str, role: str) -> None:
    # Granting platform roles has no runtime path yet (Admin console); tests use the superuser.
    conn = await connect(
        os.environ["POSTGRES_SUPERUSER"], os.environ.get("POSTGRES_SUPERUSER_PASSWORD", "unused")
    )
    try:
        user_id = await conn.fetchval("SELECT id FROM app.users WHERE email = $1", email)
        await conn.execute(
            "INSERT INTO app.platform_roles (user_id, role) VALUES ($1, $2)", user_id, role
        )
    finally:
        await conn.close()


def _officer(c: TestClient, role: str = "compliance_officer") -> None:
    """A signed-in platform officer with MFA, who verifies reviewer licences."""
    if not os.environ.get("POSTGRES_SUPERUSER"):
        pytest.skip("needs POSTGRES_SUPERUSER to grant a platform role")
    email = f"officer-{uuid.uuid4().hex[:10]}@example.com"
    _register_and_verify(c, email)
    asyncio.run(_grant_platform_role(email, role))
    r = c.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD, "code": None})
    assert r.status_code == 200, r.text
    _mfa(c)


def _licence(rev: TestClient, officer: TestClient | None, jurisdiction: str = "PK") -> str:
    """The reviewer records a licence; the officer (if given) verifies it."""
    r = rev.post(
        "/api/v1/me/reviewer-licences",
        headers=_csrf(rev),
        json={
            "professional_body": "Synthetic Institute of Accountants",
            "licence_number": f"SYN-{uuid.uuid4().hex[:6]}",
            "jurisdiction": jurisdiction,
            "valid_from": "2020-01-01",
            "valid_until": "2099-12-31",
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "pending" and r.json()["usable_for_approval"] is False
    licence_id: str = r.json()["id"]
    if officer is not None:
        v = officer.post(
            f"/api/v1/platform/reviewer-licences/{licence_id}/verify",
            headers=_csrf(officer),
            json={"note": "Checked on the institute's public register."},
        )
        assert v.status_code == 200, v.text
        assert v.json()["status"] == "verified" and v.json()["usable_for_approval"] is True
    return licence_id


def _reviewer(c: TestClient, tenant_id: str, *, mfa: bool = True) -> str:
    """A reviewer of `tenant_id`, signed in; with `mfa`, TOTP is set up (verified session)."""
    email = f"reviewer-{uuid.uuid4().hex[:10]}@example.com"
    _register_and_verify(c, email)
    asyncio.run(_add_member(tenant_id, email, "reviewer"))
    r = c.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD, "code": None})
    assert r.status_code == 200, r.text
    if mfa:
        _mfa(c)
    return email


def _base(tenant_id: str) -> str:
    return f"/api/v1/tenants/{tenant_id}/review"


def _post(c: TestClient, url: str, body: dict[str, Any] | None = None) -> Any:
    return c.post(url, headers=_csrf(c), json=body or {})


def test_reviewer_approves_and_posts_the_opening_journal(world: World) -> None:
    owner, rev = world.owner, world.reviewer
    tenant_id = _ready(owner)
    draft = _upload(owner, tenant_id).json()
    jid = draft["journal_id"]
    _reviewer(rev, tenant_id)
    base = _base(tenant_id)

    queue = rev.get(f"{base}/journals").json()
    assert queue["count"] == 1 and queue["journals"][0]["id"] == jid
    assert queue["journals"][0]["total"] == "525000.0000"

    detail = rev.get(f"{base}/journals/{jid}").json()
    assert detail["totals"] == {"debit": "525000.0000", "credit": "525000.0000", "balanced": True}
    assert [line["account_code"] for line in detail["lines"]] == [
        "11003",
        "11001",
        "21001",
        "31001",
    ]
    evidence = detail["evidence"][0]
    assert evidence["document_id"] == draft["upload_id"] and evidence["content"] == TB
    assert detail["approvals"] == []

    # No open period covers the opening date yet: nothing is approved.
    r = _post(rev, f"{base}/journals/{jid}/approve")
    assert r.status_code == 409 and r.json()["code"] == "period_required"
    assert rev.get(f"{base}/journals/{jid}").json()["approvals"] == []

    r = _post(rev, f"{base}/periods", {"start_date": OPENING, "end_date": "2027-06-30"})
    assert r.status_code == 201, r.text
    assert rev.get(f"{base}/periods").json()["periods"][0]["status"] == "open"

    # BS §8.7: no verified licence for the entity's jurisdiction (PK) -> nothing is recorded.
    r = _post(rev, f"{base}/journals/{jid}/approve")
    assert r.status_code == 403 and r.json()["code"] == "licence_not_verified"
    assert "PK" in r.json()["detail"] and "not_recorded" in r.json()["detail"]
    _licence(rev, None, "GB")  # a licence elsewhere does not count
    licence_id = _licence(rev, None, "PK")  # pending until an officer checks it
    r = _post(rev, f"{base}/journals/{jid}/approve")
    assert r.status_code == 403 and "pending" in r.json()["detail"]
    assert rev.get(f"{base}/journals/{jid}").json()["approvals"] == []

    _officer(world.officer)
    pending = world.officer.get("/api/v1/platform/reviewer-licences").json()["licences"]
    assert licence_id in {x["id"] for x in pending}
    v = world.officer.post(
        f"/api/v1/platform/reviewer-licences/{licence_id}/verify",
        headers=_csrf(world.officer),
        json={"note": "Checked on the institute's public register."},
    )
    assert v.status_code == 200, v.text
    again_v = world.officer.post(
        f"/api/v1/platform/reviewer-licences/{licence_id}/verify",
        headers=_csrf(world.officer),
        json={"note": "twice"},
    )
    assert again_v.status_code == 409 and again_v.json()["code"] == "invalid_licence_transition"

    r = _post(rev, f"{base}/journals/{jid}/approve", {"comment": "Agrees to the signed TB."})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "posted" and r.json()["journal_no"] == 1
    assert r.json()["licence_status"] == "verified" and r.json()["jurisdiction"] == "PK"

    after = rev.get(f"{base}/journals/{jid}").json()
    assert after["journal"]["status"] == "posted" and after["journal"]["posted_at"]
    (approval,) = after["approvals"]
    assert approval["approver_role"] == "reviewer" and approval["approver_name"] == "Synthetic"
    assert approval["comment"] == "Agrees to the signed TB."
    assert approval["licence_status"] == "verified" and approval["licence_id"] == licence_id
    assert approval["jurisdiction"] == "PK" and len(approval["subject_hash"]) == 64

    again = _post(rev, f"{base}/journals/{jid}/approve")
    assert again.status_code == 409 and again.json()["code"] == "not_a_draft"
    assert rev.get(f"{base}/journals").json()["count"] == 0
    assert rev.get(f"{base}/journals?status=posted").json()["count"] == 1

    # Once posted, the client cannot replace the opening balances by uploading again.
    r = _upload(owner, tenant_id)
    assert r.status_code == 409 and r.json()["code"] == "opening_already_posted"
    status = owner.get(f"/api/v1/onboarding/opening-balances?tenant_id={tenant_id}").json()
    assert status["journal"]["status"] == "posted"


def test_reviewer_rejects_a_draft(world: World) -> None:
    owner, rev = world.owner, world.reviewer
    tenant_id = _ready(owner)
    jid = _upload(owner, tenant_id).json()["journal_id"]
    _reviewer(rev, tenant_id)
    base = _base(tenant_id)

    short = _post(rev, f"{base}/journals/{jid}/reject", {"reason": "no"})
    assert short.status_code == 422
    r = _post(
        rev, f"{base}/journals/{jid}/reject", {"reason": "Bank balance differs from statement"}
    )
    assert r.status_code == 200 and r.json()["status"] == "discarded"
    assert rev.get(f"{base}/journals?status=discarded").json()["count"] == 1
    status = owner.get(f"/api/v1/onboarding/opening-balances?tenant_id={tenant_id}").json()
    assert status["journal"]["status"] == "discarded"
    # The client can now upload a corrected trial balance.
    assert _upload(owner, tenant_id).status_code == 201


def test_only_an_mfa_verified_reviewer_of_this_organisation_decides(world: World) -> None:
    owner, rev = world.owner, world.reviewer
    tenant_id = _ready(owner)
    jid = _upload(owner, tenant_id).json()["journal_id"]
    base = _base(tenant_id)

    # The client may read its journals but never approve or open periods.
    assert owner.get(f"{base}/journals").json()["count"] == 1
    r = _post(owner, f"{base}/journals/{jid}/approve")
    assert r.status_code == 404
    r = _post(owner, f"{base}/periods", {"start_date": OPENING, "end_date": "2027-06-30"})
    assert r.status_code == 404

    # A reviewer without MFA is stopped before anything else.
    _reviewer(rev, tenant_id, mfa=False)
    r = _post(rev, f"{base}/journals/{jid}/approve")
    assert r.status_code == 403 and r.json()["code"] == "mfa_setup_required"

    # A reviewer of another organisation sees nothing.
    rev.cookies.clear()
    other = _ready(owner)
    _reviewer(rev, other)
    assert rev.get(f"{base}/journals").status_code == 404
    assert _post(rev, f"{base}/journals/{jid}/approve").status_code == 404
    assert rev.get(f"{_base(other)}/journals/{jid}").status_code == 404  # RLS hides it


def test_licence_register_rules(world: World) -> None:
    owner, rev, off = world.owner, world.reviewer, world.officer
    tenant_id = _ready(owner)
    jid = _upload(owner, tenant_id).json()["journal_id"]
    base = _base(tenant_id)

    # Only reviewers record licences; only officers see the register.
    r = owner.post(
        "/api/v1/me/reviewer-licences",
        headers=_csrf(owner),
        json={
            "professional_body": "Synthetic Institute",
            "licence_number": "X-1",
            "jurisdiction": "PK",
            "valid_from": "2020-01-01",
        },
    )
    assert r.status_code == 403 and r.json()["code"] == "reviewer_role_required"
    _reviewer(rev, tenant_id)
    assert rev.get("/api/v1/platform/reviewer-licences").status_code == 404

    # Every state change needs the CSRF header that goes with the session cookie.
    r = rev.post(f"{base}/journals/{jid}/approve", json={})
    assert r.status_code == 403 and r.json()["code"] == "csrf_failed"

    _officer(off)
    licence_id = _licence(rev, off, "PK")
    mine = rev.get("/api/v1/me/reviewer-licences").json()["licences"]
    assert [x["id"] for x in mine] == [licence_id] and mine[0]["verified_by"]

    # A revoked licence no longer approves; the officer's note is kept.
    r = off.post(
        f"/api/v1/platform/reviewer-licences/{licence_id}/revoke",
        headers=_csrf(off),
        json={"note": "Suspended by the institute."},
    )
    assert r.status_code == 200 and r.json()["status"] == "revoked"
    assert (
        _post(rev, f"{base}/periods", {"start_date": OPENING, "end_date": "2027-06-30"}).status_code
        == 201
    )
    r = _post(rev, f"{base}/journals/{jid}/approve")
    assert r.status_code == 403 and r.json()["code"] == "licence_not_verified"

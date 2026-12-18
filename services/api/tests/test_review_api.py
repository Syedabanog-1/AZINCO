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
        with (
            TestClient(create_app(api_settings, readiness_checks=[], ledger_client=real)) as owner,
            TestClient(create_app(api_settings, readiness_checks=[], ledger_client=real)) as rev,
        ):
            yield World(owner=owner, reviewer=rev, led=led)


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


def _reviewer(c: TestClient, tenant_id: str, *, mfa: bool = True) -> str:
    """A reviewer of `tenant_id`, signed in; with `mfa`, TOTP is set up (verified session)."""
    email = f"reviewer-{uuid.uuid4().hex[:10]}@example.com"
    _register_and_verify(c, email)
    asyncio.run(_add_member(tenant_id, email, "reviewer"))
    r = c.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD, "code": None})
    assert r.status_code == 200, r.text
    if mfa:
        secret = c.post("/api/v1/auth/mfa/setup", headers=_csrf(c)).json()["secret"]
        r = c.post(
            "/api/v1/auth/mfa/confirm", headers=_csrf(c), json={"code": pyotp.TOTP(secret).now()}
        )
        assert r.status_code == 204, r.text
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

    r = _post(rev, f"{base}/journals/{jid}/approve", {"comment": "Agrees to the signed TB."})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "posted" and r.json()["journal_no"] == 1

    after = rev.get(f"{base}/journals/{jid}").json()
    assert after["journal"]["status"] == "posted" and after["journal"]["posted_at"]
    (approval,) = after["approvals"]
    assert approval["approver_role"] == "reviewer" and approval["approver_name"] == "Synthetic"
    assert approval["comment"] == "Agrees to the signed TB."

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

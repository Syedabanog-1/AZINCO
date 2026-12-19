"""Client risk assessment API against the real database (Step 1.3c, migration 0016).

Covers: values derived from the KYC checklist, scoring, mandatory escalations, the second
reviewer for a high band, incomplete and stale assessments, and who may prepare or confirm.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from azinco_api.main import create_app
from tests.db_helpers import DB_INTEGRATION
from tests.review_support import _add_member, _mfa, _reviewer
from tests.test_auth_flow import PASSWORD, _register_and_verify
from tests.test_kyc_api import _company, _generate, _kyc, _party
from tests.test_onboarding import _csrf
from tests.test_onboarding_entity import _settings

pytestmark = [pytest.mark.integration, DB_INTEGRATION]

LOW = {
    "jurisdiction": "standard",
    "business_nature": "standard",
    "transactions_source_of_funds": "explained",
    "pep_adverse_media": "none",
    "delivery_channel": "direct",
}
WHY = "Synthetic client; answers taken from the onboarding interview notes."


@pytest.fixture
def trio() -> Iterator[tuple[TestClient, TestClient, TestClient]]:
    settings = _settings()
    with (
        TestClient(create_app(settings, readiness_checks=[])) as owner,
        TestClient(create_app(settings, readiness_checks=[])) as rev,
        TestClient(create_app(settings, readiness_checks=[])) as second,
    ):
        yield owner, rev, second


def _second_reviewer(c: TestClient, tenant_id: str) -> None:
    email = f"second-{uuid.uuid4().hex[:10]}@example.com"
    _register_and_verify(c, email)
    asyncio.run(_add_member(tenant_id, email, "second_reviewer"))
    r = c.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD, "code": None})
    assert r.status_code == 200, r.text
    _mfa(c)


def _risk(tenant_id: str) -> str:
    return f"/api/v1/tenants/{tenant_id}/risk"


def _prepare(c: TestClient, tenant_id: str, **body: Any) -> Any:
    payload = {"answers": LOW, "flags": [], "rationale": WHY, **body}
    return c.post(f"{_risk(tenant_id)}/assessments", headers=_csrf(c), json=payload)


def _confirm(c: TestClient, tenant_id: str, assessment_id: str) -> Any:
    return c.post(f"{_risk(tenant_id)}/assessments/{assessment_id}/confirm", headers=_csrf(c))


def _close_all_required(rev: TestClient, tenant_id: str) -> None:
    """The reviewer accepts an alternative for every required item (synthetic shortcut)."""
    data = rev.get(f"{_kyc(tenant_id)}/checklist").json()
    for it in data["checklist"]["items"]:
        if it["requirement_state"] == "required" and it["status"] == "missing":
            r = rev.post(
                f"{_kyc(tenant_id)}/checklist/items/{it['id']}/decision",
                headers=_csrf(rev),
                json={"decision": "accept_alternative", "note": "Seen in original (synthetic)."},
            )
            assert r.status_code == 200, r.text


def test_missing_kyc_escalates_and_needs_a_second_reviewer(
    trio: tuple[TestClient, TestClient, TestClient],
) -> None:
    owner, rev, second = trio
    tenant_id, _ = _company(owner)
    _reviewer(rev, tenant_id)

    # The client never sees a risk rating (it can reveal a sanctions or PEP concern).
    assert owner.get(_risk(tenant_id)).status_code == 404
    state = rev.get(_risk(tenant_id)).json()
    assert state["confirmed"] is None and state["prepared"] is None
    assert state["from_screening"] == {"escalations": []}
    assert state["from_checklist"]["values"] == {
        "ownership_complexity": "simple",
        "identity_verification": "incomplete",
    }
    assert state["from_checklist"]["escalations"] == ["missing_mandatory_kyc"]
    assert state["policy_basis"]["production_ready"] is False
    assert [f["weight"] for f in state["pack"]["factors"]] == [20, 20, 15, 15, 15, 10, 5]

    # The client cannot assess their own risk.
    assert _prepare(owner, tenant_id).status_code == 404
    # The checklist value cannot be lowered.
    r = _prepare(rev, tenant_id, answers={**LOW, "identity_verification": "verified"})
    assert r.status_code == 422 and r.json()["code"] == "risk_input_invalid"

    r = _prepare(rev, tenant_id)
    assert r.status_code == 201, r.text
    a = r.json()
    assert a["total"] == 15  # identity incomplete, derived
    assert a["score_band"] == "low" and a["final_band"] == "high"
    assert a["escalations"] == ["missing_mandatory_kyc"]
    assert a["needs_second_reviewer"] is True and a["stale"] is False

    # The reviewer who prepared it cannot confirm a high band.
    r = _confirm(rev, tenant_id, a["id"])
    assert r.status_code == 403 and "second reviewer" in r.json()["detail"]

    _second_reviewer(second, tenant_id)
    r = _confirm(second, tenant_id, a["id"])
    assert r.status_code == 200, r.text
    done = r.json()
    assert done["status"] == "confirmed"
    today = datetime.now(UTC).date()
    due = date.fromisoformat(done["next_review_due"])
    assert (due.year * 12 + due.month) - (today.year * 12 + today.month) == 6
    assert second.get(_risk(tenant_id)).json()["confirmed"]["id"] == a["id"]


def test_complete_low_risk_is_confirmed_by_the_reviewer_and_goes_stale(
    trio: tuple[TestClient, TestClient, TestClient],
) -> None:
    owner, rev, _ = trio
    tenant_id, _ = _company(owner)
    _reviewer(rev, tenant_id)
    _close_all_required(rev, tenant_id)

    state = rev.get(_risk(tenant_id)).json()
    assert state["from_checklist"]["escalations"] == []
    assert state["from_checklist"]["values"]["identity_verification"] == "verified"

    # Incomplete: one factor not answered -> full weight, cannot be confirmed.
    partial = {k: v for k, v in LOW.items() if k != "delivery_channel"}
    r = _prepare(rev, tenant_id, answers=partial)
    assert r.status_code == 201 and r.json()["incomplete"] is True and r.json()["total"] == 5
    r = _confirm(rev, tenant_id, r.json()["id"])
    assert r.status_code == 409 and "every factor" in r.json()["detail"]

    # A complete, low assessment replaces the prepared one; the reviewer may confirm it.
    r = _prepare(rev, tenant_id)
    a = r.json()
    assert (a["total"], a["final_band"], a["review_months"]) == (0, "low", 24)
    assert a["needs_second_reviewer"] is False
    r = _confirm(rev, tenant_id, a["id"])
    assert r.status_code == 200 and r.json()["status"] == "confirmed"

    # A new prepared assessment, then the checklist changes: it is stale and cannot be confirmed.
    b = _prepare(rev, tenant_id, answers={**LOW, "delivery_channel": "intermediary"}).json()
    _party(owner, tenant_id, full_name="New Director", roles=["director"])
    assert _generate(owner, tenant_id).status_code == 201
    state = rev.get(_risk(tenant_id)).json()
    assert state["prepared"]["stale"] is True and state["confirmed"]["stale"] is True
    r = _confirm(rev, tenant_id, b["id"])
    assert r.status_code == 409 and "replaced" in r.json()["detail"]


def test_prohibited_activity_and_manual_flags(
    trio: tuple[TestClient, TestClient, TestClient],
) -> None:
    owner, rev, _ = trio
    tenant_id, _ = _company(owner)
    _reviewer(rev, tenant_id)
    r = _prepare(rev, tenant_id, flags=["prohibited_activity", "foreign_pep"])
    assert r.status_code == 201, r.text
    a = r.json()
    assert a["prohibited"] is True and a["final_band"] == "high"
    assert a["escalations"] == ["foreign_pep", "prohibited_activity", "missing_mandatory_kyc"]
    r = _prepare(rev, tenant_id, flags=["missing_mandatory_kyc"])
    assert r.status_code == 422  # checklist escalations are never raised by hand


def test_other_tenants_cannot_see_risk(trio: tuple[TestClient, TestClient, TestClient]) -> None:
    owner, other, _ = trio
    tenant_id, _ = _company(owner)
    other_tenant, _ = _company(other)
    assert other.get(_risk(tenant_id)).status_code == 404
    assert owner.get(_risk(other_tenant)).status_code == 404

"""Take a synthetic client through acceptance and the engagement letter (Step 1.4 tests).

The real path, through the API: one director who owns the company → KYC checklist closed by a
reviewer → PEP declaration and determination (none) → sanctions screening → low risk confirmed
→ acceptance by a reviewer whose licence a platform administrator verified → the administrator
issues the engagement letter → the owner accepts it.

Needs POSTGRES_SUPERUSER (a platform role is granted the way the other tests grant one).
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from fastapi.testclient import TestClient

from azinco_api.main import create_app
from tests.review_support import _licence, _officer, _reviewer
from tests.test_kyc_api import _generate, _party
from tests.test_onboarding import _csrf
from tests.test_onboarding_entity import _settings
from tests.test_risk_api import _close_all_required, _confirm, _prepare
from tests.test_sanctions_api import _ensure_lists

DIRECTOR = "Zarmeen Qoravani"  # invented; on no sanctions list
WHY = "All prerequisites reviewed; synthetic client for tests."
TERMS: dict[str, Any] = {
    "services": ["bookkeeping", "bank_reconciliation"],
    "period_start": "2026-07-01",
    "period_end": "2027-06-30",
    "delivery_mode": "mode_b",
    "payment_model": "advance_balance",
    "fee_currency": "PKR",
    "advance_percent": "50",
}


def t(tenant_id: str) -> str:
    return f"/api/v1/tenants/{tenant_id}"


def admin_url(tenant_id: str) -> str:
    return f"/api/v1/platform/clients/{tenant_id}/engagements"


@contextmanager
def staff() -> Iterator[tuple[TestClient, TestClient]]:
    """A reviewer client and a platform-administrator client (signed in, with MFA)."""
    asyncio.run(_ensure_lists())
    settings = _settings()
    with (
        TestClient(create_app(settings, readiness_checks=[])) as rev,
        TestClient(create_app(settings, readiness_checks=[])) as admin,
    ):
        _officer(admin, role="platform_admin")
        yield rev, admin


def accept_client(owner: TestClient, rev: TestClient, admin: TestClient, tenant_id: str) -> None:
    """From a profiled client to an accepted one (rev becomes its licensed reviewer)."""
    party = _party(
        owner,
        tenant_id,
        full_name=DIRECTOR,
        roles=["director", "shareholder", "authorised_signatory"],
        ownership_percent="100",
        nationality="PK",
    )
    assert _generate(owner, tenant_id).status_code == 201
    _reviewer(rev, tenant_id)
    _licence(rev, admin, "PK")
    _close_all_required(rev, tenant_id)
    none = {"category": "none"}
    r = owner.put(
        f"{t(tenant_id)}/kyc/pep/{party['id']}/declaration", headers=_csrf(owner), json=none
    )
    assert r.status_code == 200, r.text
    r = rev.put(
        f"{t(tenant_id)}/kyc/pep/{party['id']}/determination",
        headers=_csrf(rev),
        json={**none, "note": "Checked public registers and news archives."},
    )
    assert r.status_code == 200, r.text
    r = rev.post(f"{t(tenant_id)}/sanctions/screenings", headers=_csrf(rev))
    assert r.status_code == 201 and r.json()["run"]["open_matches"] == 0, r.text
    a = _prepare(rev, tenant_id)
    assert a.status_code == 201 and a.json()["final_band"] == "low", a.text
    assert _confirm(rev, tenant_id, a.json()["id"]).status_code == 200
    r = rev.post(
        f"{t(tenant_id)}/acceptance/decisions",
        headers=_csrf(rev),
        json={"decision": "accepted", "conflict_check": "no_conflict", "reason": WHY},
    )
    assert r.status_code == 201, r.text


def issue(admin: TestClient, tenant_id: str, **terms: Any) -> Any:
    return admin.post(admin_url(tenant_id), headers=_csrf(admin), json={**TERMS, **terms})


def accept_letter(owner: TestClient, tenant_id: str, offer: dict[str, Any], **body: Any) -> Any:
    payload = {
        "signer_name": "Zarmeen Qoravani",
        "signer_title": "Director",
        "letter_sha256": offer["letter_sha256"],
        "agree_terms": True,
        "consent_ai": True,
        **body,
    }
    return owner.post(
        f"{t(tenant_id)}/engagement/{offer['id']}/accept", headers=_csrf(owner), json=payload
    )


def engage(owner: TestClient, tenant_id: str) -> None:
    """Accepted client with an engagement in force: what work and set-up require."""
    with staff() as (rev, admin):
        accept_client(owner, rev, admin, tenant_id)
        r = issue(admin, tenant_id)
        assert r.status_code == 201, r.text
        r = accept_letter(owner, tenant_id, r.json())
        assert r.status_code == 200, r.text

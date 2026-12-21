"""Client onboarding: organisation, business profile, then KYC, acceptance and the engagement
letter (Phase 1 steps 1.1, 1.4), chart of accounts and client mapping."""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from azinco_api.auth.mailer import CAPTURED
from azinco_api.core.config import Settings
from azinco_api.main import create_app
from tests.conftest import TEST_FERNET_KEY
from tests.credentials import TEST_PASSWORD
from tests.db_helpers import DB_INTEGRATION

pytestmark = [pytest.mark.integration, DB_INTEGRATION]

PASSWORD = TEST_PASSWORD


@pytest.fixture
def client() -> Iterator[TestClient]:
    settings = Settings().model_copy(
        update={
            "mail_mode": "capture",
            "mfa_encryption_key": __import__("pydantic").SecretStr(TEST_FERNET_KEY),
        }
    )
    with TestClient(create_app(settings, readiness_checks=[])) as c:
        yield c


def _email() -> str:
    return f"onb-{uuid.uuid4().hex[:12]}@example.com"


def _token_for(email: str) -> str:
    mail = next(m for m in reversed(CAPTURED) if m.to == email)
    match = re.search(r"token=([A-Za-z0-9_\-]+)", mail.body)
    assert match
    return match.group(1)


def _register_and_login(c: TestClient, email: str) -> None:
    assert (
        c.post(
            "/api/v1/auth/register",
            json={"email": email, "password": PASSWORD, "display_name": "Onboarding Client"},
        ).status_code
        == 202
    )
    assert c.post("/api/v1/auth/verify-email", json={"token": _token_for(email)}).status_code == 200
    resp = c.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD, "code": None})
    assert resp.status_code == 200


def _csrf(c: TestClient) -> dict[str, str]:
    return {"X-CSRF-Token": c.cookies.get("azinco_csrf") or ""}


def test_unauthenticated_onboarding_rejected(client: TestClient) -> None:
    resp = client.get("/api/v1/onboarding/status")
    assert resp.status_code == 401


def test_onboarding_new_user_needs_tenant(client: TestClient) -> None:
    email = _email()
    _register_and_login(client, email)

    resp = client.get("/api/v1/onboarding/status")
    assert resp.status_code == 200
    data = resp.json()
    assert data["has_tenant"] is False
    assert data["stage"] == "needs_tenant"
    assert data["tenant"] is None


def test_onboarding_lifecycle_end_to_end(client: TestClient) -> None:
    email = _email()
    _register_and_login(client, email)

    # 1. Start onboarding
    start_resp = client.post(
        "/api/v1/onboarding/start",
        headers=_csrf(client),
        json={
            "name": "Khyber Logistics Ltd",
            "home_jurisdiction": "PK",
            "base_currency": "PKR",
        },
    )
    assert start_resp.status_code == 200, start_resp.text
    tenant_id = start_resp.json()["tenant_id"]

    # Re-login or refresh to pick up membership
    client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD, "code": None})

    # Status should now indicate "profile"
    st_resp = client.get("/api/v1/onboarding/status")
    assert st_resp.status_code == 200
    st_data = st_resp.json()
    assert st_data["has_tenant"] is True
    assert st_data["stage"] == "profile"
    assert st_data["tenant"]["name"] == "Khyber Logistics Ltd"
    assert st_data["tenant"]["status"] == "onboarding"

    # 2. Submit Business Profile & Accounting Policies
    prof_resp = client.post(
        "/api/v1/onboarding/profile",
        headers=_csrf(client),
        json={
            "tenant_id": tenant_id,
            "business_type": "services",
            "entity_type": "private_limited",
            "tax_id": "NTN-9876543-2",
            "registration_number": "SEC-PK-12345",
            "industry_activities": "Freight and cargo freight forwarding",
            "fiscal_year_end_month": 6,
            "inventory_method": "none",
            "sales_tax_registered": True,
        },
    )
    assert prof_resp.status_code == 200, prof_resp.text
    assert prof_resp.json()["next_stage"] == "kyc"

    # 3. Base Standard order: KYC and acceptance first; the old pre-acceptance signing is gone.
    assert client.get("/api/v1/onboarding/status").json()["stage"] == "kyc"
    old = client.get(f"/api/v1/onboarding/engagement-letter?tenant_id={tenant_id}")
    assert old.status_code == 404
    old = client.post(
        "/api/v1/onboarding/sign-agreement",
        headers=_csrf(client),
        json={"tenant_id": tenant_id, "signer_name": "T", "signer_title": "D"},
    )
    assert old.status_code == 404

    # 4-6. Accepted, letter issued by a platform administrator and accepted by the owner.
    from tests.engagement_support import engage

    engage(client, tenant_id)
    final_data = client.get("/api/v1/onboarding/status").json()
    assert final_data["stage"] == "completed"
    assert final_data["tenant"]["status"] == "active"
    assert final_data["engagement"]["signer_name"] == "Zarmeen Qoravani"
    assert len(final_data["engagement"]["letter_sha256"]) == 64

    # 7. Select Chart of Accounts from client profile
    coa_resp = client.post(
        "/api/v1/onboarding/coa/select",
        headers=_csrf(client),
        json={"tenant_id": tenant_id, "template_version": "v1", "include_codes": []},
    )
    assert coa_resp.status_code == 200, coa_resp.text
    coa_data = coa_resp.json()
    assert coa_data["template_version"] == "v1"
    assert coa_data["account_count"] == 51  # v1: Core only, no profile rules
    assert any("no profile rules" in n for n in coa_data["notes"])
    coa_resp = client.post(
        "/api/v1/onboarding/coa/select",
        headers=_csrf(client),
        json={"tenant_id": tenant_id, "template_version": "v1", "include_codes": ["31001"]},
    )
    assert coa_resp.json()["account_count"] == 52
    draft = client.post(
        "/api/v1/onboarding/coa/select",
        headers=_csrf(client),
        json={"tenant_id": tenant_id, "template_version": "v3"},
    )
    assert draft.status_code == 422 and "Reviewer of Record" in draft.text
    memo = client.post(
        "/api/v1/onboarding/coa/select",
        headers=_csrf(client),
        json={"tenant_id": tenant_id, "include_codes": ["91001"]},
    )
    assert memo.status_code == 422  # memorandum codes are not selectable
    first_master_code = "11003"

    # 8. Upload Client Mapping CSV and retrieve it
    csv_body = (
        "Client GL code,Client account name,Master GL code\n"
        f"OLD-101,Main Bank Account,{first_master_code}\n"
    )
    map_resp = client.post(
        "/api/v1/onboarding/client-mapping",
        headers=_csrf(client),
        json={"tenant_id": tenant_id, "csv_content": csv_body},
    )
    assert map_resp.status_code == 200, map_resp.text
    map_data = map_resp.json()
    assert map_data["mapping_count"] == 1
    assert map_data["mappings"][0]["master_gl_code"] == first_master_code

    get_map = client.get(f"/api/v1/onboarding/client-mapping?tenant_id={tenant_id}")
    assert get_map.status_code == 200
    assert get_map.json()["mapping_count"] == 1
    not_selected = client.post(
        "/api/v1/onboarding/client-mapping",
        headers=_csrf(client),
        json={
            "tenant_id": tenant_id,
            "csv_content": "Client GL code,Client account name,Master GL code\n9,Stock,12003\n",
        },
    )
    assert not_selected.status_code == 422 and "12003" in not_selected.text
    assert (
        client.get(f"/api/v1/onboarding/client-mapping?tenant_id={tenant_id}").json()[
            "mapping_count"
        ]
        == 1
    )  # a refused upload changes nothing


def test_other_users_cannot_read_or_change_a_tenant(client: TestClient) -> None:
    """RLS trusts the tenant id it is given, so the API checks membership first (404, not 403)."""
    owner = _email()
    _register_and_login(client, owner)
    tenant_id = client.post(
        "/api/v1/onboarding/start",
        headers=_csrf(client),
        json={"name": "Private Co", "home_jurisdiction": "GB", "base_currency": "GBP"},
    ).json()["tenant_id"]
    client.post("/api/v1/auth/login", json={"email": owner, "password": PASSWORD, "code": None})
    assert (
        client.post(
            "/api/v1/onboarding/profile",
            headers=_csrf(client),
            json={"tenant_id": tenant_id, "business_type": "shop", "entity_type": "llc"},
        ).status_code
        == 200
    )

    client.cookies.clear()
    _register_and_login(client, _email())  # a different user
    for path in (
        f"/api/v1/onboarding/client-mapping?tenant_id={tenant_id}",
        f"/api/v1/tenants/{tenant_id}/engagement",
    ):
        assert client.get(path).status_code == 404, path
    for path, body in (
        ("/api/v1/onboarding/profile", {"business_type": "shop", "entity_type": "llc"}),
        ("/api/v1/onboarding/coa/select", {}),
        ("/api/v1/onboarding/client-mapping", {"csv_content": "x"}),
    ):
        resp = client.post(path, headers=_csrf(client), json={"tenant_id": tenant_id, **body})
        assert resp.status_code == 404, path

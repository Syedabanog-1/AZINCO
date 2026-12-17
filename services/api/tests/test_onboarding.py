"""Tests for client onboarding, business profile, and engagement letter e-signing (Phase 1 Step 1.1)."""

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
from tests.db_helpers import DB_INTEGRATION

pytestmark = [pytest.mark.integration, DB_INTEGRATION]

PASSWORD = "Tea-in-Karachi-2026!"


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
        },
    )
    assert prof_resp.status_code == 200, prof_resp.text
    assert prof_resp.json()["next_stage"] == "agreement"

    # 3. Retrieve tailored engagement letter
    letter_resp = client.get(f"/api/v1/onboarding/engagement-letter?tenant_id={tenant_id}")
    assert letter_resp.status_code == 200
    letter_data = letter_resp.json()
    assert "Khyber Logistics Ltd" in letter_data["title"]
    markdown = letter_data["content_markdown"]

    # Mandatory clause checks
    assert "Aun Ali Zaidi, FCMA" in markdown
    assert "CIMA UK" in markdown
    assert "Mode B (Full Human Verification)" in markdown
    assert "AI prepares -> deterministic code calculates -> a qualified Reviewer of Record approves" in markdown
    assert "Deliverables Lock Rule" in markdown
    assert "NTN" not in markdown or "Khyber" in markdown

    # 4. Attempt signing without consent should fail
    bad_sign = client.post(
        "/api/v1/onboarding/sign-agreement",
        headers=_csrf(client),
        json={
            "tenant_id": tenant_id,
            "signer_name": "Tariq Khan",
            "signer_title": "Managing Director",
            "confirm_legal_consent": False,
        },
    )
    assert bad_sign.status_code == 400

    # 5. Sign agreement with legal consent
    sign_resp = client.post(
        "/api/v1/onboarding/sign-agreement",
        headers=_csrf(client),
        json={
            "tenant_id": tenant_id,
            "signer_name": "Tariq Khan",
            "signer_title": "Managing Director",
            "confirm_legal_consent": True,
        },
    )
    assert sign_resp.status_code == 200, sign_resp.text
    sign_data = sign_resp.json()
    assert sign_data["status"] == "active"
    assert "agreement_id" in sign_data
    assert len(sign_data["document_hash"]) == 64  # SHA-256

    # 6. Verify final status is "completed" and tenant is active
    final_st = client.get("/api/v1/onboarding/status")
    assert final_st.status_code == 200
    final_data = final_st.json()
    assert final_data["stage"] == "completed"
    assert final_data["tenant"]["status"] == "active"
    assert final_data["agreement"]["signer_name"] == "Tariq Khan"

    # 7. Select Chart of Accounts from client profile
    coa_resp = client.post(
        "/api/v1/onboarding/coa/select",
        headers=_csrf(client),
        json={"tenant_id": tenant_id, "template_version": "v1", "include_codes": []},
    )
    assert coa_resp.status_code == 200, coa_resp.text
    coa_data = coa_resp.json()
    assert coa_data["template_version"] == "v1"
    assert coa_data["account_count"] > 0
    first_master_code = coa_data["accounts"][0]["code"]

    # 8. Upload Client Mapping CSV and retrieve it
    csv_body = (
        "Client GL code,Client account name,Master GL code\n"
        f"OLD-101,Main Bank Account,{first_master_code}\n"
    )
    map_resp = client.post(
        "/api/v1/onboarding/client-mapping",
        headers=_csrf(client),
        json={
            "tenant_id": tenant_id,
            "template_version": "v1",
            "csv_content": csv_body,
        },
    )
    assert map_resp.status_code == 200, map_resp.text
    map_data = map_resp.json()
    assert map_data["mapping_count"] == 1
    assert map_data["mappings"][0]["master_gl_code"] == first_master_code

    get_map = client.get(f"/api/v1/onboarding/client-mapping?tenant_id={tenant_id}")
    assert get_map.status_code == 200
    assert get_map.json()["mapping_count"] == 1

"""KYC parties and checklist API against the real database (Step 1.3b, migration 0015).

Covers: parties, checklist generation from the pack, beneficial owners, document attachment
(clean KYC documents only), reviewer decisions with recency checks, four-eyes, regeneration with
carried-over progress, stale detection, tenant isolation and the database guard.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import pytest
from fastapi.testclient import TestClient

from azinco_api.main import create_app
from tests.credentials import TEST_PASSWORD
from tests.db_helpers import DB_INTEGRATION, connect, set_context
from tests.review_support import _reviewer
from tests.test_onboarding import _csrf, _email, _register_and_login
from tests.test_onboarding_entity import _settings

pytestmark = [pytest.mark.integration, DB_INTEGRATION]


@pytest.fixture
def pair() -> Iterator[tuple[TestClient, TestClient]]:
    settings = _settings()
    with (
        TestClient(create_app(settings, readiness_checks=[])) as owner,
        TestClient(create_app(settings, readiness_checks=[])) as rev,
    ):
        yield owner, rev


def _client(
    c: TestClient, *, jurisdiction: str = "PK", entity_type: str = "private_limited"
) -> str:
    email = _email()
    _register_and_login(c, email)
    r = c.post(
        "/api/v1/onboarding/start",
        headers=_csrf(c),
        json={
            "name": "Synthetic Looms (Pvt) Ltd",
            "home_jurisdiction": jurisdiction,
            "base_currency": "PKR" if jurisdiction == "PK" else "GBP",
        },
    )
    assert r.status_code == 200, r.text
    tenant_id = str(r.json()["tenant_id"])
    c.post("/api/v1/auth/login", json={"email": email, "password": TEST_PASSWORD})
    r = c.post(
        "/api/v1/onboarding/profile",
        headers=_csrf(c),
        json={
            "tenant_id": tenant_id,
            "business_type": "factory",
            "entity_type": entity_type,
            "sales_tax_registered": False,
        },
    )
    assert r.status_code == 200, r.text
    return tenant_id


def _kyc(tenant_id: str) -> str:
    return f"/api/v1/tenants/{tenant_id}/kyc"


def _party(c: TestClient, tenant_id: str, **body: Any) -> dict[str, Any]:
    r = c.post(f"{_kyc(tenant_id)}/parties", headers=_csrf(c), json=body)
    assert r.status_code == 201, r.text
    data: dict[str, Any] = r.json()
    return data


def _generate(c: TestClient, tenant_id: str, **body: Any) -> Any:
    return c.post(f"{_kyc(tenant_id)}/checklist", headers=_csrf(c), json=body)


async def _clean_document(
    tenant_id: str, user_email: str, *, purpose: str = "kyc", status: str = "clean"
) -> uuid.UUID:
    """A scanned document row, as the upload flow (Step 1.2) leaves it. [MOCK] storage only."""
    conn = await connect()
    try:
        async with conn.transaction():
            await set_context(conn, None)
            user_id = await conn.fetchval("SELECT id FROM app.auth_find_user($1)", user_email)
            await set_context(conn, uuid.UUID(tenant_id), user_id)
            doc_id = uuid.uuid4()
            digest = hashlib.sha256(doc_id.bytes).hexdigest()
            await conn.execute(
                "INSERT INTO app.documents (id, tenant_id, purpose, file_name, content_type, "
                "size_bytes, declared_sha256, sha256, upload_key, object_key, status, "
                "scan_engine, scan_signature, scanned_at, uploaded_by, upload_expires_at, "
                "completed_at) VALUES ($1, $2, $3, 'evidence.pdf', 'application/pdf', 1024, "
                "$4, $4, $5, $6, $7, 'clamav-mock', $8, now(), $9, "
                "now() + interval '5 minutes', now())",
                doc_id,
                uuid.UUID(tenant_id),
                purpose,
                digest,
                f"t/{tenant_id}/incoming/{doc_id}",
                f"t/{tenant_id}/documents/{doc_id}",
                status,
                "Eicar-Test-Signature" if status == "quarantined" else None,
                user_id,
            )
            return doc_id
    finally:
        await conn.close()


def _email_of(c: TestClient) -> str:
    me = c.get("/api/v1/me")
    assert me.status_code == 200, me.text
    return str(me.json()["email"])


def _items(data: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = data["checklist"]["items"]
    return items


def _item(data: dict[str, Any], code: str, party_name: str | None = None) -> dict[str, Any]:
    for it in _items(data):
        name = it["party"]["full_name"] if it["party"] else None
        if it["code"] == code and name == party_name:
            return it
    raise AssertionError(f"no item {code} for {party_name}")


def _company(owner: TestClient) -> tuple[str, dict[str, Any]]:
    tenant_id = _client(owner)
    _party(
        owner,
        tenant_id,
        full_name="Amna Siddiqui",
        roles=["director", "shareholder"],
        ownership_percent="60",
        nationality="PK",
    )
    _party(owner, tenant_id, full_name="Bilal Khan", roles=["shareholder"], ownership_percent="40")
    _party(owner, tenant_id, full_name="Danish Ali", roles=["director", "authorised_signatory"])
    r = _generate(owner, tenant_id)
    assert r.status_code == 201, r.text
    data: dict[str, Any] = r.json()
    return tenant_id, data


# ----------------------------------------------------------------------------- tests
def test_checklist_from_profile_with_beneficial_owners(pair: tuple[TestClient, TestClient]) -> None:
    owner, _ = pair
    tenant_id, data = _company(owner)
    cl = data["checklist"]
    assert cl["client_type"] == "private_company" and cl["jurisdiction"] == "PK"
    assert cl["pack"]["version"] == "v1" and len(cl["pack"]["sha256"]) == 64
    assert cl["facts"] == {"sales_tax_registered": False}
    assert cl["escalations"] == []
    assert len(cl["beneficial_owners"]) == 2  # 60% and 40% (PK: 25% or more)
    # Draft policies: the checklist is for development and testing only.
    assert data["policy_basis"]["production_ready"] is False
    assert cl["production_ready_at_generation"] is False

    assert _item(data, "PK.ID", "Bilal Khan")["basis"] == "role:beneficial_owner"
    assert _item(data, "PK.ID", "Danish Ali")["basis"] == "role:authorised_signatory,director"
    assert _item(data, "PK.STRN")["status"] == "not_required"
    assert cl["summary"]["outstanding_required"] == 6 + 3  # 6 company documents, 3 identities
    assert cl["summary"]["complete"] is False
    assert owner.get(f"{_kyc(tenant_id)}/checklist").json() == data


def test_invalid_parties_and_unsupported_type_are_explained(
    pair: tuple[TestClient, TestClient],
) -> None:
    owner, _ = pair
    tenant_id = _client(owner)
    r = _generate(owner, tenant_id)
    assert r.status_code == 422
    assert r.json()["code"] == "kyc_parties_invalid"
    assert "a company has at least one director" in str(r.json())

    r = owner.post(
        f"{_kyc(tenant_id)}/parties",
        headers=_csrf(owner),
        json={"party_kind": "organisation", "full_name": "Holding Ltd", "roles": ["director"]},
    )
    assert r.status_code == 409  # the database refuses an organisation as director

    tenant_llc = _client(owner, entity_type="llc")
    r = _generate(owner, tenant_llc)
    assert r.status_code == 422 and r.json()["code"] == "kyc_client_type_required"


def test_documents_submit_verify_and_four_eyes(pair: tuple[TestClient, TestClient]) -> None:
    owner, rev = pair
    tenant_id, data = _company(owner)
    _reviewer(rev, tenant_id)
    base = _kyc(tenant_id)
    inc = _item(data, "PK.CO.INCORPORATION")
    ident = _item(data, "PK.ID", "Amna Siddiqui")
    officers = _item(data, "PK.CO.OFFICERS")

    # Only a clean KYC document can be attached.
    quarantined = asyncio.run(_clean_document(tenant_id, _email_of(owner), status="quarantined"))
    general = asyncio.run(_clean_document(tenant_id, _email_of(owner), purpose="general"))
    for doc in (quarantined, general):
        r = owner.post(
            f"{base}/checklist/items/{inc['id']}/document",
            headers=_csrf(owner),
            json={"document_id": str(doc)},
        )
        assert r.status_code == 422 and r.json()["code"] == "kyc_document_not_usable"

    for it in (inc, ident, officers):
        doc = asyncio.run(_clean_document(tenant_id, _email_of(owner)))
        r = owner.post(
            f"{base}/checklist/items/{it['id']}/document",
            headers=_csrf(owner),
            json={"document_id": str(doc)},
        )
        assert r.status_code == 200 and r.json()["status"] == "submitted", r.text

    # The client cannot decide; the route is not even visible to them.
    r = owner.post(
        f"{base}/checklist/items/{inc['id']}/decision",
        headers=_csrf(owner),
        json={"decision": "verify"},
    )
    assert r.status_code == 404

    r = rev.post(
        f"{base}/checklist/items/{inc['id']}/decision",
        headers=_csrf(rev),
        json={"decision": "verify"},
    )
    assert r.status_code == 200 and r.json()["status"] == "verified", r.text

    # Identity: expiry date required and must be in the future.
    url = f"{base}/checklist/items/{ident['id']}/decision"
    assert rev.post(url, headers=_csrf(rev), json={"decision": "verify"}).json()["code"] == (
        "kyc_expiry_required"
    )
    past = (datetime.now(UTC).date() - timedelta(days=1)).isoformat()
    r = rev.post(url, headers=_csrf(rev), json={"decision": "verify", "expires_on": past})
    assert r.json()["code"] == "kyc_document_expired"
    future = (datetime.now(UTC).date() + timedelta(days=900)).isoformat()
    r = rev.post(url, headers=_csrf(rev), json={"decision": "verify", "expires_on": future})
    assert r.status_code == 200 and r.json()["expires_on"] == future

    # Registry extract: no older than 90 days.
    url = f"{base}/checklist/items/{officers['id']}/decision"
    old = (datetime.now(UTC).date() - timedelta(days=91)).isoformat()
    r = rev.post(url, headers=_csrf(rev), json={"decision": "verify", "issued_on": old})
    assert r.json()["code"] == "kyc_document_too_old"
    r = rev.post(url, headers=_csrf(rev), json={"decision": "reject"})
    assert r.json()["code"] == "kyc_reason_required"
    r = rev.post(url, headers=_csrf(rev), json={"decision": "reject", "note": "Extract is stale."})
    assert r.status_code == 200 and r.json()["status"] == "rejected"

    # Four eyes: the reviewer uploads a document and cannot verify it themselves.
    doc = asyncio.run(_clean_document(tenant_id, _email_of(rev)))
    r = rev.post(
        f"{base}/checklist/items/{officers['id']}/document",
        headers=_csrf(rev),
        json={"document_id": str(doc)},
    )
    assert r.status_code == 200, r.text
    recent = (datetime.now(UTC).date() - timedelta(days=10)).isoformat()
    r = rev.post(url, headers=_csrf(rev), json={"decision": "verify", "issued_on": recent})
    assert r.status_code == 409 and "submitted a document cannot decide" in r.json()["detail"]

    # A verified item is final.
    r = owner.post(
        f"{base}/checklist/items/{inc['id']}/document",
        headers=_csrf(owner),
        json={"document_id": str(doc)},
    )
    assert r.status_code == 409

    # Alternative accepted with a reason, for an outstanding requirement.
    memart = _item(data, "PK.CO.MEMART")
    r = rev.post(
        f"{base}/checklist/items/{memart['id']}/decision",
        headers=_csrf(rev),
        json={"decision": "accept_alternative", "note": "Certified copy from SECP portal."},
    )
    assert r.status_code == 200 and r.json()["status"] == "alternative_accepted"

    summary = owner.get(f"{base}/checklist").json()["checklist"]["summary"]
    assert summary["by_status"]["verified"] == 2
    assert summary["outstanding_required"] == 9 - 3


def test_regeneration_carries_progress_and_detects_staleness(
    pair: tuple[TestClient, TestClient],
) -> None:
    owner, rev = pair
    tenant_id, data = _company(owner)
    _reviewer(rev, tenant_id)
    base = _kyc(tenant_id)
    inc = _item(data, "PK.CO.INCORPORATION")
    doc = asyncio.run(_clean_document(tenant_id, _email_of(owner)))
    owner.post(
        f"{base}/checklist/items/{inc['id']}/document",
        headers=_csrf(owner),
        json={"document_id": str(doc)},
    )
    assert (
        rev.post(
            f"{base}/checklist/items/{inc['id']}/decision",
            headers=_csrf(rev),
            json={"decision": "verify"},
        ).status_code
        == 200
    )

    assert owner.get(f"{base}/checklist").json()["checklist"]["stale"] is False
    _party(owner, tenant_id, full_name="Erum Shah", roles=["director"])
    assert owner.get(f"{base}/checklist").json()["checklist"]["stale"] is True

    r = _generate(owner, tenant_id)
    assert r.status_code == 201, r.text
    new = r.json()
    assert new["checklist"]["id"] != data["checklist"]["id"]
    assert new["checklist"]["stale"] is False
    assert _item(new, "PK.CO.INCORPORATION")["status"] == "verified"  # carried over
    assert _item(new, "PK.ID", "Erum Shah")["status"] == "missing"

    # The superseded checklist's items cannot change.
    r = owner.post(
        f"{base}/checklist/items/{_item(data, 'PK.CO.MEMART')['id']}/document",
        headers=_csrf(owner),
        json={"document_id": str(doc)},
    )
    assert r.status_code == 409 and r.json()["code"] == "kyc_checklist_superseded"


def test_facts_from_the_request_and_registration_pending(
    pair: tuple[TestClient, TestClient],
) -> None:
    owner, _ = pair
    tenant_id = _client(owner, jurisdiction="GB", entity_type="partnership")
    _party(owner, tenant_id, full_name="Partner One", roles=["partner"], ownership_percent="50")
    _party(owner, tenant_id, full_name="Partner Two", roles=["partner"], ownership_percent="50")
    r = _generate(owner, tenant_id)
    assert r.status_code == 422 and r.json()["code"] == "kyc_facts_missing"
    r = _generate(owner, tenant_id, facts={"income_tax_registered": "pending"})
    assert r.status_code == 201, r.text
    data = r.json()
    assert _item(data, "GB.PART.UTR")["requirement_state"] == "registration_pending"
    assert data["checklist"]["summary"]["registration_pending"] == 1
    # GB: exactly 50% each is more than 25%: both partners are beneficial owners.
    assert len(data["checklist"]["beneficial_owners"]) == 2


def test_tenant_isolation(pair: tuple[TestClient, TestClient]) -> None:
    owner, other = pair
    tenant_id, _ = _company(owner)
    _client(other)
    assert other.get(f"{_kyc(tenant_id)}/checklist").status_code == 404
    assert other.get(f"{_kyc(tenant_id)}/parties").status_code == 404
    r = other.post(f"{_kyc(tenant_id)}/checklist", headers=_csrf(other), json={})
    assert r.status_code == 404


def test_database_refuses_a_client_decision_even_without_the_api(
    pair: tuple[TestClient, TestClient],
) -> None:
    owner, _ = pair
    tenant_id, data = _company(owner)
    item_id = uuid.UUID(_item(data, "PK.CO.MEMART")["id"])
    email = _email_of(owner)

    async def attempt() -> None:
        conn = await connect()
        try:
            async with conn.transaction():
                await set_context(conn, None)
                uid = await conn.fetchval("SELECT id FROM app.auth_find_user($1)", email)
                await set_context(conn, uuid.UUID(tenant_id), uid)
                await conn.execute(
                    "UPDATE app.kyc_checklist_items SET status = 'alternative_accepted', "
                    "decision_note = 'self-approved' WHERE id = $1",
                    item_id,
                )
        finally:
            await conn.close()

    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        asyncio.run(attempt())

    async def delete() -> None:
        conn = await connect()
        try:
            async with conn.transaction():
                await set_context(conn, uuid.UUID(tenant_id))
                await conn.execute("DELETE FROM app.kyc_checklist_items WHERE id = $1", item_id)
        finally:
            await conn.close()

    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        asyncio.run(delete())

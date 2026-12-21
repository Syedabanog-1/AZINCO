"""PEP records and client acceptance against the real database (Step 1.3e, migration 0018).

The full path: parties → KYC checklist completed → PEP declarations and determinations →
sanctions screening → risk assessment (high, because of a PEP) confirmed by a second reviewer →
acceptance by a licensed second reviewer. Plus every refusal the database makes on its own.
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
from tests.review_support import _licence, _officer, _reviewer
from tests.test_kyc_api import _client, _email_of, _generate, _party
from tests.test_onboarding import _csrf
from tests.test_onboarding_entity import _settings
from tests.test_risk_api import _close_all_required, _confirm, _prepare, _second_reviewer
from tests.test_sanctions_api import _ensure_lists

pytestmark = [pytest.mark.integration, DB_INTEGRATION]

# Invented names that appear on no sanctions list.
AMNA, BILAL, DANISH = "Amna Qirvaleth", "Bilal Zentoray", "Danish Plovicar"
WHY = "All prerequisites reviewed; synthetic client for tests."


@pytest.fixture
def four() -> Iterator[tuple[TestClient, TestClient, TestClient, TestClient]]:
    asyncio.run(_ensure_lists())
    settings = _settings()
    with (
        TestClient(create_app(settings, readiness_checks=[])) as owner,
        TestClient(create_app(settings, readiness_checks=[])) as rev,
        TestClient(create_app(settings, readiness_checks=[])) as second,
        TestClient(create_app(settings, readiness_checks=[])) as officer,
    ):
        yield owner, rev, second, officer


def _t(tenant_id: str) -> str:
    return f"/api/v1/tenants/{tenant_id}"


def _pep(c: TestClient, tenant_id: str, party_id: str, kind: str, **body: Any) -> Any:
    return c.put(f"{_t(tenant_id)}/kyc/pep/{party_id}/{kind}", headers=_csrf(c), json=body)


def _decide(c: TestClient, tenant_id: str, **body: Any) -> Any:
    payload = {"decision": "accepted", "conflict_check": "no_conflict", "reason": WHY, **body}
    return c.post(f"{_t(tenant_id)}/acceptance/decisions", headers=_csrf(c), json=payload)


def _company(owner: TestClient) -> tuple[str, dict[str, str]]:
    tenant_id = _client(owner)
    ids = {
        AMNA: _party(
            owner,
            tenant_id,
            full_name=AMNA,
            roles=["director", "shareholder"],
            ownership_percent="60",
        )["id"],
        BILAL: _party(
            owner, tenant_id, full_name=BILAL, roles=["shareholder"], ownership_percent="40"
        )["id"],
        DANISH: _party(
            owner, tenant_id, full_name=DANISH, roles=["director", "authorised_signatory"]
        )["id"],
    }
    assert _generate(owner, tenant_id).status_code == 201
    return tenant_id, ids


def _ready_up_to_risk(
    owner: TestClient, rev: TestClient, tenant_id: str, ids: dict[str, str]
) -> None:
    _close_all_required(rev, tenant_id)
    for name, pid in ids.items():
        if name == BILAL:
            body = {
                "category": "domestic",
                "position": "Member, Provincial Assembly",
                "country": "PK",
            }
        else:
            body = {"category": "none"}
        assert _pep(owner, tenant_id, pid, "declaration", **body).status_code == 200
        r = _pep(
            rev,
            tenant_id,
            pid,
            "determination",
            note="Checked public registers and news archives.",
            **body,
        )
        assert r.status_code == 200, r.text
    r = rev.post(f"{_t(tenant_id)}/sanctions/screenings", headers=_csrf(rev))
    assert r.status_code == 201, r.text
    assert r.json()["run"]["open_matches"] == 0, r.json()["run"]["results"]


def test_full_acceptance_of_a_high_risk_client(
    four: tuple[TestClient, TestClient, TestClient, TestClient],
) -> None:
    owner, rev, second, officer = four
    tenant_id, ids = _company(owner)
    _reviewer(rev, tenant_id)
    _officer(officer)
    _licence(rev, officer, "PK")

    status = owner.get(f"{_t(tenant_id)}/acceptance/status").json()
    assert status == {"status": "pending", "decided_at": None}
    assert owner.get(f"{_t(tenant_id)}/acceptance").status_code == 404  # reviewers only

    _ready_up_to_risk(owner, rev, tenant_id, ids)

    # The PEP determination feeds the risk assessment automatically.
    risk_state = rev.get(f"{_t(tenant_id)}/risk").json()
    assert risk_state["from_pep"] == {"escalations": ["domestic_or_io_pep"]}
    a = _prepare(rev, tenant_id).json()
    assert a["flags"] == ["domestic_or_io_pep"] and a["final_band"] == "high"

    detail = rev.get(f"{_t(tenant_id)}/acceptance").json()
    unmet = {c["code"] for c in detail["checks"] if not c["met"]}
    assert unmet == {"risk"}  # not yet confirmed
    bilal = next(p for p in detail["persons"] if p["full_name"] == BILAL)
    assert bilal["determination"]["risk_escalation"] == "domestic_or_io_pep"

    _second_reviewer(second, tenant_id)
    assert _confirm(second, tenant_id, a["id"]).status_code == 200

    # High risk: the reviewer who prepared the assessment cannot accept.
    r = _decide(rev, tenant_id)
    assert r.status_code == 409 and r.json()["code"] == "acceptance_prerequisites_unmet"
    assert [e["code"] for e in r.json()["errors"]] == ["four_eyes"]

    # The second reviewer needs a verified licence too.
    r = _decide(second, tenant_id)
    assert r.status_code == 409
    assert [e["code"] for e in r.json()["errors"]] == ["licence"]
    _licence(second, officer, "PK")
    r = _decide(second, tenant_id)
    assert r.status_code == 201, r.text
    d = r.json()
    assert (d["decision"], d["final_band"], d["licence_status"], d["jurisdiction"]) == (
        "accepted",
        "high",
        "verified",
        "PK",
    )
    assert d["decided_by_name"] and len(d["basis_sha256"]) == 64
    assert d["production_ready"] is False  # draft policies

    status = owner.get(f"{_t(tenant_id)}/acceptance/status").json()
    assert status["status"] == "accepted"

    async def accepted() -> bool:
        conn = await connect()
        try:
            async with conn.transaction():
                await set_context(conn, uuid.UUID(tenant_id))
                return bool(
                    await conn.fetchval("SELECT app.client_accepted($1)", uuid.UUID(tenant_id))
                )
        finally:
            await conn.close()

    assert asyncio.run(accepted()) is True

    # A later rejection supersedes the acceptance; the client sees only "not accepted".
    r = _decide(rev, tenant_id, decision="rejected", reason="Client withdrew after review.")
    assert r.status_code == 201 and r.json()["decision"] == "rejected"
    assert owner.get(f"{_t(tenant_id)}/acceptance/status").json()["status"] == "not_accepted"
    assert asyncio.run(accepted()) is False


def test_pep_records_rules(four: tuple[TestClient, TestClient, TestClient, TestClient]) -> None:
    owner, rev, _, _ = four
    tenant_id, ids = _company(owner)
    _reviewer(rev, tenant_id)
    pid = ids[AMNA]

    r = _pep(rev, tenant_id, pid, "determination", category="none", note="Checked registers.")
    assert r.status_code == 409 and "declaration comes first" in r.json()["detail"]
    r = _pep(owner, tenant_id, pid, "declaration", category="foreign")
    assert r.status_code == 422  # a PEP needs the position
    assert _pep(owner, tenant_id, pid, "declaration", category="none").status_code == 200
    r = _pep(owner, tenant_id, pid, "determination", category="none", note="Self-cleared here.")
    assert r.status_code == 404  # the client cannot determine
    r = _pep(rev, tenant_id, pid, "determination", category="none", note="short")
    assert r.status_code == 422
    assert (
        _pep(
            rev, tenant_id, pid, "determination", category="none", note="Checked public registers."
        ).status_code
        == 200
    )

    # A new declaration supersedes the determination, which must be made again.
    assert (
        _pep(
            owner,
            tenant_id,
            pid,
            "declaration",
            category="associate_foreign",
            position="Spouse of a minister",
            country="GB",
        ).status_code
        == 200
    )
    person = next(
        p for p in rev.get(f"{_t(tenant_id)}/acceptance").json()["persons"] if p["party_id"] == pid
    )
    assert person["declaration"]["category"] == "associate_foreign"
    assert person["determination"] is None
    r = _pep(
        rev,
        tenant_id,
        pid,
        "determination",
        category="associate_foreign",
        position="Spouse of a minister",
        country="GB",
        note="Confirmed on public sources.",
    )
    assert r.json()["risk_escalation"] == "foreign_pep"
    assert rev.get(f"{_t(tenant_id)}/risk").json()["from_pep"]["escalations"] == ["foreign_pep"]

    listed = owner.get(f"{_t(tenant_id)}/kyc/pep").json()["persons"]
    assert {p["full_name"] for p in listed} == {AMNA, BILAL, DANISH}
    assert all("determination" not in p for p in listed)  # the client sees declarations only


def test_prerequisites_and_party_changes(
    four: tuple[TestClient, TestClient, TestClient, TestClient],
) -> None:
    owner, rev, _, officer = four
    tenant_id, ids = _company(owner)
    _reviewer(rev, tenant_id)
    _officer(officer)
    _licence(rev, officer, "PK")

    r = _decide(rev, tenant_id)
    assert r.status_code == 409
    assert {e["code"] for e in r.json()["errors"]} == {"kyc_checklist", "pep", "sanctions", "risk"}

    # A low-risk client is accepted by the reviewer alone.
    _ready_up_to_risk(owner, rev, tenant_id, ids)
    for pid in (ids[BILAL],):
        _pep(owner, tenant_id, pid, "declaration", category="none")
        _pep(
            rev,
            tenant_id,
            pid,
            "determination",
            category="none",
            note="Position ended; checked public sources.",
        )
    a = _prepare(rev, tenant_id).json()
    assert a["final_band"] == "low"
    assert _confirm(rev, tenant_id, a["id"]).status_code == 200
    r = _decide(rev, tenant_id, conflict_check="conflict_managed", conflict_note="Too short")
    assert r.status_code == 422
    r = _decide(
        rev,
        tenant_id,
        conflict_check="conflict_managed",
        conflict_note="Partner audits a supplier; separate team assigned.",
    )
    assert r.status_code == 201, r.text

    # A new party makes the basis out of date: accepting again is refused until redone.
    _party(owner, tenant_id, full_name="Erum Vostrikel", roles=["director"])
    unmet = {
        c["code"] for c in rev.get(f"{_t(tenant_id)}/acceptance").json()["checks"] if not c["met"]
    }
    assert {"kyc_checklist", "sanctions", "pep"} <= unmet


def test_database_refuses_an_acceptance_without_its_basis(
    four: tuple[TestClient, TestClient, TestClient, TestClient],
) -> None:
    owner, rev, _, officer = four
    tenant_id, _ = _company(owner)
    email = _reviewer(rev, tenant_id)
    _officer(officer)
    _licence(rev, officer, "PK")
    owner_email = _email_of(owner)

    async def insert(as_email: str) -> None:
        conn = await connect()
        try:
            async with conn.transaction():
                await set_context(conn, None)
                uid = await conn.fetchval("SELECT id FROM app.auth_find_user($1)", as_email)
                await set_context(conn, uuid.UUID(tenant_id), uid)
                await conn.execute(
                    "INSERT INTO app.client_acceptance_decisions (tenant_id, decision, "
                    "conflict_check, reason, basis_sha256, production_ready) "
                    "VALUES ($1, 'accepted', 'no_conflict', 'Bypassing the API here.', $2, false)",
                    uuid.UUID(tenant_id),
                    "0" * 64,
                )
        finally:
            await conn.close()

    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        asyncio.run(insert(owner_email))  # the client is not a reviewer
    with pytest.raises(asyncpg.CheckViolationError, match="KYC checklist"):
        asyncio.run(insert(email))  # a licensed reviewer, but no basis

"""Policy registry (Step 1.3a; migration 0014): versions, approval evidence, activation, gate.

Each test makes its own synthetic policy, so the register seeded by the migration is only read.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import string
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import pytest
from fastapi.testclient import TestClient

from azinco_api.main import create_app
from tests.db_helpers import DB_INTEGRATION, connect, set_context
from tests.ledger_fakes import FakeLedger
from tests.review_support import _officer
from tests.test_auth_flow import PASSWORD, _register_and_verify
from tests.test_onboarding import _csrf
from tests.test_onboarding_entity import _settings

pytestmark = [
    pytest.mark.integration,
    DB_INTEGRATION,
    pytest.mark.skipif(not os.environ.get("POSTGRES_SUPERUSER"), reason="needs POSTGRES_SUPERUSER"),
]

SEEDED = 23


def _today() -> Any:
    return datetime.now(UTC).date()


EVIDENCE = hashlib.sha256(b"synthetic signed policy approval").hexdigest()


@pytest.fixture
def officer() -> Iterator[TestClient]:
    with TestClient(create_app(_settings(), readiness_checks=[], ledger_client=FakeLedger())) as c:
        _officer(c)
        yield c


@pytest.fixture
def stranger() -> Iterator[TestClient]:
    with TestClient(create_app(_settings(), readiness_checks=[], ledger_client=FakeLedger())) as c:
        email = f"client-{uuid.uuid4().hex[:10]}@example.com"
        _register_and_verify(c, email)
        r = c.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD, "code": None})
        assert r.status_code == 200, r.text
        yield c


async def _superuser() -> asyncpg.Connection:
    return await connect(
        os.environ["POSTGRES_SUPERUSER"], os.environ.get("POSTGRES_SUPERUSER_PASSWORD", "unused")
    )


def _new_policy(required: list[str], content: dict[str, Any] | None = None) -> str:
    """A synthetic policy with a draft version 1 (inserted directly, as the migration seeds)."""
    code = "".join(random.choices(string.ascii_uppercase, k=5)) + "-01"  # noqa: S311

    async def _go() -> None:
        conn = await _superuser()
        try:
            pid = await conn.fetchval(
                "INSERT INTO app.policies (code, area, title) VALUES ($1, 'kyc', $2) RETURNING id",
                code,
                f"Synthetic policy {code}",
            )
            await conn.execute(
                "INSERT INTO app.policy_versions (policy_id, version, content, source_ref, "
                "required_approvals) VALUES ($1, 1, $2::jsonb, 'Synthetic test source', $3)",
                pid,
                json.dumps({"threshold": "25"} if content is None else content),
                required,
            )
        finally:
            await conn.close()

    asyncio.run(_go())
    return code


def _latest(c: TestClient, code: str) -> dict[str, Any]:
    r = c.get(f"/api/v1/platform/policies/{code}")
    assert r.status_code == 200, r.text
    latest: dict[str, Any] = r.json()["versions"][0]
    return latest


def _post(c: TestClient, url: str, body: dict[str, Any] | None = None) -> Any:
    return c.post(url, headers=_csrf(c), json=body or {})


def _decide(
    c: TestClient, version_id: str, kind: str, decision: str = "approved", **extra: Any
) -> Any:
    body: dict[str, Any] = {
        "approval_kind": kind,
        "decision": decision,
        "approver_name": {"founder": "Synthetic Founder", "counsel": "Synthetic Counsel"}.get(
            kind, "Synthetic Security Reviewer"
        ),
        "approver_organisation": "Synthetic Partners",
        "evidence_ref": "signoff-pack/signed/synthetic.pdf",
        "evidence_sha256": EVIDENCE,
        "signed_on": _today().isoformat(),
    }
    body.update(extra)
    return _post(c, f"/api/v1/platform/policy-versions/{version_id}/approvals", body)


async def _active_content_as_client(code: str) -> Any:
    """What a tenant-facing feature sees: the app role with no officer in context."""
    conn = await connect()
    try:
        async with conn.transaction():
            await set_context(conn, None)
            return await conn.fetchrow("SELECT * FROM app.active_policy($1)", code)
    finally:
        await conn.close()


def test_register_is_seeded_as_draft_and_only_officers_see_it(
    officer: TestClient, stranger: TestClient
) -> None:
    r = officer.get("/api/v1/platform/policies")
    assert r.status_code == 200, r.text
    seeded = {p["code"]: p for p in r.json()["policies"]}
    for code in ("KYC-01", "KYC-03", "RISK-01", "MON-01", "SEC-01", "DEL-02", "LEG-01"):
        assert seeded[code]["latest_status"] == "draft", code
        assert seeded[code]["active_version"] is None
    prefixes = {"KYC", "RISK", "SAN", "PEP", "MON", "AML", "SEC", "ROLE", "DEL", "LEG"}
    assert len([c for c in seeded if c.split("-")[0] in prefixes]) == SEEDED

    # A proposal is never readable as an approved rule.
    assert asyncio.run(_active_content_as_client("MON-01")) is None

    gate = officer.get("/api/v1/platform/policies/readiness").json()
    assert gate["ready"] is False and all(not p["active"] for p in gate["policies"])

    outstanding = officer.get("/api/v1/platform/policies/outstanding").json()
    assert outstanding["total"] >= SEEDED

    # Clients do not see platform routes at all.
    assert stranger.get("/api/v1/platform/policies").status_code == 404
    assert stranger.get("/api/v1/platform/policies/KYC-03").status_code == 404


def test_founder_approval_with_evidence_then_activation(officer: TestClient) -> None:
    code = _new_policy(["founder"])
    v1 = _latest(officer, code)
    assert v1["status"] == "draft" and v1["waiting_for"] is None

    # Without submission nobody can approve it.
    r = _decide(officer, v1["id"], "founder")
    assert r.status_code == 409 and r.json()["code"] == "not_waiting_for_this_approval"

    r = _post(officer, f"/api/v1/platform/policy-versions/{v1['id']}/submit")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "pending_founder_approval"
    assert r.json()["waiting_for"] == "founder"

    # Activation needs approval first.
    r = _post(officer, f"/api/v1/platform/policy-versions/{v1['id']}/activate")
    assert r.status_code == 409 and r.json()["code"] == "invalid_policy_transition"

    r = _decide(officer, v1["id"], "founder")
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "approved"
    approval = r.json()["approval"]
    assert approval["evidence_sha256"] == EVIDENCE and approval["recorded_by"]
    assert approval["approver_name"] == "Synthetic Founder"

    r = _post(officer, f"/api/v1/platform/policy-versions/{v1['id']}/activate")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "active" and r.json()["effective_from"] == _today().isoformat()

    row = asyncio.run(_active_content_as_client(code))
    assert row is not None and row["version"] == 1


def test_new_version_supersedes_the_active_one(officer: TestClient) -> None:
    code = _new_policy(["founder"])
    v1 = _latest(officer, code)
    _post(officer, f"/api/v1/platform/policy-versions/{v1['id']}/submit")
    _decide(officer, v1["id"], "founder")
    _post(officer, f"/api/v1/platform/policy-versions/{v1['id']}/activate")

    r = _post(
        officer,
        f"/api/v1/platform/policies/{code}/versions",
        {
            "content": {"threshold": "20"},
            "source_ref": "Founder email, synthetic",
            "change_note": "Lower threshold",
            "required_approvals": ["founder"],
        },
    )
    assert r.status_code == 201, r.text
    v2 = r.json()
    assert v2["version"] == 2 and v2["status"] == "draft"

    # Only one open version at a time.
    r = _post(
        officer,
        f"/api/v1/platform/policies/{code}/versions",
        {
            "content": {"threshold": "15"},
            "source_ref": "Another draft",
            "change_note": "Competing draft",
            "required_approvals": ["founder"],
        },
    )
    assert r.status_code == 409 and r.json()["code"] == "policy_version_open"

    _post(officer, f"/api/v1/platform/policy-versions/{v2['id']}/submit")
    _decide(officer, v2["id"], "founder")
    r = _post(officer, f"/api/v1/platform/policy-versions/{v2['id']}/activate")
    assert r.status_code == 200, r.text
    assert r.json()["superseded_version"] == 1

    versions = officer.get(f"/api/v1/platform/policies/{code}").json()["versions"]
    assert [(v["version"], v["status"]) for v in versions] == [(2, "active"), (1, "superseded")]
    row = asyncio.run(_active_content_as_client(code))
    assert row["version"] == 2 and row["content"] == '{"threshold": "20"}'


def test_stages_run_in_order_and_a_refusal_returns_the_version(officer: TestClient) -> None:
    code = _new_policy(["security_reviewer", "counsel", "founder"])
    v1 = _latest(officer, code)
    r = _post(officer, f"/api/v1/platform/policy-versions/{v1['id']}/submit")
    assert r.json()["status"] == "pending_security_review"

    # The Founder signs last; Counsel cannot jump the queue either.
    for kind in ("founder", "counsel"):
        r = _decide(officer, v1["id"], kind)
        assert r.status_code == 409 and r.json()["code"] == "not_waiting_for_this_approval"

    assert _decide(officer, v1["id"], "security_reviewer").json()["status"] == (
        "pending_counsel_approval"
    )
    assert _decide(officer, v1["id"], "counsel").json()["status"] == "pending_founder_approval"

    # A refusal needs a reason and returns the version for a new draft.
    r = _decide(officer, v1["id"], "founder", "changes_requested")
    assert r.status_code == 422 and r.json()["code"] == "decision_note_required"
    r = _decide(officer, v1["id"], "founder", "changes_requested", note="Use 20 per cent.")
    assert r.status_code == 201 and r.json()["status"] == "returned"

    detail = officer.get(f"/api/v1/platform/policies/{code}").json()["versions"][0]
    assert [a["approval_kind"] for a in detail["approvals"]] == [
        "security_reviewer",
        "counsel",
        "founder",
    ]
    r = _post(
        officer,
        f"/api/v1/platform/policies/{code}/versions",
        {
            "content": {"threshold": "20"},
            "source_ref": "Founder's comments on v1",
            "change_note": "As requested by the Founder",
            "required_approvals": ["founder", "security_reviewer", "counsel"],
        },
    )
    assert r.status_code == 201 and r.json()["version"] == 2
    assert r.json()["required_approvals"] == ["security_reviewer", "counsel", "founder"]


def test_evidence_is_validated(officer: TestClient) -> None:
    code = _new_policy(["founder"])
    v1 = _latest(officer, code)
    _post(officer, f"/api/v1/platform/policy-versions/{v1['id']}/submit")
    assert _decide(officer, v1["id"], "founder", evidence_sha256="not-a-hash").status_code == 422
    tomorrow = (_today() + timedelta(days=1)).isoformat()
    assert _decide(officer, v1["id"], "founder", signed_on=tomorrow).status_code == 422
    r = _post(
        officer,
        f"/api/v1/platform/policies/{code}/versions",
        {
            "content": {},
            "source_ref": "No Founder",
            "change_note": "Counsel only",
            "required_approvals": ["counsel"],
        },
    )
    assert r.status_code == 422


def test_database_refuses_shortcuts_even_for_officers(officer: TestClient) -> None:
    """The guards hold even if the API were bypassed: no skipped stage, no edits, no deletes."""
    code = _new_policy(["founder"])
    v1 = _latest(officer, code)

    async def _go() -> None:
        su = await _superuser()
        try:
            officer_id = await su.fetchval(
                "SELECT user_id FROM app.platform_roles ORDER BY user_id LIMIT 1"
            )
        finally:
            await su.close()
        conn = await connect()
        try:
            for sql, err in (
                (
                    "UPDATE app.policy_versions SET status = 'active', effective_from = "
                    "current_date WHERE id = $1",
                    asyncpg.exceptions.CheckViolationError,
                ),
                (
                    "UPDATE app.policy_versions SET status = 'approved' WHERE id = $1",
                    asyncpg.exceptions.CheckViolationError,
                ),
                (
                    "UPDATE app.policy_versions SET content = '{}'::jsonb WHERE id = $1",
                    asyncpg.exceptions.InsufficientPrivilegeError,
                ),
                (
                    "DELETE FROM app.policy_versions WHERE id = $1",
                    asyncpg.exceptions.InsufficientPrivilegeError,
                ),
            ):
                with pytest.raises(err):
                    async with conn.transaction():
                        await set_context(conn, None, officer_id)
                        await conn.execute(sql, uuid.UUID(v1["id"]))
            # Approval evidence cannot be inserted for a stage the version is not in.
            with pytest.raises(asyncpg.exceptions.CheckViolationError):
                async with conn.transaction():
                    await set_context(conn, None, officer_id)
                    await conn.execute(
                        "INSERT INTO app.policy_approvals (policy_version_id, approval_kind, "
                        "decision, approver_name, evidence_ref, evidence_sha256, signed_on) "
                        "VALUES ($1, 'founder', 'approved', 'X Y', 'ref', $2, current_date)",
                        uuid.UUID(v1["id"]),
                        EVIDENCE,
                    )
        finally:
            await conn.close()

    asyncio.run(_go())

    # And recorded evidence can never be changed or removed.
    _post(officer, f"/api/v1/platform/policy-versions/{v1['id']}/submit")
    approval_id = _decide(officer, v1["id"], "founder").json()["approval"]["id"]

    async def _tamper() -> None:
        conn = await connect()
        try:
            for sql in (
                "UPDATE app.policy_approvals SET approver_name = 'Someone else' WHERE id = $1",
                "DELETE FROM app.policy_approvals WHERE id = $1",
            ):
                with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
                    async with conn.transaction():
                        await conn.execute(sql, uuid.UUID(approval_id))
        finally:
            await conn.close()

    asyncio.run(_tamper())

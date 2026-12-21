"""Sanctions list import and screening against the real database (Step 1.3d, migration 0017).

The local database may hold the real lists. These tests never replace them: the importer test
runs inside a transaction that is rolled back, and the screening tests use whatever lists are
active (importing the synthetic [MOCK] lists only when none are).
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Iterator
from typing import Any

import asyncpg
import pytest
from fastapi.testclient import TestClient

from azinco_api.core.config import Settings
from azinco_api.main import create_app
from azinco_api.sanctions.importer import ImportRefusedError, import_list
from azinco_api.sanctions.screening import load_screening_pack
from tests.db_helpers import DB_INTEGRATION, connect, set_context
from tests.review_support import _reviewer
from tests.sanctions_fixtures import UK_CSV, UN_XML
from tests.test_kyc_api import _client, _email_of, _party
from tests.test_onboarding import _csrf
from tests.test_onboarding_entity import _settings

pytestmark = [
    pytest.mark.integration,
    DB_INTEGRATION,
    pytest.mark.skipif(
        not os.environ.get("AZINCO_DB_MIGRATOR_PASSWORD"), reason="needs the migrator role"
    ),
]
NOBODY = "Zqxwv Plmokn Trevalyx"


async def _migrator() -> asyncpg.Connection:
    s = Settings()
    assert s.db_migrator_password is not None
    return await connect(s.db_migrator_user, s.db_migrator_password.get_secret_value())


async def _ensure_lists() -> None:
    conn = await _migrator()
    try:
        active = {
            r["source"]
            for r in await conn.fetch(
                "SELECT source FROM app.sanctions_list_imports WHERE status = 'active'"
            )
        }
        pack = load_screening_pack()
        for source, raw in (("un_consolidated", UN_XML), ("uk_sanctions_list", UK_CSV)):
            if source not in active:
                await import_list(conn, pack, source, raw, f"mock-{source}", "Test Suite")
    finally:
        await conn.close()


async def _listed_individual() -> str:
    """A name of an individual on an active list (real or synthetic), with two or more words."""
    conn = await connect()
    try:
        await set_context(conn, None)
        name: str = await conn.fetchval(
            "SELECT n.name FROM app.sanctions_names n "
            "JOIN app.sanctions_entries e ON e.id = n.entry_id "
            "JOIN app.sanctions_list_imports i ON i.id = n.import_id "
            "WHERE i.status = 'active' AND e.entry_type = 'individual' "
            "AND cardinality(n.tokens) >= 2 ORDER BY n.name LIMIT 1"
        )
        return name
    finally:
        await conn.close()


@pytest.fixture
def pair() -> Iterator[tuple[TestClient, TestClient]]:
    asyncio.run(_ensure_lists())
    settings = _settings()
    with (
        TestClient(create_app(settings, readiness_checks=[])) as owner,
        TestClient(create_app(settings, readiness_checks=[])) as rev,
    ):
        yield owner, rev


def _base(tenant_id: str) -> str:
    return f"/api/v1/tenants/{tenant_id}/sanctions"


def _screen(rev: TestClient, tenant_id: str) -> dict[str, Any]:
    r = rev.post(f"{_base(tenant_id)}/screenings", headers=_csrf(rev))
    assert r.status_code == 201, r.text
    data: dict[str, Any] = r.json()
    return data


def _result(data: dict[str, Any], name: str) -> dict[str, Any]:
    found: dict[str, Any] = next(r for r in data["run"]["results"] if r["subject_name"] == name)
    return found


def _setup(owner: TestClient, rev: TestClient) -> tuple[str, str]:
    listed = asyncio.run(_listed_individual())
    tenant_id = _client(owner)
    _party(owner, tenant_id, full_name=listed, roles=["director"])
    _party(
        owner,
        tenant_id,
        full_name=NOBODY,
        roles=["director", "shareholder"],
        ownership_percent="100",
    )
    _reviewer(rev, tenant_id)
    return tenant_id, listed


# ----------------------------------------------------------------------------- importer
def test_importer_supersedes_refuses_and_is_idempotent() -> None:
    async def run() -> None:
        conn = await _migrator()
        pack = load_screening_pack()
        tx = conn.transaction()
        await tx.start()
        try:
            # Other tests leave UN_XML itself active, so start from a file no test commits.
            fresh = UN_XML.replace(b"2026-12-18T00", b"2026-12-17T00")
            first = await import_list(conn, pack, "un_consolidated", fresh, "un.xml", "Test Suite")
            assert (first.entries, first.names, first.unchanged) == (2, 4, False)
            again = await import_list(conn, pack, "un_consolidated", fresh, "un.xml", "Test")
            assert again.unchanged and again.import_id == first.import_id
            changed = UN_XML.replace(b"2026-12-18T00", b"2026-12-19T00")
            second = await import_list(conn, pack, "un_consolidated", changed, "un.xml", "Test")
            rows = list(
                await conn.fetch(
                    "SELECT id, status FROM app.sanctions_list_imports WHERE id = ANY($1)",
                    [first.import_id, second.import_id],
                )
            )
            statuses = {r["id"]: r["status"] for r in rows}
            assert statuses == {first.import_id: "superseded", second.import_id: "active"}
            left = await conn.fetchval(
                "SELECT count(*) FROM app.sanctions_entries WHERE import_id = $1",
                first.import_id,
            )
            assert left == 0  # entries of the older file are removed; its record stays
            with pytest.raises(ImportRefusedError, match="UK file"):
                await import_list(conn, pack, "uk_sanctions_list", UN_XML, "x.csv", "Test")
            with pytest.raises(ImportRefusedError, match="operator"):
                await import_list(conn, pack, "uk_sanctions_list", UK_CSV, "x.csv", " ")
            event = await conn.fetchval(
                "SELECT count(*) FROM audit.audit_events WHERE action = 'sanctions.list_imported' "
                "AND resource_id = $1",
                str(second.import_id),
            )
            assert event == 1
        finally:
            await tx.rollback()
            await conn.close()

    asyncio.run(run())


def test_the_app_role_cannot_write_the_lists() -> None:
    async def run() -> None:
        conn = await connect()
        try:
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.execute(
                    "UPDATE app.sanctions_list_imports SET status = 'superseded' "
                    "WHERE status = 'active'"
                )
        finally:
            await conn.close()

    asyncio.run(run())


# ----------------------------------------------------------------------------- screening
def test_screening_flags_a_listed_party_and_feeds_the_risk_assessment(
    pair: tuple[TestClient, TestClient],
) -> None:
    owner, rev = pair
    tenant_id, listed = _setup(owner, rev)

    # The client never sees screening (tipping off).
    assert owner.get(_base(tenant_id)).status_code == 404
    assert owner.post(f"{_base(tenant_id)}/screenings", headers=_csrf(owner)).status_code == 404

    state = rev.get(_base(tenant_id)).json()
    assert state["run"] is None and state["missing_sources"] == []
    assert state["policy_basis"]["production_ready"] is False

    data = _screen(rev, tenant_id)
    run = data["run"]
    assert run["subjects"] == 3  # the client's own name and two parties
    hit = _result(data, listed)
    assert hit["outcome"] == "possible_match" and hit["status"] == "open"
    assert float(hit["candidates"][0]["score"]) == 1.0
    assert _result(data, NOBODY)["status"] == "no_match"
    assert run["open_matches"] >= 1 and run["rescreen_needed"] is False
    assert {i["source"] for i in run["imports"]} == {"un_consolidated", "uk_sanctions_list"}

    risk = rev.get(f"/api/v1/tenants/{tenant_id}/risk").json()
    assert risk["from_screening"]["escalations"] == ["possible_sanctions_match"]
    a = rev.post(
        f"/api/v1/tenants/{tenant_id}/risk/assessments",
        headers=_csrf(rev),
        json={"answers": {}, "rationale": "Synthetic assessment after screening."},
    ).json()
    assert "possible_sanctions_match" in a["flags"] and a["final_band"] == "high"


def test_reviewer_decisions_and_rescreening(pair: tuple[TestClient, TestClient]) -> None:
    owner, rev = pair
    tenant_id, listed = _setup(owner, rev)
    data = _screen(rev, tenant_id)
    hit, clean = _result(data, listed), _result(data, NOBODY)
    url = f"{_base(tenant_id)}/results"

    r = rev.post(
        f"{url}/{clean['id']}/decision",
        headers=_csrf(rev),
        json={"decision": "false_positive", "note": "Nothing to decide here."},
    )
    assert r.status_code == 409  # a no-match needs no decision
    r = rev.post(
        f"{url}/{hit['id']}/decision",
        headers=_csrf(rev),
        json={"decision": "false_positive", "note": "short"},
    )
    assert r.status_code == 422
    r = rev.post(
        f"{url}/{hit['id']}/decision",
        headers=_csrf(rev),
        json={"decision": "confirmed_match", "note": "Date of birth and nationality agree."},
    )
    assert r.status_code == 200 and r.json()["status"] == "confirmed_match"
    r = rev.post(
        f"{url}/{hit['id']}/decision",
        headers=_csrf(rev),
        json={"decision": "false_positive", "note": "Changing my mind afterwards."},
    )
    assert r.status_code == 409  # decisions are final

    risk = rev.get(f"/api/v1/tenants/{tenant_id}/risk").json()
    assert risk["from_screening"]["escalations"] == ["confirmed_sanctions_prohibition"]
    a = rev.post(
        f"/api/v1/tenants/{tenant_id}/risk/assessments",
        headers=_csrf(rev),
        json={"answers": {}, "rationale": "Synthetic assessment after a confirmed match."},
    ).json()
    assert a["prohibited"] is True

    # A party change makes the screening out of date; a new run replaces the old one.
    _party(owner, tenant_id, full_name="Another Synthetic Director", roles=["director"])
    assert rev.get(_base(tenant_id)).json()["run"]["rescreen_needed"] is True
    new = _screen(rev, tenant_id)
    assert new["run"]["id"] != data["run"]["id"] and new["run"]["subjects"] == 4
    r = rev.post(
        f"{url}/{hit['id']}/decision",
        headers=_csrf(rev),
        json={"decision": "false_positive", "note": "Old run cannot change."},
    )
    assert r.status_code == 409


def test_isolation_and_database_guard(pair: tuple[TestClient, TestClient]) -> None:
    owner, rev = pair
    tenant_id, listed = _setup(owner, rev)
    data = _screen(rev, tenant_id)
    hit_id = uuid.UUID(_result(data, listed)["id"])
    email = _email_of(owner)
    other = _client(owner)
    assert rev.get(_base(other)).status_code == 404

    async def self_clear() -> None:
        conn = await connect()
        try:
            async with conn.transaction():
                await set_context(conn, None)
                uid = await conn.fetchval("SELECT id FROM app.auth_find_user($1)", email)
                await set_context(conn, uuid.UUID(tenant_id), uid)
                await conn.execute(
                    "UPDATE app.sanctions_screening_results SET status = 'false_positive', "
                    "decision_note = 'cleared by the client' WHERE id = $1",
                    hit_id,
                )
        finally:
            await conn.close()

    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        asyncio.run(self_clear())

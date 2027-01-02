"""Ingestion queue and extractions in the real database (Step 1.8b, migration 0023, ADR-0028).

The database queues a document only for a task in In Escrow (Work Active); the worker role reaches
the results only through its two functions; results are final and carry evidence.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import Iterator
from typing import Any

import asyncpg
import pytest
from fastapi.testclient import TestClient

from azinco_api.main import create_app
from tests.db_helpers import DB_INTEGRATION, connect, set_context
from tests.engagement_support import accept_client, accept_letter, issue, staff
from tests.test_kyc_api import _clean_document, _client, _email_of
from tests.test_onboarding_entity import _settings
from tests.test_tasks_api import TASK, _move, _post, _quote

pytestmark = [
    pytest.mark.integration,
    DB_INTEGRATION,
    pytest.mark.skipif(
        not os.environ.get("AZINCO_DB_WORKER_PASSWORD"), reason="needs AZINCO_DB_WORKER_PASSWORD"
    ),
]
POC: dict[str, Any] = {
    "payment_model": "pay_on_completion",
    "credit_limit": "30000",
}


class World:
    def __init__(self, owner: TestClient, rev: TestClient, admin: TestClient) -> None:
        self.owner, self.rev, self.admin = owner, rev, admin
        self.tenant = _client(owner)
        accept_client(owner, rev, admin, self.tenant)
        r = issue(admin, self.tenant, **POC)
        assert r.status_code == 201, r.text
        assert accept_letter(owner, self.tenant, r.json()).status_code == 200
        detail = _post(owner, f"/api/v1/tenants/{self.tenant}/tasks", TASK).json()
        self.task = detail["task"]["id"]
        self.url = f"/api/v1/tenants/{self.tenant}/tasks/{self.task}"
        self.item = detail["checklist"]["items"][0]["id"]

    def attach(self) -> uuid.UUID:
        doc = asyncio.run(
            _clean_document(self.tenant, _email_of(self.owner), purpose="bookkeeping")
        )
        r = _post(
            self.owner, f"{self.url}/checklist/{self.item}/documents", {"document_id": str(doc)}
        )
        assert r.status_code == 201, r.text
        return doc

    def confirm(self) -> None:
        quote = _quote(
            lines=[{"description": "July package", "quantity": "1", "unit_price": "20000"}],
            pricing_model="fixed_fee",
        )
        admin_url = f"/api/v1/platform/clients/{self.tenant}/tasks/{self.task}"
        q = _post(self.admin, f"{admin_url}/quotes", quote).json()["quotes"][0]
        r = _post(
            self.owner,
            f"{self.url}/quotes/{q['id']}/accept",
            {"quote_sha256": q["quote_sha256"]},
        )
        assert r.status_code == 200, r.text

    def start_work(self) -> None:
        assert _move(self.rev, self.url, "in_escrow").status_code == 200

    def runs(self) -> dict[uuid.UUID, str]:
        async def read() -> dict[uuid.UUID, str]:
            conn = await connect()
            try:
                async with conn.transaction():
                    await set_context(conn, uuid.UUID(self.tenant))
                    rows = await conn.fetch("SELECT document_id, status FROM app.ingestion_runs")
                    return {r["document_id"]: r["status"] for r in rows}
            finally:
                await conn.close()

        return asyncio.run(read())


@pytest.fixture
def world() -> Iterator[World]:
    with (
        TestClient(create_app(_settings(), readiness_checks=[])) as owner,
        staff() as (rev, admin),
    ):
        yield World(owner, rev, admin)


async def _worker() -> asyncpg.Connection:
    return await connect("azinco_worker", os.environ["AZINCO_DB_WORKER_PASSWORD"])


async def _claim(conn: asyncpg.Connection, document: uuid.UUID) -> asyncpg.Record:
    """Claim until this test's document comes up. Other claims are undone by the caller."""
    for _ in range(200):
        row = await conn.fetchrow("SELECT * FROM app.claim_ingestion(interval '1 minute')")
        assert row is not None, "the document is not in the queue"
        if row["document_id"] == document:
            return row
    raise AssertionError("queue too long")


async def _sha(tenant: str, document: uuid.UUID) -> str:
    conn = await connect()
    try:
        async with conn.transaction():
            await set_context(conn, uuid.UUID(tenant))
            return str(
                await conn.fetchval("SELECT sha256 FROM app.documents WHERE id = $1", document)
            )
    finally:
        await conn.close()


def _extraction(document: uuid.UUID, sha: str, **field: Any) -> str:
    value: dict[str, Any] = {
        "path": "total",
        "value": "10.00",
        "reading": "agreed",
        "confidence": 0.9,
        "source_text": "10.00",
        "page": 1,
        "bbox": {"x": 0.1, "y": 0.2, "w": 0.1, "h": 0.02},
        **field,
    }
    return json.dumps(
        {
            "document_id": str(document),
            "document_sha256": sha,
            "idempotency_key": "b" * 64,
            "engine_id": "mock",
            "engine_version": "1",
            "model": "[MOCK] fixture",
            "prompt_version": "test",
            "model_call_id": str(uuid.uuid4()),
            "pages": 1,
            "doc_type": "purchase_invoice",
            "doc_type_confidence": 0.9,
            "flags": [],
            "fields": [value],
        }
    )


FINISH = "SELECT app.finish_ingestion($1, $2, $3, $4, $5::jsonb)"


def test_documents_are_queued_only_when_work_may_start(world: World) -> None:
    early = world.attach()
    assert world.runs() == {}
    world.confirm()
    assert world.runs() == {}  # confirmed, but staff have not started the work
    world.start_work()
    assert world.runs() == {early: "queued"}
    late = world.attach()
    assert world.runs() == {early: "queued", late: "queued"}


def test_results_go_through_the_lease_and_are_final(world: World) -> None:
    document = world.attach()
    world.confirm()
    world.start_work()

    async def run() -> None:
        sha = await _sha(world.tenant, document)
        conn = await _worker()
        try:
            async with conn.transaction():
                job = await _claim(conn, document)
                good = _extraction(document, sha)
                bad: list[tuple[type[asyncpg.PostgresError], tuple[Any, ...]]] = [
                    # a lease this worker does not hold
                    (
                        asyncpg.InsufficientPrivilegeError,
                        (job["run_id"], uuid.uuid4(), "awaiting_review", None, good),
                    ),
                    # no extraction, or one of another file
                    (
                        asyncpg.CheckViolationError,
                        (job["run_id"], job["lease"], "awaiting_review", None, None),
                    ),
                    (
                        asyncpg.CheckViolationError,
                        (
                            job["run_id"],
                            job["lease"],
                            "awaiting_review",
                            None,
                            _extraction(document, "c" * 64),
                        ),
                    ),
                    # a value without evidence, or presented as entered by a person
                    (
                        asyncpg.NotNullViolationError,
                        (
                            job["run_id"],
                            job["lease"],
                            "awaiting_review",
                            None,
                            _extraction(document, sha, page=None),
                        ),
                    ),
                    (
                        asyncpg.CheckViolationError,
                        (
                            job["run_id"],
                            job["lease"],
                            "awaiting_review",
                            None,
                            _extraction(document, sha, reading="human"),
                        ),
                    ),
                    # an agent cannot accept anything
                    (
                        asyncpg.CheckViolationError,
                        (job["run_id"], job["lease"], "accepted", None, good),
                    ),
                ]
                for error, args in bad:
                    with pytest.raises(error):
                        async with conn.transaction():
                            await conn.execute(FINISH, *args)
                status = await conn.fetchval(
                    FINISH, job["run_id"], job["lease"], "awaiting_review", None, good
                )
                assert status == "awaiting_review"
                with pytest.raises(asyncpg.InsufficientPrivilegeError):  # reported once
                    async with conn.transaction():
                        await conn.execute(
                            FINISH, job["run_id"], job["lease"], "awaiting_review", None, good
                        )
                for sql in (
                    "SELECT * FROM app.extractions",
                    "INSERT INTO app.ingestion_runs (tenant_id, task_id, document_id) "
                    "VALUES (gen_random_uuid(), gen_random_uuid(), gen_random_uuid())",
                    "UPDATE app.extraction_fields SET value = '1'",
                    "SELECT app.enqueue_ingestion(gen_random_uuid(), gen_random_uuid(), NULL)",
                ):
                    with pytest.raises(asyncpg.InsufficientPrivilegeError):
                        async with conn.transaction():
                            await conn.execute(sql)
                # Leave runs of other tests, and of a developer's stack, as they were.
                raise UndoError
        except UndoError:
            pass
        finally:
            await conn.close()

    asyncio.run(run())


class UndoError(Exception):
    pass


def test_trouble_waits_and_then_goes_to_a_person(world: World) -> None:
    document = world.attach()
    world.confirm()
    world.start_work()

    async def run() -> None:
        conn = await _worker()
        su = await connect(
            os.environ["POSTGRES_SUPERUSER"],
            os.environ.get("POSTGRES_SUPERUSER_PASSWORD", "unused"),
        )
        try:
            tx = su.transaction()
            await tx.start()
            seen = []
            for _ in range(5):
                await su.execute(
                    "UPDATE app.ingestion_runs SET not_before = now() WHERE document_id = $1",
                    document,
                )
                job = await _claim(su, document)
                seen.append(
                    await su.fetchval(
                        FINISH, job["run_id"], job["lease"], "retry", "ConnectionError", None
                    )
                )
            assert seen == ["queued"] * 4 + ["failed"]
            await tx.rollback()
        finally:
            await conn.close()
            await su.close()

    asyncio.run(run())


def test_another_client_sees_nothing_and_results_cannot_be_changed(world: World) -> None:
    document = world.attach()
    world.confirm()
    world.start_work()

    async def run() -> None:
        sha = await _sha(world.tenant, document)
        su = await connect(
            os.environ["POSTGRES_SUPERUSER"],
            os.environ.get("POSTGRES_SUPERUSER_PASSWORD", "unused"),
        )
        try:
            tx = su.transaction()
            await tx.start()
            job = await _claim(su, document)
            await su.execute(
                FINISH,
                job["run_id"],
                job["lease"],
                "awaiting_review",
                None,
                _extraction(document, sha),
            )
            for sql in (
                "UPDATE app.extraction_fields SET value = '99.00'",
                "DELETE FROM app.extractions",
            ):
                with pytest.raises(asyncpg.CheckViolationError):  # even for the superuser
                    async with su.transaction():
                        await su.execute(sql)
            await su.execute("SET LOCAL ROLE azinco_app")
            for tenant, expected in ((uuid.uuid4(), 0), (uuid.UUID(world.tenant), 1)):
                await set_context(su, tenant)
                for table in ("ingestion_runs", "extractions", "extraction_fields"):
                    assert await su.fetchval(f"SELECT count(*) FROM app.{table}") == expected  # noqa: S608
            await tx.rollback()
        finally:
            await su.close()

    asyncio.run(run())

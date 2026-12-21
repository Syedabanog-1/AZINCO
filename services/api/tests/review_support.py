"""Shared set-up for the reviewer tests: real Ledger Service, reviewers, licence officer.

The `world` fixture lives in `conftest.py`; tests import the helpers from here.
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

REVIEW_MARKS = [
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
    officer: TestClient
    led: TestClient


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


def _mfa(c: TestClient) -> None:
    secret = c.post("/api/v1/auth/mfa/setup", headers=_csrf(c)).json()["secret"]
    r = c.post(
        "/api/v1/auth/mfa/confirm", headers=_csrf(c), json={"code": pyotp.TOTP(secret).now()}
    )
    assert r.status_code == 204, r.text


async def _grant_platform_role(email: str, role: str) -> None:
    # Granting platform roles has no runtime path yet (Admin console); tests use the superuser.
    conn = await connect(
        os.environ["POSTGRES_SUPERUSER"], os.environ.get("POSTGRES_SUPERUSER_PASSWORD", "unused")
    )
    try:
        user_id = await conn.fetchval("SELECT id FROM app.users WHERE email = $1", email)
        await conn.execute(
            "INSERT INTO app.platform_roles (user_id, role) VALUES ($1, $2)", user_id, role
        )
    finally:
        await conn.close()


def _officer(c: TestClient, role: str = "compliance_officer") -> None:
    """A signed-in platform officer with MFA, who verifies reviewer licences."""
    if not os.environ.get("POSTGRES_SUPERUSER"):
        pytest.skip("needs POSTGRES_SUPERUSER to grant a platform role")
    email = f"officer-{uuid.uuid4().hex[:10]}@example.com"
    _register_and_verify(c, email)
    asyncio.run(_grant_platform_role(email, role))
    r = c.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD, "code": None})
    assert r.status_code == 200, r.text
    _mfa(c)


def _licence(rev: TestClient, officer: TestClient | None, jurisdiction: str = "PK") -> str:
    """The reviewer records a licence; the officer (if given) verifies it."""
    r = rev.post(
        "/api/v1/me/reviewer-licences",
        headers=_csrf(rev),
        json={
            "professional_body": "Synthetic Institute of Accountants",
            "licence_number": f"SYN-{uuid.uuid4().hex[:6]}",
            "jurisdiction": jurisdiction,
            "valid_from": "2020-01-01",
            "valid_until": "2099-12-31",
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "pending" and r.json()["usable_for_approval"] is False
    licence_id: str = r.json()["id"]
    if officer is not None:
        v = officer.post(
            f"/api/v1/platform/reviewer-licences/{licence_id}/verify",
            headers=_csrf(officer),
            json={"note": "Checked on the institute's public register."},
        )
        assert v.status_code == 200, v.text
        assert v.json()["status"] == "verified" and v.json()["usable_for_approval"] is True
    return licence_id


def _reviewer(c: TestClient, tenant_id: str, *, mfa: bool = True) -> str:
    """A reviewer of `tenant_id`, signed in; with `mfa`, TOTP is set up (verified session)."""
    email = f"reviewer-{uuid.uuid4().hex[:10]}@example.com"
    _register_and_verify(c, email)
    asyncio.run(_add_member(tenant_id, email, "reviewer"))
    r = c.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD, "code": None})
    assert r.status_code == 200, r.text
    if mfa:
        _mfa(c)
    return email


def _base(tenant_id: str) -> str:
    return f"/api/v1/tenants/{tenant_id}/review"


def _post(c: TestClient, url: str, body: dict[str, Any] | None = None) -> Any:
    return c.post(url, headers=_csrf(c), json=body or {})


def make_world() -> Iterator[World]:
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
        # Three browsers on the same database: the client, the reviewer, the licence officer.
        with (
            TestClient(create_app(api_settings, readiness_checks=[], ledger_client=real)) as owner,
            TestClient(create_app(api_settings, readiness_checks=[], ledger_client=real)) as rev,
            TestClient(create_app(api_settings, readiness_checks=[], ledger_client=real)) as off,
        ):
            yield World(owner=owner, reviewer=rev, officer=off, led=led)

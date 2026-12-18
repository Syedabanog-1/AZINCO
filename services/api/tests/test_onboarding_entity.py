"""Legal entity set-up and its ledger accounts from the chart selection (Step 1.7, ADR-0016/0017).

Most tests use a [MOCK] ledger client that records calls, so they run in the API test container.
`test_end_to_end_with_the_real_ledger_service` runs the real Ledger Service in-process against the
same PostgreSQL; it is skipped where the `azinco_ledger` package is not installed.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Iterator, Sequence
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from azinco_api.core.config import Settings
from azinco_api.ledger.client import (
    AccountSyncResult,
    HttpLedgerClient,
    LedgerClient,
    LedgerRejectedError,
    LedgerUnavailableError,
)
from azinco_api.main import create_app
from tests.conftest import TEST_FERNET_KEY
from tests.db_helpers import DB_INTEGRATION
from tests.test_onboarding import _csrf, _email, _register_and_login

pytestmark = [pytest.mark.integration, DB_INTEGRATION]

LEDGER_TOKEN = "test-api-token-" + "a" * 32  # [MOCK] test-only service token


class FakeLedger:
    """[MOCK] Ledger Service: remembers accounts per entity, like the real `accounts/sync`."""

    def __init__(self) -> None:
        self.books: dict[uuid.UUID, dict[str, str]] = {}
        self.calls: list[tuple[uuid.UUID, uuid.UUID, uuid.UUID, int]] = []
        self.fail_next: Exception | None = None

    async def sync_accounts(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_id: uuid.UUID,
        entity_id: uuid.UUID,
        accounts: Sequence[dict[str, object]],
    ) -> AccountSyncResult:
        self.calls.append((tenant_id, actor_id, entity_id, len(accounts)))
        if self.fail_next is not None:
            exc, self.fail_next = self.fail_next, None
            raise exc
        book = self.books.setdefault(entity_id, {})
        existing = sorted(str(a["code"]) for a in accounts if a["code"] in book)
        created = [str(a["code"]) for a in accounts if a["code"] not in book]
        for a in accounts:
            book.setdefault(str(a["code"]), str(a["account_class"]))
        return AccountSyncResult(created=tuple(created), existing=tuple(existing))


def _settings() -> Settings:
    return Settings().model_copy(
        update={"mail_mode": "capture", "mfa_encryption_key": SecretStr(TEST_FERNET_KEY)}
    )


@pytest.fixture
def ledger() -> FakeLedger:
    return FakeLedger()


@pytest.fixture
def client(ledger: FakeLedger) -> Iterator[TestClient]:
    with TestClient(create_app(_settings(), readiness_checks=[], ledger_client=ledger)) as c:
        yield c


def _onboarded(c: TestClient, *, sign: bool = True, select: bool = True) -> str:
    """A signed-up client with profile, (optionally) signed letter and chart selection."""
    email = _email()
    _register_and_login(c, email)
    r = c.post(
        "/api/v1/onboarding/start",
        headers=_csrf(c),
        json={"name": "Ravi Textiles (Pvt) Ltd", "home_jurisdiction": "PK", "base_currency": "PKR"},
    )
    assert r.status_code == 200, r.text
    tenant_id = str(r.json()["tenant_id"])
    c.post("/api/v1/auth/login", json={"email": email, "password": "Tea-in-Karachi-2026!"})
    r = c.post(
        "/api/v1/onboarding/profile",
        headers=_csrf(c),
        json={
            "tenant_id": tenant_id,
            "business_type": "factory",
            "entity_type": "private_limited",
            "sales_tax_registered": True,
        },
    )
    assert r.status_code == 200, r.text
    if sign:
        r = c.post(
            "/api/v1/onboarding/sign-agreement",
            headers=_csrf(c),
            json={
                "tenant_id": tenant_id,
                "signer_name": "Ravi Kumar",
                "signer_title": "Director",
                "confirm_legal_consent": True,
            },
        )
        assert r.status_code == 200, r.text
    if select:
        r = c.post(
            "/api/v1/onboarding/coa/select",
            headers=_csrf(c),
            json={"tenant_id": tenant_id, "template_version": "v1", "include_codes": ["31001"]},
        )
        assert r.status_code == 200, r.text
        assert r.json()["account_count"] == 52
    return tenant_id


def _setup(c: TestClient, tenant_id: str, **extra: Any) -> httpx.Response:
    resp: httpx.Response = c.post(
        "/api/v1/onboarding/entity", headers=_csrf(c), json={"tenant_id": tenant_id, **extra}
    )
    return resp


def test_entity_and_accounts_are_created_from_the_selection(
    client: TestClient, ledger: FakeLedger
) -> None:
    tenant_id = _onboarded(client)
    assert client.get(f"/api/v1/onboarding/entity?tenant_id={tenant_id}").json()["entity"] is None

    r = _setup(client, tenant_id)
    assert r.status_code == 201, r.text
    data = r.json()
    entity = data["entity"]
    # Defaults come from the organisation record: the client's books are in PKR (DEC-12).
    assert entity["legal_name"] == "Ravi Textiles (Pvt) Ltd"
    assert (entity["jurisdiction"], entity["functional_currency"]) == ("PK", "PKR")
    assert data["accounts"]["created_count"] == 52 and data["accounts"]["existing_count"] == 0

    (tid, actor, eid, count) = ledger.calls[-1]
    assert str(tid) == tenant_id and str(eid) == entity["id"] and count == 52
    assert actor != tid  # the signed-in user is the actor, never the tenant

    # One entity per organisation at onboarding.
    again = _setup(client, tenant_id)
    assert again.status_code == 409 and again.json()["code"] == "entity_exists"

    # A retry or a wider selection only adds what is missing.
    r = client.post(
        "/api/v1/onboarding/coa/select",
        headers=_csrf(client),
        json={
            "tenant_id": tenant_id,
            "template_version": "v1",
            "include_codes": ["31001", "31009"],
        },
    )
    assert r.status_code == 200, r.text
    r = client.post(
        "/api/v1/onboarding/entity/accounts", headers=_csrf(client), json={"tenant_id": tenant_id}
    )
    assert r.status_code == 200, r.text
    assert r.json()["accounts"]["created"] == ["31009"]
    assert r.json()["accounts"]["existing_count"] == 52


def test_overrides_and_preconditions(client: TestClient) -> None:
    unsigned = _onboarded(client, sign=False, select=False)
    r = _setup(client, unsigned)
    assert r.status_code == 409 and r.json()["code"] == "agreement_required"

    no_chart = _onboarded(client, select=False)
    r = _setup(client, no_chart)
    assert r.status_code == 409 and r.json()["code"] == "coa_required"
    r = client.post(
        "/api/v1/onboarding/entity/accounts", headers=_csrf(client), json={"tenant_id": no_chart}
    )
    assert r.status_code == 409 and r.json()["code"] == "entity_required"
    assert client.get(f"/api/v1/onboarding/entity?tenant_id={no_chart}").json()["entity"] is None

    tenant_id = _onboarded(client)
    bad = _setup(client, tenant_id, functional_currency="pkr")
    assert bad.status_code == 422
    r = _setup(
        client,
        tenant_id,
        legal_name="Ravi Textiles UK Ltd",
        jurisdiction="GB",
        functional_currency="GBP",
    )
    assert r.status_code == 201, r.text
    assert r.json()["entity"]["functional_currency"] == "GBP"


def test_ledger_failure_keeps_the_entity_and_retry_completes(
    client: TestClient, ledger: FakeLedger
) -> None:
    tenant_id = _onboarded(client)
    ledger.fail_next = LedgerUnavailableError("down")
    r = _setup(client, tenant_id)
    assert r.status_code == 503 and r.json()["code"] == "ledger_unavailable"
    saved = client.get(f"/api/v1/onboarding/entity?tenant_id={tenant_id}").json()["entity"]
    assert saved is not None  # the entity is kept; accounts follow on retry

    ledger.fail_next = LedgerRejectedError(422, "account_class_conflict", "31001 is revenue")
    r = client.post(
        "/api/v1/onboarding/entity/accounts", headers=_csrf(client), json={"tenant_id": tenant_id}
    )
    assert r.status_code == 422 and r.json()["code"] == "account_class_conflict"

    r = client.post(
        "/api/v1/onboarding/entity/accounts", headers=_csrf(client), json={"tenant_id": tenant_id}
    )
    assert r.status_code == 200 and r.json()["accounts"]["created_count"] == 52


def test_other_organisations_cannot_set_up_or_read(client: TestClient) -> None:
    tenant_id = _onboarded(client)
    assert _setup(client, tenant_id).status_code == 201
    client.cookies.clear()
    _onboarded(client)  # a different signed-in client
    assert _setup(client, tenant_id).status_code == 404
    assert client.get(f"/api/v1/onboarding/entity?tenant_id={tenant_id}").status_code == 404


def test_http_client_without_a_token_is_unavailable() -> None:
    settings = _settings().model_copy(update={"ledger_api_token": None})
    client: LedgerClient = HttpLedgerClient(settings)
    with pytest.raises(LedgerUnavailableError, match="not configured"):
        asyncio.run(
            client.sync_accounts(
                tenant_id=uuid.uuid4(), actor_id=uuid.uuid4(), entity_id=uuid.uuid4(), accounts=[]
            )
        )


class _BridgeToTestClient(httpx.AsyncBaseTransport):
    """Sends the API's async ledger calls to an in-process Ledger Service TestClient."""

    def __init__(self, target: TestClient) -> None:
        self._target = target

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = await request.aread()
        resp = await asyncio.to_thread(
            self._target.request,
            request.method,
            request.url.path,
            content=body,
            headers=dict(request.headers),
        )
        return httpx.Response(resp.status_code, content=resp.content, headers=resp.headers)


@pytest.mark.skipif(
    not os.environ.get("AZINCO_DB_LEDGER_PASSWORD"), reason="needs AZINCO_DB_LEDGER_PASSWORD"
)
def test_end_to_end_with_the_real_ledger_service() -> None:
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
        app = create_app(api_settings, readiness_checks=[], ledger_client=real)
        with TestClient(app) as c:
            tenant_id = _onboarded(c)
            r = _setup(c, tenant_id)
            assert r.status_code == 201, r.text
            assert r.json()["accounts"]["created_count"] == 52
            got = c.get(f"/api/v1/onboarding/entity?tenant_id={tenant_id}").json()
            assert got["account_count"] == 52
            classes = {a["code"]: a["account_class"] for a in got["accounts"]}
            assert classes["31001"] == "equity" and classes["11003"] == "asset"
            r = c.post(
                "/api/v1/onboarding/entity/accounts",
                headers=_csrf(c),
                json={"tenant_id": tenant_id},
            )
            assert r.status_code == 200, r.text
            assert r.json()["accounts"] == {
                "created_count": 0,
                "existing_count": 52,
                "created": [],
            }

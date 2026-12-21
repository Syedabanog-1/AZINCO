"""Opening trial balance upload -> draft opening journal for review (Step 1.7, BS §6.4, §8.7).

Most tests use the [MOCK] ledger. `test_end_to_end_with_the_real_ledger_service` runs the real
Ledger Service in-process against the same PostgreSQL; it is skipped where the `azinco_ledger`
package is not installed (the API test container).
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from azinco_api.ledger.client import HttpLedgerClient, LedgerUnavailableError
from azinco_api.main import create_app
from tests.db_helpers import DB_INTEGRATION
from tests.ledger_fakes import FakeLedger
from tests.test_onboarding import _csrf
from tests.test_onboarding_entity import (
    LEDGER_TOKEN,
    _BridgeToTestClient,
    _onboarded,
    _settings,
    _setup,
)

pytestmark = [pytest.mark.integration, DB_INTEGRATION]

MAPPING = (
    "Client GL code,Client account name,Master GL code\n"
    "1000,Meezan current account,11003\n"
    "1010,Petty cash,11001\n"
    "2000,Creditors,21001\n"
    "3000,Paid-up capital,31001\n"
    "4000,Sales,41001\n"
)
TB = (
    "Client GL code,Client account name,Debit,Credit\n"
    '1000,Meezan current account,"500,000.00",\n'
    "1010,Petty cash,25000,\n"
    "2000,Creditors,,125000\n"
    "3000,Paid-up capital,,400000.00\n"
    "4000,Sales,0,0\n"
)
OPENING = "2026-07-01"


@pytest.fixture
def ledger() -> FakeLedger:
    if not os.environ.get("AZINCO_DB_LEDGER_PASSWORD"):
        pytest.skip("needs AZINCO_DB_LEDGER_PASSWORD to write the chart as the ledger role")
    return FakeLedger(persist_accounts=True)


@pytest.fixture
def client(ledger: FakeLedger) -> Iterator[TestClient]:
    with TestClient(create_app(_settings(), readiness_checks=[], ledger_client=ledger)) as c:
        yield c


def _ready(c: TestClient, *, mapping: bool = True) -> str:
    """Onboarded client with its entity and (optionally) the client account mapping."""
    tenant_id = _onboarded(c)
    assert _setup(c, tenant_id).status_code == 201
    if mapping:
        r = c.post(
            "/api/v1/onboarding/client-mapping",
            headers=_csrf(c),
            json={"tenant_id": tenant_id, "csv_content": MAPPING},
        )
        assert r.status_code == 200, r.text
    return tenant_id


def _upload(c: TestClient, tenant_id: str, csv: str = TB, **extra: Any) -> httpx2.Response:
    body = {"tenant_id": tenant_id, "opening_date": OPENING, "csv_content": csv, **extra}
    resp: httpx2.Response = c.post(
        "/api/v1/onboarding/opening-balances", headers=_csrf(c), json=body
    )
    return resp


def _latest(c: TestClient, tenant_id: str) -> dict[str, Any]:
    data: dict[str, Any] = c.get(
        f"/api/v1/onboarding/opening-balances?tenant_id={tenant_id}"
    ).json()
    return data


def test_trial_balance_becomes_a_draft_opening_journal(
    client: TestClient, ledger: FakeLedger
) -> None:
    tenant_id = _ready(client)
    assert _latest(client, tenant_id) == {"upload": None, "journal": None}

    r = _upload(client, tenant_id, file_name="TB 30-06-2026.csv")
    assert r.status_code == 201, r.text
    data = r.json()
    assert (data["total_debit"], data["total_credit"]) == ("525000.0000", "525000.0000")
    assert data["line_count"] == 4 and data["skipped_zero_lines"] == ["4000"]
    assert data["currency"] == "PKR" and data["journal_status"] == "draft"
    assert data["warnings"] == []

    # Every line is opening evidence pointing at the stored upload; nothing is posted.
    journal = ledger.journals[uuid.UUID(data["journal_id"])]
    assert journal["status"] == "draft"
    draft = journal["draft"]
    assert draft["source"] == "opening" and draft["journal_date"] == OPENING
    assert {line["document_id"] for line in draft["lines"]} == {data["upload_id"]}
    assert {line["evidence_type"] for line in draft["lines"]} == {"opening"}
    assert [line["debit"] for line in draft["lines"]][:2] == ["500000.0000", "25000.0000"]

    upload = _latest(client, tenant_id)["upload"]
    assert upload["id"] == data["upload_id"] and upload["status"] == "draft_created"
    assert upload["file_name"] == "TB 30-06-2026.csv" and len(upload["content_sha256"]) == 64


def test_every_problem_is_listed_and_nothing_is_saved(client: TestClient) -> None:
    tenant_id = _ready(client)
    bad = TB.replace("1010,Petty cash,25000,", "1010,Petty cash,-25000,") + "5000,Rent,100,\n"
    r = _upload(client, tenant_id, bad)
    assert r.status_code == 422 and r.json()["code"] == "invalid_trial_balance"
    messages = [e["message"] for e in r.json()["errors"]]
    assert len(messages) == 1 and "not a plain positive number" in messages[0]

    unmapped = TB + "5000,Rent,100,\n6000,Other,,100\n"
    r = _upload(client, tenant_id, unmapped)
    messages = [e["message"] for e in r.json()["errors"]]
    assert len(messages) == 2 and all("no master GL code" in m for m in messages)

    # A difference is never plugged to suspense.
    unbalanced = TB.replace("125000", "124999.99")
    r = _upload(client, tenant_id, unbalanced)
    messages = [e["message"] for e in r.json()["errors"]]
    assert messages and "does not balance" in messages[0] and "0.01" in messages[0]

    assert _latest(client, tenant_id)["upload"] is None


def test_reviewer_warnings_and_replacing_a_draft(client: TestClient, ledger: FakeLedger) -> None:
    tenant_id = _ready(client)
    first = _upload(client, tenant_id).json()

    overdraft = (
        "Client GL code,Client account name,Debit,Credit\n"
        "1000,Meezan current account,,1000\n"
        "1010,Petty cash,1000,\n"
    )
    r = _upload(client, tenant_id, overdraft)
    assert r.status_code == 201, r.text
    second = r.json()
    assert len(second["warnings"]) == 1 and "Cr balance on a Dr account" in second["warnings"][0]
    assert second["superseded_uploads"] == [first["upload_id"]]
    old = ledger.journals[uuid.UUID(first["journal_id"])]
    assert old["status"] == "discarded" and second["upload_id"] in old["reason"]
    assert _latest(client, tenant_id)["upload"]["id"] == second["upload_id"]


def test_preconditions(client: TestClient) -> None:
    no_entity = _onboarded(client)
    r = _upload(client, no_entity)
    assert r.status_code == 409 and r.json()["code"] == "entity_required"

    no_mapping = _ready(client, mapping=False)
    r = _upload(client, no_mapping)
    assert r.status_code == 409 and r.json()["code"] == "client_mapping_required"

    tenant_id = _ready(client)
    tomorrow = (datetime.now(UTC).date() + timedelta(days=1)).isoformat()
    r = _upload(client, tenant_id, opening_date=tomorrow)
    assert r.status_code == 422 and r.json()["code"] == "invalid_opening_date"


def test_ledger_down_keeps_the_upload_as_failed(client: TestClient, ledger: FakeLedger) -> None:
    tenant_id = _ready(client)
    ledger.fail_next = LedgerUnavailableError("down")
    r = _upload(client, tenant_id)
    assert r.status_code == 503 and r.json()["code"] == "ledger_unavailable"
    assert _latest(client, tenant_id)["upload"]["status"] == "ledger_failed"
    assert _upload(client, tenant_id).status_code == 201  # simply upload again


def test_other_organisations_cannot_upload_or_read(client: TestClient) -> None:
    tenant_id = _ready(client)
    assert _upload(client, tenant_id).status_code == 201
    client.cookies.clear()
    _onboarded(client)
    assert _upload(client, tenant_id).status_code == 404
    r = client.get(f"/api/v1/onboarding/opening-balances?tenant_id={tenant_id}")
    assert r.status_code == 404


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
        with TestClient(create_app(api_settings, readiness_checks=[], ledger_client=real)) as c:
            tenant_id = _ready(c)
            r = _upload(c, tenant_id)
            assert r.status_code == 201, r.text
            first = r.json()
            got = _latest(c, tenant_id)
            journal = got["journal"]
            assert journal["id"] == first["journal_id"] and journal["status"] == "draft"
            assert journal["journal_date"] == OPENING
            rows = [(x["account_code"], x["debit"], x["credit"]) for x in journal["lines"]]
            assert rows == [
                ("11003", "500000.0000", "0.0000"),
                ("11001", "25000.0000", "0.0000"),
                ("21001", "0.0000", "125000.0000"),
                ("31001", "0.0000", "400000.0000"),
            ]

            second = _upload(c, tenant_id).json()
            assert second["superseded_uploads"] == [first["upload_id"]]
            headers = {
                "Authorization": f"Bearer {LEDGER_TOKEN}",
                "X-Tenant-Id": tenant_id,
                "X-Actor-Id": str(uuid.uuid4()),
            }
            old = led.get(f"/internal/ledger/journals/{first['journal_id']}", headers=headers)
            assert old.status_code == 200, old.text
            assert old.json()["status"] == "discarded"

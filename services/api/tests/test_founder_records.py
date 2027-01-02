"""The company registration number: encrypted, and shown to the designated Founder only (ADR-0029).

The numbers here are synthetic. These tests never touch a Founder who is already designated in the
database they run against (a developer's own stack): they skip instead.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Iterator

import asyncpg
import pyotp
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from azinco_api.founder import crypto
from azinco_api.founder.designate import DesignationError, designate
from azinco_api.main import create_app
from tests.db_helpers import DB_INTEGRATION, connect, set_context
from tests.ledger_fakes import FakeLedger
from tests.review_support import _officer
from tests.test_auth_flow import PASSWORD, _register_and_verify
from tests.test_onboarding import _csrf
from tests.test_onboarding_entity import _settings

KEY = SecretStr("MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=")  # [MOCK] test key
OTHER_KEY = SecretStr("ZmVkY2JhOTg3NjU0MzIxMGZlZGNiYTk4NzY1NDMyMTA=")  # [MOCK] test key
NUMBER = "0000011111112"  # [MOCK]
URL = "/api/v1/platform/founder/company-registration"
ME = uuid.UUID("00000000-0000-4000-8000-0000000000f1")

# --- encryption (no services) ---------------------------------------------------------------------


def test_a_value_decrypts_only_for_the_same_founder_kind_and_key() -> None:
    sealed = crypto.encrypt(KEY, "k", ME, NUMBER)
    assert NUMBER not in sealed and sealed != crypto.encrypt(KEY, "k", ME, NUMBER)
    assert crypto.decrypt(KEY, "k", ME, sealed) == NUMBER
    for key, kind, who in (
        (OTHER_KEY, "k", ME),
        (KEY, "other", ME),
        (KEY, "k", uuid.uuid4()),
        (None, "k", ME),
    ):
        with pytest.raises(crypto.FounderKeyError):
            crypto.decrypt(key, kind, who, sealed)


def test_a_changed_ciphertext_is_refused() -> None:
    sealed = crypto.encrypt(KEY, "k", ME, NUMBER)
    flipped = sealed[:10] + ("A" if sealed[10] != "A" else "B") + sealed[11:]
    with pytest.raises(crypto.FounderKeyError):
        crypto.decrypt(KEY, "k", ME, flipped)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("00000-1111111-2", NUMBER),
        (NUMBER, NUMBER),
        ("1234567-8", "12345678"),
        ("1234567", "1234567"),
        ("123", None),
        ("00000-111111X-2", None),
        ("٠٠٠٠٠١١١١١١١٢", None),
    ],
)
def test_registration_number_format(text: str, expected: str | None) -> None:
    assert crypto.normalise_registration_number(text) == expected


# --- API and database -----------------------------------------------------------------------------

integration = [
    pytest.mark.integration,
    DB_INTEGRATION,
    pytest.mark.skipif(
        not (
            os.environ.get("POSTGRES_SUPERUSER") and os.environ.get("AZINCO_DB_MIGRATOR_PASSWORD")
        ),
        reason="needs POSTGRES_SUPERUSER and AZINCO_DB_MIGRATOR_PASSWORD",
    ),
]


async def _superuser() -> asyncpg.Connection:
    return await connect(
        os.environ["POSTGRES_SUPERUSER"], os.environ.get("POSTGRES_SUPERUSER_PASSWORD", "unused")
    )


async def _founder_exists() -> bool:
    conn = await _superuser()
    try:
        return bool(await conn.fetchval("SELECT count(*) FROM app.founder"))
    finally:
        await conn.close()


async def _clear() -> None:
    conn = await _superuser()
    try:
        await conn.execute("DELETE FROM app.founder_records")
        await conn.execute("DELETE FROM app.founder")
    finally:
        await conn.close()


async def _one(sql: str, *args: object) -> object:
    conn = await _superuser()
    try:
        return await conn.fetchval(sql, *args)
    finally:
        await conn.close()


class FounderBrowser:
    def __init__(self, client: TestClient) -> None:
        self.c = client
        self.email = f"founder-{uuid.uuid4().hex[:10]}@example.com"
        _register_and_verify(client, self.email)
        r = client.post(
            "/api/v1/auth/login", json={"email": self.email, "password": PASSWORD, "code": None}
        )
        assert r.status_code == 200, r.text

    def switch_on_mfa(self) -> None:
        r = self.c.post("/api/v1/auth/mfa/setup", headers=_csrf(self.c))
        self.totp = pyotp.TOTP(r.json()["secret"])
        r = self.c.post(
            "/api/v1/auth/mfa/confirm", headers=_csrf(self.c), json={"code": self.totp.now()}
        )
        assert r.status_code == 204, r.text

    def save(self, number: str = NUMBER, code: str | None = None) -> int:
        return self.c.put(
            URL,
            headers=_csrf(self.c),
            json={"registration_number": number, "code": code or self.totp.now()},
        ).status_code

    def show(self, code: str | None = None):  # type: ignore[no-untyped-def]
        return self.c.post(
            f"{URL}/show", headers=_csrf(self.c), json={"code": code or self.totp.now()}
        )

    def wrong_code(self) -> str:
        return f"{(int(self.totp.now()) + 500_000) % 1_000_000:06d}"


@pytest.fixture
def founder() -> Iterator[FounderBrowser]:
    if asyncio.run(_founder_exists()):
        pytest.skip("a Founder is already designated here; not touched")
    settings = _settings().model_copy(update={"founder_data_key": KEY})
    with TestClient(create_app(settings, readiness_checks=[], ledger_client=FakeLedger())) as c:
        browser = FounderBrowser(c)
        with pytest.raises(DesignationError, match="MFA"):
            asyncio.run(designate(browser.email))
        browser.switch_on_mfa()
        asyncio.run(designate(browser.email))
        try:
            yield browser
        finally:
            asyncio.run(_clear())


@pytest.mark.integration
class TestFounderRecord:
    pytestmark = integration

    def test_save_then_show_with_a_fresh_code(self, founder: FounderBrowser) -> None:
        assert founder.c.get(URL).json() == {"recorded": False, "updated_at": None}
        assert founder.show().status_code == 404
        assert founder.save("00000-1111111-2") == 204
        status = founder.c.get(URL)
        assert status.json()["recorded"] is True and NUMBER not in status.text
        shown = founder.show()
        assert shown.json() == {"registration_number": NUMBER}
        assert shown.headers["cache-control"] == "no-store"
        stored = str(asyncio.run(_one("SELECT ciphertext FROM app.founder_records")))
        assert stored.startswith("v1:") and NUMBER not in stored
        leaks = asyncio.run(
            _one("SELECT count(*) FROM audit.audit_events e WHERE e::text LIKE $1", f"%{NUMBER}%")
        )
        assert leaks == 0
        seen = asyncio.run(
            _one(
                "SELECT count(*) FROM audit.audit_events WHERE action = 'founder.record.shown' "
                "AND actor_id = (SELECT user_id FROM app.founder)"
            )
        )
        assert seen == 1

    def test_everyone_else_gets_404_even_a_platform_admin(self, founder: FounderBrowser) -> None:
        assert founder.save() == 204
        with TestClient(
            create_app(_settings(), readiness_checks=[], ledger_client=FakeLedger())
        ) as other:
            assert other.get(URL).status_code == 401
            _officer(other, "platform_admin")
            assert other.get(URL).status_code == 404
            r = other.post(f"{URL}/show", headers=_csrf(other), json={"code": "000000"})
            assert r.status_code == 404
            r = other.put(
                URL,
                headers=_csrf(other),
                json={"registration_number": "1234567", "code": "000000"},
            )
            assert r.status_code == 404
        assert founder.show().json()["registration_number"] == NUMBER

    def test_wrong_codes_lock_the_record_even_for_the_right_code(
        self, founder: FounderBrowser
    ) -> None:
        assert founder.save() == 204
        for _ in range(5):
            r = founder.show(founder.wrong_code())
            assert r.status_code == 403 and NUMBER not in r.text
        assert founder.show().status_code == 429

    def test_a_bad_number_is_refused_without_repeating_it(self, founder: FounderBrowser) -> None:
        r = founder.c.put(
            URL,
            headers=_csrf(founder.c),
            json={"registration_number": "98765", "code": founder.totp.now()},
        )
        assert r.status_code == 422 and "98765" not in r.text

    def test_the_database_hides_and_protects_the_record(self, founder: FounderBrowser) -> None:
        assert founder.save() == 204

        async def check() -> None:
            conn = await connect()
            try:
                async with conn.transaction():
                    await set_context(conn, None, uuid.uuid4())  # any other user
                    assert await conn.fetchval("SELECT count(*) FROM app.founder_records") == 0
                    assert await conn.fetchval("SELECT count(*) FROM app.founder") == 0
                with pytest.raises(asyncpg.InsufficientPrivilegeError):  # nobody appoints a Founder
                    await conn.execute(
                        "INSERT INTO app.founder (user_id) VALUES (gen_random_uuid())"
                    )
                me = await _one("SELECT user_id FROM app.founder")
                assert isinstance(me, uuid.UUID)
                with pytest.raises(asyncpg.CheckViolationError):  # plain text is refused
                    async with conn.transaction():
                        await set_context(conn, None, me)
                        await conn.execute("UPDATE app.founder_records SET ciphertext = $1", NUMBER)
            finally:
                await conn.close()
            su = await _superuser()
            try:
                for role in ("worker", "ledger", "audit", "readonly"):
                    for table in ("founder", "founder_records"):
                        assert not await su.fetchval(
                            "SELECT has_table_privilege($1, $2, 'SELECT')",
                            f"azinco_{role}",
                            f"app.{table}",
                        )
            finally:
                await su.close()

        asyncio.run(check())

    def test_only_one_founder_and_replacing_removes_the_old_record(
        self, founder: FounderBrowser
    ) -> None:
        assert founder.save() == 204
        settings = _settings()
        with TestClient(create_app(settings, readiness_checks=[], ledger_client=FakeLedger())) as c:
            second = FounderBrowser(c)
            second.switch_on_mfa()
            with pytest.raises(DesignationError, match="already designated"):
                asyncio.run(designate(second.email))
            asyncio.run(designate(second.email, replace=True))
        assert founder.c.get(URL).status_code == 404
        assert asyncio.run(_one("SELECT count(*) FROM app.founder_records")) == 0

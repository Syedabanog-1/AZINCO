"""Shared fixtures. Unit tests never touch real services."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator, Sequence
from typing import TYPE_CHECKING

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from hypothesis import settings as hypothesis_settings
from pydantic import SecretStr

from azinco_api.core.config import Environment, Settings
from azinco_api.health.checks import ReadinessCheck
from azinco_api.main import create_app

if TYPE_CHECKING:
    from tests.review_support import World

# Read-only CI containers: no Hypothesis example database (same profile as packages/py-common).
hypothesis_settings.register_profile("ci", database=None, deadline=None)
hypothesis_settings.register_profile("dev", deadline=None)
hypothesis_settings.load_profile("ci" if os.environ.get("AZINCO_ENV") == "ci" else "dev")

# Fixed [MOCK] key for tests only (generated with cryptography.fernet.Fernet.generate_key()).
TEST_FERNET_KEY = "Y2VJd3l6cHJ0b3lJdlE5bmlHdmJ4S2hQUTN0d3VmM0E="


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "env": Environment.CI,
        "log_level": "WARNING",
        "db_app_password": SecretStr("test-app-password"),
        "redis_url": SecretStr("redis://:test-redis@localhost:6379/0"),
        "s3_endpoint": "http://localhost:9000",
        "s3_access_key": SecretStr("test-access"),
        "s3_secret_key": SecretStr("test-secret-key"),
        "readiness_timeout_seconds": 0.5,
        "mfa_encryption_key": SecretStr(TEST_FERNET_KEY),
        "s3_sse": "AES256",
    }
    values.update(overrides)
    return Settings.model_validate(values)


class FakeCheck:
    """[MOCK] readiness check used only in unit tests."""

    def __init__(self, name: str, error: Exception | None = None, delay: float = 0.0) -> None:
        self.name = name
        self._error = error
        self._delay = delay

    async def __call__(self) -> None:
        if self._delay:
            import asyncio

            await asyncio.sleep(self._delay)
        if self._error is not None:
            raise self._error


AppFactory = Callable[..., FastAPI]


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
def app_factory(settings: Settings) -> AppFactory:
    def _factory(
        checks: Sequence[ReadinessCheck] | None = None, app_settings: Settings | None = None
    ) -> FastAPI:
        default: list[ReadinessCheck] = [FakeCheck("postgres"), FakeCheck("redis")]
        return create_app(app_settings or settings, checks if checks is not None else default)

    return _factory


@pytest.fixture
def client(app_factory: AppFactory) -> Iterator[TestClient]:
    with TestClient(app_factory(), raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def world() -> Iterator[World]:
    """Client, reviewer and licence officer browsers with the real Ledger Service in-process."""
    from tests.review_support import make_world

    yield from make_world()

"""Application factory.

Run with:  uvicorn azinco_api.main:create_app --factory --port 8000
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from azinco_api import __version__
from azinco_api.audit.router import router as audit_router
from azinco_api.auth.router import router as auth_router
from azinco_api.core.config import Settings, get_settings
from azinco_api.core.errors import register_exception_handlers
from azinco_api.core.logging import configure_logging, get_logger
from azinco_api.core.middleware import RequestContextMiddleware
from azinco_api.db.session import create_engine, create_session_factory
from azinco_api.documents.router import router as documents_router
from azinco_api.engagement.router import admin_router as engagement_admin_router
from azinco_api.engagement.router import client_router as engagement_client_router
from azinco_api.founder.router import router as founder_router
from azinco_api.health.checks import ReadinessCheck, close_checks, default_checks, warm_up
from azinco_api.health.router import router as health_router
from azinco_api.kyc.acceptance import router as acceptance_router
from azinco_api.kyc.risk_router import router as risk_router
from azinco_api.kyc.router import router as kyc_router
from azinco_api.ledger.client import HttpLedgerClient, LedgerClient
from azinco_api.onboarding.opening_balances import router as opening_balances_router
from azinco_api.onboarding.router import router as onboarding_router
from azinco_api.payments.router import admin_router as payments_admin_router
from azinco_api.payments.router import tenant_router as payments_router
from azinco_api.payments.router import webhook_router as payments_webhook_router
from azinco_api.policy.registry import router as policy_router
from azinco_api.review.client_questions import router as client_questions_router
from azinco_api.review.licences import router as licences_router
from azinco_api.review.router import router as review_router
from azinco_api.sanctions.router import router as sanctions_router
from azinco_api.tasks.router import admin_router as tasks_admin_router
from azinco_api.tasks.router import tenant_router as tasks_router


def create_app(
    settings: Settings | None = None,
    readiness_checks: Sequence[ReadinessCheck] | None = None,
    engine: AsyncEngine | None = None,
    ledger_client: LedgerClient | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    # Creating the engine does not connect; connections open lazily per request.
    db_engine = engine or create_engine(settings)

    @asynccontextmanager
    async def lifespan(app_: FastAPI) -> AsyncIterator[None]:
        checks = app_.state.readiness_checks
        # Warm up in the background: startup (and /health) must not wait for dependencies.
        warm = asyncio.create_task(warm_up(checks, settings.readiness_timeout_seconds))
        yield
        warm.cancel()
        await close_checks(checks)
        await db_engine.dispose()

    app = FastAPI(
        lifespan=lifespan,
        title="AZINCO API",
        version=__version__,
        description=(
            "AZINCO public REST API. AI prepares, deterministic code calculates, "
            "a qualified Reviewer of Record approves."
        ),
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
    )
    app.state.settings = settings
    app.state.db_engine = db_engine
    app.state.session_factory = create_session_factory(db_engine)
    app.state.ledger_client = ledger_client or HttpLedgerClient(settings)
    app.state.readiness_checks = (
        list(readiness_checks) if readiness_checks is not None else default_checks(settings)
    )

    register_exception_handlers(app)
    app.add_middleware(RequestContextMiddleware)
    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(audit_router)
    app.include_router(onboarding_router)
    app.include_router(opening_balances_router)
    app.include_router(review_router)
    app.include_router(licences_router)
    app.include_router(policy_router)
    app.include_router(founder_router)
    app.include_router(client_questions_router)
    app.include_router(documents_router)
    app.include_router(kyc_router)
    app.include_router(risk_router)
    app.include_router(sanctions_router)
    app.include_router(acceptance_router)
    app.include_router(engagement_admin_router)
    app.include_router(engagement_client_router)
    app.include_router(tasks_router)
    app.include_router(tasks_admin_router)
    app.include_router(payments_router)
    app.include_router(payments_webhook_router)
    app.include_router(payments_admin_router)

    get_logger("azinco.api").info(
        "api.configured", environment=settings.env.value, docs=settings.docs_enabled
    )
    return app

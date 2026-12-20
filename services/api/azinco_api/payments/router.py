"""Invoices, payments, webhooks and settlement (Step 1.6 [SANDBOX]; ADR-0027).

Client (`/api/v1/tenants/{tenant_id}`):
* `GET /invoices` (`invoice:read`): the client's invoices, with how to pay them.
* `POST /invoices/{id}/checkout` (`payment:make`): start paying by "Banking Channels" or "Card".
* `POST /checkouts/{id}/sandbox-complete` (`payment:make`, never in production): [SANDBOX] the mock
  Banking Channels provider sends its signed confirmation through the real webhook path.

Providers: `POST /api/v1/payments/webhooks/{provider}`: no session and no CSRF; the signature
is the authentication.

Platform administrators (`/api/v1/platform/payments`, `platform:payment_providers_manage`):
providers, rates, events, settlement runs; `POST /settlements` runs a day's reconciliation.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any, Literal, NoReturn

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from azinco_api.auth.deps import (
    ProblemHTTPException,
    csrf_protect,
    get_session_factory,
    get_settings_dep,
    require_platform_permission,
    require_tenant_permission,
)
from azinco_api.auth.rbac import Permission
from azinco_api.auth.service import Principal
from azinco_api.core.config import Settings
from azinco_api.db.tenancy import tenant_session
from azinco_api.payments.providers import DISPLAY, providers
from azinco_api.payments.service import (
    PaymentError,
    complete_sandbox,
    handle_webhook,
    methods,
    run_settlement,
    start_checkout,
)

tenant_router = APIRouter(
    prefix="/api/v1/tenants/{tenant_id}", tags=["payments"], dependencies=[Depends(csrf_protect)]
)
webhook_router = APIRouter(prefix="/api/v1/payments/webhooks", tags=["payments"])
admin_router = APIRouter(
    prefix="/api/v1/platform/payments", tags=["payments"], dependencies=[Depends(csrf_protect)]
)

Factory = Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)]
AppSettings = Annotated[Settings, Depends(get_settings_dep)]
Reader = Annotated[Principal, Depends(require_tenant_permission(Permission.INVOICE_READ))]
Payer = Annotated[Principal, Depends(require_tenant_permission(Permission.PAYMENT_MAKE))]
Admin = Annotated[
    Principal, Depends(require_platform_permission(Permission.PLATFORM_PAYMENT_PROVIDERS_MANAGE))
]


def _raise(exc: PaymentError) -> NoReturn:
    raise ProblemHTTPException(exc.status, exc.detail, exc.code) from exc


class CheckoutIn(BaseModel):
    method: Literal["banking_channels", "card"]


class SettlementIn(BaseModel):
    provider_code: str = Field(pattern=r"^[a-z][a-z0-9_]{2,40}$")
    settlement_date: date
    report_csv: str | None = Field(default=None, max_length=2_000_000)


INVOICE_COLUMNS = (
    "i.id, i.task_id, i.number, i.kind, i.status, i.currency, i.amount, i.breakdown, i.issued_at, "
    "i.due_at, i.paid_at, t.title AS task_title, p.received_at, p.amount_base, p.amount_pkr, "
    "p.fx_rate_usd, p.fx_rate_pkr, p.fx_rate_date, p.fx_source, pp.display_group"
)


def invoice_out(r: Any, *, staff: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": str(r["id"]),
        "task_id": str(r["task_id"]),
        "task_title": r["task_title"],
        "number": r["number"],
        "kind": r["kind"],
        "status": r["status"],
        "currency": r["currency"],
        "amount": f"{r['amount']:.2f}",
        "issued_at": r["issued_at"].isoformat(),
        "due_at": r["due_at"].isoformat(),
        "paid_at": None if r["paid_at"] is None else r["paid_at"].isoformat(),
        "paid_with": None if r["display_group"] is None else DISPLAY[r["display_group"]],
    }
    if staff and r["received_at"] is not None:
        out["payment"] = {
            "amount_usd": f"{r['amount_base']:.4f}",
            "amount_pkr": f"{r['amount_pkr']:.4f}",
            "fx_rate_usd": f"{r['fx_rate_usd']}",
            "fx_rate_pkr": f"{r['fx_rate_pkr']}",
            "fx_rate_date": None if r["fx_rate_date"] is None else r["fx_rate_date"].isoformat(),
            "fx_source": r["fx_source"],
        }
    return out


async def invoices_for(
    s: AsyncSession, *, task_id: uuid.UUID | None, staff: bool
) -> list[dict[str, Any]]:
    rows = (
        (
            await s.execute(
                text(
                    f"SELECT {INVOICE_COLUMNS} FROM app.invoices i "  # noqa: S608
                    "JOIN app.tasks t ON t.id = i.task_id "
                    "LEFT JOIN app.payments p ON p.id = i.payment_id "
                    "LEFT JOIN app.payment_providers pp ON pp.code = p.provider_code "
                    "WHERE (CAST(:k AS uuid) IS NULL OR i.task_id = CAST(:k AS uuid)) "
                    "ORDER BY i.issued_at"
                ),
                {"k": None if task_id is None else str(task_id)},
            )
        )
        .mappings()
        .all()
    )
    return [invoice_out(r, staff=staff) for r in rows]


@tenant_router.get("/invoices")
async def list_invoices(
    tenant_id: uuid.UUID, principal: Reader, factory: Factory, settings: AppSettings
) -> dict[str, Any]:
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        return {
            "invoices": await invoices_for(s, task_id=None, staff=False),
            "methods": await methods(s, settings),
        }


@tenant_router.post("/invoices/{invoice_id}/checkout", status_code=201)
async def checkout(
    tenant_id: uuid.UUID,
    invoice_id: uuid.UUID,
    payload: CheckoutIn,
    principal: Payer,
    factory: Factory,
    settings: AppSettings,
) -> dict[str, Any]:
    try:
        return await start_checkout(
            factory, settings, tenant_id, invoice_id, payload.method, principal.user_id
        )
    except PaymentError as exc:
        _raise(exc)


@tenant_router.post("/checkouts/{checkout_id}/sandbox-complete")
async def sandbox_complete(
    tenant_id: uuid.UUID,
    checkout_id: uuid.UUID,
    principal: Payer,
    factory: Factory,
    settings: AppSettings,
) -> dict[str, Any]:
    try:
        return await complete_sandbox(factory, settings, tenant_id, checkout_id, principal.user_id)
    except PaymentError as exc:
        _raise(exc)


@webhook_router.post("/{provider_code}")
async def webhook(
    provider_code: str, request: Request, factory: Factory, settings: AppSettings
) -> JSONResponse:
    impl = providers(settings).get(provider_code)
    if impl is None:
        return JSONResponse({"status": "unknown_provider"}, status_code=404)
    body = await request.body()
    if len(body) > 1_000_000:
        return JSONResponse({"status": "too_large"}, status_code=413)
    status, result = await handle_webhook(
        factory, settings, provider_code, request.headers.get(impl.signature_header), body
    )
    return JSONResponse(result, status_code=status)


@admin_router.get("")
async def payments_overview(
    principal: Admin, factory: Factory, settings: AppSettings
) -> dict[str, Any]:
    impl = providers(settings)
    async with tenant_session(factory, None, principal.user_id) as s:
        provs = (
            (await s.execute(text("SELECT * FROM app.payment_providers ORDER BY code")))
            .mappings()
            .all()
        )
        events = (
            (
                await s.execute(
                    text(
                        "SELECT provider_code, event_id, event_type, status, reason, attempts, "
                        "received_at, summary FROM app.webhook_events ORDER BY received_at DESC "
                        "LIMIT 50"
                    )
                )
            )
            .mappings()
            .all()
        )
        runs = (
            (
                await s.execute(
                    text("SELECT * FROM app.settlement_runs ORDER BY run_at DESC LIMIT 30")
                )
            )
            .mappings()
            .all()
        )
        rates = (
            (
                await s.execute(
                    text(
                        "SELECT rate_date, currency, pkr_per_unit, source FROM app.fx_rates "
                        "ORDER BY rate_date DESC, currency LIMIT 30"
                    )
                )
            )
            .mappings()
            .all()
        )
    return {
        "providers": [
            {
                "code": p["code"],
                "segment": p["segment"],
                "display_group": p["display_group"],
                "client_label": DISPLAY[p["display_group"]],
                "enabled": p["enabled"],
                "sandbox": p["sandbox"],
                "configured": bool(impl.get(p["code"]) and impl[p["code"]].configured()),
            }
            for p in provs
        ],
        "events": [{**dict(e), "received_at": e["received_at"].isoformat()} for e in events],
        "settlements": [
            {
                "id": str(r["id"]),
                "provider_code": r["provider_code"],
                "settlement_date": r["settlement_date"].isoformat(),
                "report_source": r["report_source"],
                "matched": r["matched"],
                "exceptions": r["exceptions"],
                "status": r["status"],
                "run_at": r["run_at"].isoformat(),
            }
            for r in runs
        ],
        "fx_rates": [
            {
                "rate_date": r["rate_date"].isoformat(),
                "currency": r["currency"],
                "pkr_per_unit": f"{r['pkr_per_unit']}",
                "source": r["source"],
            }
            for r in rates
        ],
    }


@admin_router.post("/settlements", status_code=201)
async def settle(payload: SettlementIn, principal: Admin, factory: Factory) -> dict[str, Any]:
    try:
        return await run_settlement(
            factory,
            payload.provider_code,
            payload.settlement_date,
            principal.user_id,
            csv_report=payload.report_csv,
        )
    except PaymentError as exc:
        _raise(exc)

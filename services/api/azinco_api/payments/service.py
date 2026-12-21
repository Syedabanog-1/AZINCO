"""Billing and payments service (Step 1.6 [SANDBOX]; ADR-0027).

The Billing and Escrow component of Base Standard §7.3(13) is deterministic code, not a model:

* invoices are made by the database from accepted quotes when a task reaches a billing state;
* a checkout starts a payment through the provider behind the method the client chose;
* a webhook is verified (signature), stored once per event (idempotency), and a paid event becomes
  a payment of exactly the open invoice's amount, with the USD and PKR amounts at that day's rate.
  The database then settles the invoice and moves the task (In Escrow / Completed & Settled);
* each day the payments are reconciled against the provider's settlement report (§5.2).

No agent and no person can record a payment: only the billing system user, from a verified event.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from azinco_api.audit.writer import ActorType, record
from azinco_api.core.config import Environment, Settings
from azinco_api.db.tenancy import tenant_session
from azinco_api.fx.rates import FxMissingError, conversion_for
from azinco_api.payments.providers import (
    DISPLAY,
    CheckoutRequest,
    MockBankingProvider,
    ProviderEvent,
    ProviderUnavailableError,
    WebhookRejectedError,
    providers,
)

SYSTEM_USER_ID = uuid.UUID("00000000-0000-4000-8000-00000000b111")
PKT = ZoneInfo("Asia/Karachi")


class PaymentError(Exception):
    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status, self.code, self.detail = status, code, detail


# ----------------------------------------------------------------------------- methods
async def methods(s: AsyncSession, settings: Settings) -> list[dict[str, Any]]:
    """What the client may choose. Only the display groups; never a provider name."""
    rows = (
        (
            await s.execute(
                text(
                    "SELECT code, display_group, enabled, sandbox FROM app.payment_providers "
                    "ORDER BY display_group, code"
                )
            )
        )
        .mappings()
        .all()
    )
    impl = providers(settings)
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        group = r["display_group"]
        p = impl.get(r["code"])
        ok = bool(
            r["enabled"]
            and p is not None
            and p.configured()
            and not (r["sandbox"] and settings.env == Environment.PROD)
        )
        if group not in out or (ok and not out[group]["available"]):
            out[group] = {
                "method": group,
                "label": DISPLAY[group],
                "available": ok,
                "sandbox": bool(r["sandbox"]),
            }
    return list(out.values())


async def _provider_for(s: AsyncSession, settings: Settings, method: str) -> tuple[str, bool]:
    rows = (
        (
            await s.execute(
                text(
                    "SELECT code, sandbox FROM app.payment_providers "
                    "WHERE display_group = :g AND enabled ORDER BY code"
                ),
                {"g": method},
            )
        )
        .mappings()
        .all()
    )
    impl = providers(settings)
    for r in rows:
        p = impl.get(r["code"])
        if p is None or not p.configured():
            continue
        if r["sandbox"] and settings.env == Environment.PROD:
            continue
        return str(r["code"]), bool(r["sandbox"])
    raise PaymentError(409, "payment_method_unavailable", f"{DISPLAY[method]} is not available.")


# ----------------------------------------------------------------------------- checkout
async def start_checkout(
    factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    tenant_id: uuid.UUID,
    invoice_id: uuid.UUID,
    method: str,
    user_id: uuid.UUID,
) -> dict[str, Any]:
    async with tenant_session(factory, tenant_id, user_id) as s:
        inv = (
            (
                await s.execute(
                    text(
                        "SELECT i.id, i.number, i.status, i.amount, i.currency, i.task_id "
                        "FROM app.invoices i WHERE i.id = :i"
                    ),
                    {"i": invoice_id},
                )
            )
            .mappings()
            .first()
        )
        if inv is None:
            raise PaymentError(404, "not_found", "Not found.")
        if inv["status"] != "issued":
            raise PaymentError(409, "invoice_not_open", "This invoice is not open for payment.")
        code, sandbox = await _provider_for(s, settings, method)
        checkout_id = (
            await s.execute(
                text(
                    "INSERT INTO app.checkouts (tenant_id, invoice_id, provider_code, created_by) "
                    "VALUES (:t, :i, :p, :u) RETURNING id"
                ),
                {"t": tenant_id, "i": invoice_id, "p": code, "u": user_id},
            )
        ).scalar_one()
    web = settings.public_web_url.rstrip("/")
    req = CheckoutRequest(
        checkout_id=checkout_id,
        tenant_id=tenant_id,
        invoice_id=invoice_id,
        invoice_number=str(inv["number"]),
        amount=Decimal(inv["amount"]),
        currency=str(inv["currency"]),
        success_url=f"{web}/tasks/{inv['task_id']}?paid={checkout_id}",
        cancel_url=f"{web}/tasks/{inv['task_id']}",
    )
    try:
        started = await providers(settings)[code].start(req)
    except ProviderUnavailableError as exc:
        async with tenant_session(factory, tenant_id, user_id) as s:
            await s.execute(
                text("UPDATE app.checkouts SET status = 'failed' WHERE id = :c"),
                {"c": checkout_id},
            )
        raise PaymentError(502, "payment_provider_error", str(exc)) from exc
    async with tenant_session(factory, tenant_id, user_id) as s:
        await s.execute(
            text("UPDATE app.checkouts SET provider_ref = :r, redirect_url = :u WHERE id = :c"),
            {"r": started.provider_ref, "u": started.redirect_url, "c": checkout_id},
        )
        await record(
            s,
            "payment.checkout_started",
            actor_id=user_id,
            tenant_id=tenant_id,
            resource_type="invoice",
            resource_id=invoice_id,
            details={"checkout_id": str(checkout_id), "method": method},
        )
    return {
        "checkout_id": str(checkout_id),
        "method": method,
        "label": DISPLAY[method],
        "redirect_url": started.redirect_url,
        "instructions": started.instructions,
        "sandbox": sandbox,
    }


async def complete_sandbox(
    factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    tenant_id: uuid.UUID,
    checkout_id: uuid.UUID,
    user_id: uuid.UUID,
) -> dict[str, Any]:
    """[SANDBOX] The mock provider sends its signed confirmation through the real webhook path."""
    if settings.env == Environment.PROD:
        raise PaymentError(404, "not_found", "Not found.")
    async with tenant_session(factory, tenant_id, user_id) as s:
        row = (
            (
                await s.execute(
                    text(
                        "SELECT c.provider_code, c.provider_ref, c.status, i.id AS invoice_id, "
                        "i.amount, i.currency FROM app.checkouts c "
                        "JOIN app.invoices i ON i.id = c.invoice_id WHERE c.id = :c"
                    ),
                    {"c": checkout_id},
                )
            )
            .mappings()
            .first()
        )
    if row is None or row["provider_code"] != "mock_banking" or not row["provider_ref"]:
        raise PaymentError(404, "not_found", "Not found.")
    if row["status"] != "open":
        raise PaymentError(409, "checkout_not_open", "This checkout is closed.")
    mock = providers(settings)["mock_banking"]
    if not isinstance(mock, MockBankingProvider):
        raise PaymentError(404, "not_found", "Not found.")
    body, header = mock.sandbox_event(
        checkout_ref=str(row["provider_ref"]),
        tenant_id=tenant_id,
        invoice_id=row["invoice_id"],
        amount=Decimal(row["amount"]),
        currency=str(row["currency"]),
    )
    status, result = await handle_webhook(factory, settings, "mock_banking", header, body)
    if status >= 400 or result.get("status") != "processed":
        raise PaymentError(409, "sandbox_payment_failed", str(result.get("reason") or result))
    return result


# ----------------------------------------------------------------------------- webhooks
async def handle_webhook(
    factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    code: str,
    header: str | None,
    body: bytes,
) -> tuple[int, dict[str, Any]]:
    provider = providers(settings).get(code)
    if provider is None:
        return 404, {"status": "unknown_provider"}
    try:
        provider.verify(header, body)
        event = provider.parse(body)
    except ProviderUnavailableError:
        return 503, {"status": "not_configured"}
    except WebhookRejectedError as exc:
        async with tenant_session(factory, None, SYSTEM_USER_ID) as s:
            await record(
                s,
                "payment.webhook_rejected",
                actor_type=ActorType.SYSTEM,
                actor_id=SYSTEM_USER_ID,
                resource_type="payment_provider",
                resource_id=code,
                details={"reason": str(exc), "body_sha256": hashlib.sha256(body).hexdigest()},
            )
        return 400, {"status": "rejected", "reason": str(exc)}

    summary = {
        "provider_ref": event.provider_ref,
        "tenant_id": None if event.tenant_id is None else str(event.tenant_id),
        "invoice_id": None if event.invoice_id is None else str(event.invoice_id),
        "amount": None if event.amount is None else f"{event.amount:.2f}",
        "currency": event.currency,
        "occurred_at": event.occurred_at.isoformat(),
    }
    async with tenant_session(factory, None, SYSTEM_USER_ID) as s:
        stored = (
            (
                await s.execute(
                    text(
                        "INSERT INTO app.webhook_events (provider_code, event_id, event_type, "
                        "payload_sha256, summary) VALUES (:p, :e, :t, :h, CAST(:s AS jsonb)) "
                        "ON CONFLICT (provider_code, event_id) DO UPDATE "
                        "SET attempts = app.webhook_events.attempts + 1 "
                        "RETURNING id, status, attempts"
                    ),
                    {
                        "p": code,
                        "e": event.event_id,
                        "t": event.event_type,
                        "h": hashlib.sha256(body).hexdigest(),
                        "s": json.dumps(summary),
                    },
                )
            )
            .mappings()
            .one()
        )
    if stored["status"] in ("processed", "ignored"):
        return 200, {"status": "duplicate", "event_id": event.event_id}
    if not event.paid:
        await _finish(factory, stored["id"], "ignored", f"event type {event.event_type}")
        return 200, {"status": "ignored"}
    try:
        payment_id = await _record_payment(factory, settings, code, event)
    except PaymentError as exc:
        await _finish(factory, stored["id"], "exception", exc.detail)
        # A missing rate can be fixed and the provider retries; anything else needs a person.
        return (503 if exc.code == "fx_rate_missing" else 200), {
            "status": "exception",
            "reason": exc.detail,
        }
    await _finish(factory, stored["id"], "processed", None)
    return 200, {"status": "processed", "payment_id": str(payment_id)}


async def _finish(
    factory: async_sessionmaker[AsyncSession], event_row: uuid.UUID, status: str, reason: str | None
) -> None:
    async with tenant_session(factory, None, SYSTEM_USER_ID) as s:
        await s.execute(
            text(
                "UPDATE app.webhook_events SET status = :st, reason = :r, "
                "processed_at = clock_timestamp() WHERE id = :i"
            ),
            {"st": status, "r": reason, "i": event_row},
        )


async def _record_payment(
    factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    code: str,
    event: ProviderEvent,
) -> uuid.UUID:
    if event.tenant_id is None or event.invoice_id is None:
        raise PaymentError(200, "no_reference", "the event names no client or invoice")
    if event.amount is None or event.currency is None:
        raise PaymentError(200, "no_amount", "the event has no amount or currency")
    async with tenant_session(factory, event.tenant_id, SYSTEM_USER_ID) as s:
        inv = (
            (
                await s.execute(
                    text(
                        "SELECT id, status, amount, currency, task_id FROM app.invoices "
                        "WHERE id = :i"
                    ),
                    {"i": event.invoice_id},
                )
            )
            .mappings()
            .first()
        )
        if inv is None:
            raise PaymentError(200, "unknown_invoice", "the invoice does not exist")
        if inv["status"] == "paid":
            existing = (
                await s.execute(
                    text(
                        "SELECT id FROM app.payments WHERE provider_code = :p AND provider_ref = :r"
                    ),
                    {"p": code, "r": event.provider_ref},
                )
            ).scalar()
            if existing is not None:
                return uuid.UUID(str(existing))
            raise PaymentError(
                200, "already_paid", "the invoice was already paid; a refund needs a person"
            )
        if inv["status"] != "issued":
            raise PaymentError(200, "invoice_void", "the invoice is void; a refund needs a person")
        if Decimal(inv["amount"]) != event.amount or inv["currency"] != event.currency:
            raise PaymentError(
                200,
                "amount_mismatch",
                f"paid {event.amount} {event.currency}, invoice is {inv['amount']:.2f} "
                f"{inv['currency']}",
            )
        checkout = (
            await s.execute(
                text(
                    "SELECT id FROM app.checkouts WHERE provider_code = :p AND provider_ref = :r "
                    "AND invoice_id = :i"
                ),
                {"p": code, "r": event.provider_ref, "i": event.invoice_id},
            )
        ).scalar()
        if checkout is None:
            raise PaymentError(200, "unknown_checkout", "no checkout matches this event")
        day = event.occurred_at.astimezone(PKT).date()
        try:
            conv = await conversion_for(
                s, event.currency, day, production=settings.env == Environment.PROD
            )
        except FxMissingError as exc:
            raise PaymentError(503, "fx_rate_missing", str(exc)) from exc
        usd, pkr = conv.amounts(event.amount)
        payment_id = (
            await s.execute(
                text(
                    "INSERT INTO app.payments (tenant_id, invoice_id, checkout_id, provider_code, "
                    "provider_ref, event_id, amount, currency, fx_rate_usd, fx_rate_pkr, "
                    "fx_rate_date, fx_source, fx_rate_ids, amount_base, amount_pkr, received_at) "
                    "VALUES (:t, :i, :c, :p, :r, :e, :a, :cur, :ru, :rp, :rd, :fs, "
                    "CAST(:ids AS uuid[]), :ab, :ap, :at) RETURNING id"
                ),
                {
                    "t": event.tenant_id,
                    "i": event.invoice_id,
                    "c": checkout,
                    "p": code,
                    "r": event.provider_ref,
                    "e": event.event_id,
                    "a": event.amount,
                    "cur": event.currency,
                    "ru": conv.rate_usd,
                    "rp": conv.rate_pkr,
                    "rd": conv.rate_date,
                    "fs": conv.source,
                    "ids": [str(x) for x in conv.rate_ids],
                    "ab": usd,
                    "ap": pkr,
                    "at": event.occurred_at,
                },
            )
        ).scalar_one()
        await record(
            s,
            "payment.recorded",
            actor_type=ActorType.SYSTEM,
            actor_id=SYSTEM_USER_ID,
            tenant_id=event.tenant_id,
            resource_type="invoice",
            resource_id=event.invoice_id,
            details={
                "payment_id": str(payment_id),
                "amount": f"{event.amount:.2f}",
                "currency": event.currency,
                "amount_usd": f"{usd}",
                "amount_pkr": f"{pkr}",
                "fx_source": conv.source,
                "task_id": str(inv["task_id"]),
            },
        )
    return uuid.UUID(str(payment_id))


# ----------------------------------------------------------------------------- settlement
@dataclass(frozen=True)
class ReportLine:
    provider_ref: str
    amount: Decimal
    currency: str


def parse_report_csv(content: str) -> list[ReportLine]:
    """CSV with a header row: provider_ref, amount, currency (one line per settled payment)."""
    reader = csv.DictReader(io.StringIO(content))
    need = {"provider_ref", "amount", "currency"}
    if reader.fieldnames is None or not need <= {f.strip() for f in reader.fieldnames}:
        raise PaymentError(
            422, "bad_report", "the report needs columns provider_ref, amount, currency"
        )
    lines = []
    for n, row in enumerate(reader, start=2):
        try:
            amount = Decimal(row["amount"].strip())
        except (InvalidOperation, AttributeError) as exc:
            raise PaymentError(422, "bad_report", f"line {n}: bad amount") from exc
        lines.append(
            ReportLine(row["provider_ref"].strip(), amount, row["currency"].strip().upper())
        )
    return lines


def reconcile(
    report: list[ReportLine], payments: list[ReportLine]
) -> tuple[int, list[dict[str, str]]]:
    """Match by provider reference; every difference is an exception for a person to clear."""
    ours = {p.provider_ref: p for p in payments}
    theirs = {r.provider_ref: r for r in report}
    matched = 0
    exceptions: list[dict[str, str]] = []
    for ref, r in sorted(theirs.items()):
        p = ours.get(ref)
        if p is None:
            exceptions.append(
                {
                    "provider_ref": ref,
                    "kind": "missing_in_platform",
                    "detail": f"{r.amount} {r.currency} settled, no payment recorded",
                }
            )
        elif (p.amount, p.currency) != (r.amount, r.currency):
            exceptions.append(
                {
                    "provider_ref": ref,
                    "kind": "amount_mismatch",
                    "detail": f"recorded {p.amount} {p.currency}, settled {r.amount} {r.currency}",
                }
            )
        else:
            matched += 1
    for ref, p in sorted(ours.items()):
        if ref not in theirs:
            exceptions.append(
                {
                    "provider_ref": ref,
                    "kind": "missing_in_report",
                    "detail": f"{p.amount} {p.currency} recorded, not settled",
                }
            )
    return matched, exceptions


async def run_settlement(
    factory: async_sessionmaker[AsyncSession],
    provider_code: str,
    day: date,
    user_id: uuid.UUID,
    *,
    csv_report: str | None,
) -> dict[str, Any]:
    async with tenant_session(factory, None, user_id) as s:
        known = (
            await s.execute(
                text("SELECT 1 FROM app.payment_providers WHERE code = :p"), {"p": provider_code}
            )
        ).first()
        if known is None:
            raise PaymentError(404, "not_found", "Not found.")
        if csv_report is not None:
            report = parse_report_csv(csv_report)
            source, raw = "upload", csv_report.encode()
        elif provider_code == "mock_banking":
            # [MOCK] The mock provider's own record of what it confirmed that day.
            rows = (
                (
                    await s.execute(
                        text(
                            "SELECT summary FROM app.webhook_events WHERE provider_code = :p "
                            "AND status = 'processed' "
                            "AND (received_at AT TIME ZONE 'Asia/Karachi')::date = :d"
                        ),
                        {"p": provider_code, "d": day},
                    )
                )
                .scalars()
                .all()
            )
            report = [
                ReportLine(str(r["provider_ref"]), Decimal(str(r["amount"])), str(r["currency"]))
                for r in rows
            ]
            source = "mock"
            raw = json.dumps(sorted(r["provider_ref"] for r in rows)).encode()
        else:
            raise PaymentError(
                422,
                "report_required",
                "Upload the provider's settlement report for this day (CSV).",
            )
        recorded = (
            (
                await s.execute(
                    text("SELECT * FROM app.payments_for_settlement(:p, :d)"),
                    {"p": provider_code, "d": day},
                )
            )
            .mappings()
            .all()
        )
        payments = [
            ReportLine(
                str(r["provider_ref"]),
                Decimal(r["amount"]).quantize(Decimal("0.01")),
                str(r["currency"]),
            )
            for r in recorded
        ]
        report = [
            ReportLine(r.provider_ref, r.amount.quantize(Decimal("0.01")), r.currency)
            for r in report
        ]
        matched, exceptions = reconcile(report, payments)
        run_id = (
            (
                await s.execute(
                    text(
                        "INSERT INTO app.settlement_runs (provider_code, settlement_date, "
                        "report_source, report_sha256, matched, exceptions, status, run_by) "
                        "VALUES (:p, :d, :src, :h, :m, CAST(:x AS jsonb), :st, :u) "
                        "RETURNING id, run_at"
                    ),
                    {
                        "p": provider_code,
                        "d": day,
                        "src": source,
                        "h": hashlib.sha256(raw).hexdigest(),
                        "m": matched,
                        "x": json.dumps(exceptions),
                        "st": "clean" if not exceptions else "exceptions",
                        "u": user_id,
                    },
                )
            )
            .mappings()
            .one()
        )
        await record(
            s,
            "payment.settlement_reconciled",
            actor_id=user_id,
            resource_type="settlement_run",
            resource_id=run_id["id"],
            details={
                "provider": provider_code,
                "date": day.isoformat(),
                "matched": matched,
                "exceptions": len(exceptions),
            },
        )
    return {
        "id": str(run_id["id"]),
        "provider_code": provider_code,
        "settlement_date": day.isoformat(),
        "report_source": source,
        "matched": matched,
        "exceptions": exceptions,
        "status": "clean" if not exceptions else "exceptions",
        "run_at": run_id["run_at"].isoformat(),
    }


def today_pkt() -> date:
    return datetime.now(UTC).astimezone(PKT).date()

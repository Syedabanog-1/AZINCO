"""[MOCK] Take one synthetic client to an open invoice and wait for its [SANDBOX] card payment.

Used by setup/demo-stripe-payment.ps1 to close GAP-PAY-05 without typing a whole onboarding.
Everything goes through the running API, in the normal order and with its normal checks:
registration, KYC, PEP, sanctions screening, risk, acceptance, engagement letter, task, quote,
invoice, Stripe Checkout in test mode. Nothing is marked paid here: only Stripe's signed webhook
does that.

* refuses to run unless AZINCO_ENV is ``local`` or ``ci``;
* the client, reviewer and administrator are invented, and the client's name starts with [MOCK];
* one thing has no API yet and is written as the runtime role, as ``seed_workspace`` does: the
  reviewer's membership. The administrator's role is granted between the two stages by
  setup/grant-local-admin.ps1.

Stages:  ``prepare`` registers the three accounts;  ``pay`` does the rest.
Environment: DEMO_RUN (letters and digits) and DEMO_PASSWORD (random, made by the script).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
import time
import uuid
from datetime import UTC, date, datetime, timedelta
from http.cookies import SimpleCookie
from typing import Any

import httpx
import pyotp
from sqlalchemy import text

from azinco_api.core.config import Environment, get_settings
from azinco_api.db.session import create_engine, create_session_factory
from azinco_api.db.tenancy import tenant_session

API = os.environ.get("DEMO_API_URL", "http://api:8000")
MAIL = os.environ.get("DEMO_MAIL_URL", "http://mailpit:8025")
ROLES = ("client", "reviewer", "admin")
PERSON = "Zarmeen Qoravani"  # invented
NOTE = "[MOCK] Synthetic client for the sandbox payment test."
LISTS_MISSING = 3


class DemoError(RuntimeError):
    """A step did not go through; the message says which one."""


class Browser:
    """One signed-in person: keeps the session and CSRF cookies."""

    def __init__(self) -> None:
        self._http = httpx.Client(base_url=API, timeout=90)
        self._cookies: dict[str, str] = {}

    def call(self, method: str, path: str, body: Any = None) -> Any:
        headers = {"Cookie": "; ".join(f"{k}={v}" for k, v in self._cookies.items())}
        if "azinco_csrf" in self._cookies:
            headers["X-CSRF-Token"] = self._cookies["azinco_csrf"]
        r = self._http.request(method, f"/api/v1{path}", json=body, headers=headers)
        for raw in r.headers.get_list("set-cookie"):
            for name, morsel in SimpleCookie(raw).items():
                self._cookies[name] = morsel.value
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", "")
            except ValueError:
                detail = ""
            raise DemoError(
                f"{method} {re.sub(r'[0-9a-f-]{36}', '*', path)}: {r.status_code} {detail}"
            )
        return r.json() if r.content else None

    def get(self, path: str) -> Any:
        return self.call("GET", path)

    def post(self, path: str, body: Any = None) -> Any:
        return self.call("POST", path, {} if body is None else body)

    def put(self, path: str, body: Any) -> Any:
        return self.call("PUT", path, body)


def say(message: str) -> None:
    print(message, flush=True)


def address(role: str, run: str) -> str:
    return f"demo-{role}-{run}@example.com"


def mail_token(email: str) -> str:
    """The confirmation token from the [MOCK] inbox."""
    for _ in range(30):
        found = httpx.get(f"{MAIL}/api/v1/search", params={"query": f'to:"{email}"'}, timeout=20)
        messages = found.json().get("messages") or []
        if messages:
            mail = httpx.get(f"{MAIL}/api/v1/message/{messages[0]['ID']}", timeout=20).json()
            match = re.search(r"token=([A-Za-z0-9_\-]+)", mail.get("Text", ""))
            if match:
                return match.group(1)
        time.sleep(1)
    raise DemoError("the confirmation e-mail did not reach the local inbox")


def login(b: Browser, role: str, run: str, password: str) -> None:
    b.post("/auth/login", {"email": address(role, run), "password": password, "code": None})


def switch_on_mfa(b: Browser) -> None:
    secret = b.post("/auth/mfa/setup")["secret"]
    b.post("/auth/mfa/confirm", {"code": pyotp.TOTP(secret).now()})


async def lists_ready() -> bool:
    engine = create_engine(get_settings())
    try:
        async with tenant_session(create_session_factory(engine), None, None) as s:
            n = await s.scalar(
                text(
                    "SELECT count(DISTINCT source) FROM app.sanctions_list_imports "
                    "WHERE status = 'active'"
                )
            )
    finally:
        await engine.dispose()
    return int(n or 0) >= 2


async def add_reviewer(tenant_id: str, email: str) -> None:
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        async with tenant_session(factory, None) as s:
            user_id = await s.scalar(text("SELECT id FROM app.auth_find_user(:e)"), {"e": email})
        async with tenant_session(factory, uuid.UUID(tenant_id), user_id) as s:
            await s.execute(
                text(
                    "INSERT INTO app.tenant_memberships (tenant_id, user_id, role) "
                    "VALUES (:t, :u, 'reviewer')"
                ),
                {"t": uuid.UUID(tenant_id), "u": user_id},
            )
    finally:
        await engine.dispose()


def prepare(run: str, password: str) -> int:
    for role in ROLES:
        b = Browser()
        email = address(role, run)
        body = {"email": email, "password": password, "display_name": f"[MOCK] Demo {role}"}
        b.post("/auth/register", body)
        b.post("/auth/verify-email", {"token": mail_token(email)})
    say("PASS  [MOCK] client, reviewer and administrator accounts registered")
    if not asyncio.run(lists_ready()):
        say("NOTE  the sanctions lists are not imported yet")
        return LISTS_MISSING
    return 0


def accepted_client(client: Browser, rev: Browser, admin: Browser, run: str, pw: str) -> str:
    login(client, "client", run, pw)
    tenant_id = str(
        client.post(
            "/onboarding/start",
            {
                "name": f"[MOCK] Demo Payment Client {run}",
                "home_jurisdiction": "PK",
                "base_currency": "PKR",
            },
        )["tenant_id"]
    )
    login(client, "client", run, pw)
    client.post(
        "/onboarding/profile",
        {
            "tenant_id": tenant_id,
            "business_type": "factory",
            "entity_type": "private_limited",
            "sales_tax_registered": False,
        },
    )
    t = f"/tenants/{tenant_id}"
    party = client.post(
        f"{t}/kyc/parties",
        {
            "full_name": PERSON,
            "roles": ["director", "shareholder", "authorised_signatory"],
            "ownership_percent": "100",
            "nationality": "PK",
        },
    )
    client.post(f"{t}/kyc/checklist")
    say("PASS  client profile and KYC checklist")

    asyncio.run(add_reviewer(tenant_id, address("reviewer", run)))
    login(rev, "reviewer", run, pw)
    switch_on_mfa(rev)
    login(admin, "admin", run, pw)
    switch_on_mfa(admin)
    licence = rev.post(
        "/me/reviewer-licences",
        {
            "professional_body": "[MOCK] Synthetic Institute of Accountants",
            "licence_number": f"MOCK-{run}",
            "jurisdiction": "PK",
            "valid_from": "2020-01-01",
            "valid_until": "2099-12-31",
        },
    )
    admin.post(f"/platform/reviewer-licences/{licence['id']}/verify", {"note": NOTE})

    for item in rev.get(f"{t}/kyc/checklist")["checklist"]["items"]:
        if item["requirement_state"] == "required" and item["status"] == "missing":
            rev.post(
                f"{t}/kyc/checklist/items/{item['id']}/decision",
                {"decision": "accept_alternative", "note": NOTE},
            )
    client.put(f"{t}/kyc/pep/{party['id']}/declaration", {"category": "none"})
    rev.put(f"{t}/kyc/pep/{party['id']}/determination", {"category": "none", "note": NOTE})
    screening = rev.post(f"{t}/sanctions/screenings")
    if screening["run"]["open_matches"]:
        raise DemoError("the invented name resembles a listed one; a person must decide")
    risk = rev.post(
        f"{t}/risk/assessments",
        {
            "answers": {
                "jurisdiction": "standard",
                "business_nature": "standard",
                "transactions_source_of_funds": "explained",
                "pep_adverse_media": "none",
                "delivery_channel": "direct",
            },
            "flags": [],
            "rationale": NOTE,
        },
    )
    rev.post(f"{t}/risk/assessments/{risk['id']}/confirm")
    rev.post(
        f"{t}/acceptance/decisions",
        {"decision": "accepted", "conflict_check": "no_conflict", "reason": NOTE},
    )
    say("PASS  KYC, PEP, sanctions screening, risk and acceptance ([MOCK] reviewer)")
    return tenant_id


def open_invoice(client: Browser, admin: Browser, tenant_id: str) -> tuple[str, dict[str, Any]]:
    """Engagement letter, task and quote: returns the task id and the advance invoice."""
    t, p = f"/tenants/{tenant_id}", f"/platform/clients/{tenant_id}"
    today = datetime.now(UTC).date()
    start = date(today.year, today.month, 1)
    offer = admin.post(
        f"{p}/engagements",
        {
            "services": ["bookkeeping", "bank_reconciliation"],
            "period_start": start.isoformat(),
            "period_end": (start + timedelta(days=364)).isoformat(),
            "delivery_mode": "mode_b",
            "payment_model": "advance_balance",
            "fee_currency": "USD",
            "advance_percent": "50",
        },
    )
    client.post(
        f"{t}/engagement/{offer['id']}/accept",
        {
            "signer_name": PERSON,
            "signer_title": "Director",
            "letter_sha256": offer["letter_sha256"],
            "agree_terms": True,
            "consent_ai": True,
        },
    )
    task_id = str(
        client.post(
            f"{t}/tasks",
            {
                "title": "[MOCK] Sandbox payment test",
                "services": ["bookkeeping", "bank_reconciliation"],
                "period_start": start.isoformat(),
                "period_end": (start + timedelta(days=27)).isoformat(),
            },
        )["task"]["id"]
    )
    quote = admin.post(
        f"{p}/tasks/{task_id}/quotes",
        {
            "pricing_model": "per_document",
            "lines": [{"description": "[MOCK] Documents", "quantity": "10", "unit_price": "10"}],
            "factors": {"document_count": 10, "bank_accounts": 1},
            "includes": NOTE,
            "requote_triggers": NOTE,
            "valid_until": (today + timedelta(days=30)).isoformat(),
        },
    )["quotes"][0]
    client.post(
        f"{t}/tasks/{task_id}/quotes/{quote['id']}/accept", {"quote_sha256": quote["quote_sha256"]}
    )
    invoices: list[dict[str, Any]] = client.get(f"{t}/invoices")["invoices"]
    say(f"PASS  invoice {invoices[0]['number']}: {invoices[0]['currency']} {invoices[0]['amount']}")
    return task_id, invoices[0]


def pay(run: str, password: str, minutes: int) -> int:
    client, rev, admin = Browser(), Browser(), Browser()
    tenant_id = accepted_client(client, rev, admin, run, password)
    task_id, invoice = open_invoice(client, admin, tenant_id)
    t = f"/tenants/{tenant_id}"
    checkout = client.post(f"{t}/invoices/{invoice['id']}/checkout", {"method": "card"})
    say(f"PAYLINK {checkout['redirect_url']}")
    deadline = time.monotonic() + minutes * 60
    while time.monotonic() < deadline:
        time.sleep(5)
        now = next(i for i in client.get(f"{t}/invoices")["invoices"] if i["id"] == invoice["id"])
        if now["status"] == "paid":
            state = client.get(f"{t}/tasks/{task_id}")["task"]["state_label"]
            say(f"PASS  invoice {now['number']} is Paid with: {now['paid_with']}")
            say(f"PASS  the task moved to: {state}")
            return 0
    say(f"FAIL  invoice {invoice['number']} is still {invoice['status']} after {minutes} minutes")
    return 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="[MOCK] client and a [SANDBOX] card payment.")
    p.add_argument("stage", choices=("prepare", "pay"))
    p.add_argument("--minutes", type=int, default=20)
    args = p.parse_args(argv)
    if get_settings().env not in {Environment.LOCAL, Environment.CI}:
        print("REFUSED: local/ci only.", file=sys.stderr)
        return 2
    run, password = os.environ.get("DEMO_RUN", ""), os.environ.get("DEMO_PASSWORD", "")
    if not re.fullmatch(r"[a-z0-9]{6,20}", run) or len(password) < 16:
        print("REFUSED: run setup/demo-stripe-payment.ps1.", file=sys.stderr)
        return 2
    try:
        return (
            prepare(run, password) if args.stage == "prepare" else pay(run, password, args.minutes)
        )
    except (DemoError, httpx.HTTPError) as exc:
        say(f"FAIL  {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())

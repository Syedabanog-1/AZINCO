"""Provider-agnostic payment adapter (Base Standard §5.2; PI §3; ADR-0011, ADR-0027).

Every provider implements the same interface: start a checkout for an invoice, verify a webhook's
signature, and turn the webhook into a `ProviderEvent`. Client screens see only the display group:
"Banking Channels" (domestic) or "Card" (processed by Stripe, DEC-14). Provider codes and names
stay in back-office data.

* `mock_banking` [MOCK]: stands in for the domestic Banking Channels until a provider and its
  sandbox are chosen (GAP-PAY-05). Its webhooks are signed exactly like Stripe's (HMAC-SHA256 of
  "timestamp.body") with AZINCO_PAYMENTS_MOCK_SECRET.
* `stripe` [SANDBOX]: Stripe Checkout in test mode (test keys only). It is used only when
  STRIPE_SECRET_KEY and STRIPE_WEBHOOK_SECRET are set; this code has not yet been run against a
  real Stripe test account (GAP-PAY-05).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

import httpx

from azinco_api.core.config import Settings
from azinco_api.core.logging import get_logger

log = get_logger("azinco.payments")

SIGNATURE_TOLERANCE_SECONDS = 300
CARD_CURRENCIES = frozenset({"USD", "GBP", "EUR", "PKR"})  # two-decimal currencies only
DISPLAY = {
    "banking_channels": "Banking Channels",
    "card": "Card (processed by Stripe)",
}


class WebhookRejectedError(ValueError):
    """The webhook is not authentic or cannot be read."""


class ProviderUnavailableError(RuntimeError):
    """The provider is not configured, cannot be reached or refused the request.

    The message is safe for clients. `reason` is the provider's own explanation: for logs and the
    set-up check only, never for a client screen.
    """

    def __init__(self, message: str, reason: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class CheckoutRequest:
    checkout_id: uuid.UUID
    tenant_id: uuid.UUID
    invoice_id: uuid.UUID
    invoice_number: str
    amount: Decimal
    currency: str
    success_url: str
    cancel_url: str


@dataclass(frozen=True)
class CheckoutStarted:
    provider_ref: str
    redirect_url: str | None
    instructions: str


@dataclass(frozen=True)
class ProviderEvent:
    event_id: str
    event_type: str
    paid: bool
    provider_ref: str  # the checkout / session reference
    tenant_id: uuid.UUID | None
    invoice_id: uuid.UUID | None
    amount: Decimal | None
    currency: str | None
    occurred_at: datetime


class PaymentProvider(Protocol):
    code: str
    signature_header: str

    def configured(self) -> bool: ...

    async def start(self, req: CheckoutRequest) -> CheckoutStarted: ...

    def verify(self, header: str | None, body: bytes, now: float | None = None) -> None: ...

    def parse(self, body: bytes) -> ProviderEvent: ...


# ----------------------------------------------------------------------------- signatures
def sign(secret: str, timestamp: int, body: bytes) -> str:
    """Hex HMAC-SHA256 of "timestamp." + body (the scheme Stripe documents for webhooks)."""
    return hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()


def signature_header(secret: str, body: bytes, timestamp: int | None = None) -> str:
    ts = int(time.time()) if timestamp is None else timestamp
    return f"t={ts},v1={sign(secret, ts, body)}"


def verify_signature(
    header: str | None, body: bytes, secret: str, *, now: float | None = None
) -> None:
    if not header:
        raise WebhookRejectedError("missing signature")
    timestamp: int | None = None
    candidates: list[str] = []
    for part in header.split(","):
        key, _, value = part.strip().partition("=")
        if key == "t" and value.isdigit():
            timestamp = int(value)
        elif key == "v1" and value:
            candidates.append(value)
    if timestamp is None or not candidates:
        raise WebhookRejectedError("malformed signature")
    current = time.time() if now is None else now
    if abs(current - timestamp) > SIGNATURE_TOLERANCE_SECONDS:
        raise WebhookRejectedError("signature timestamp outside the tolerance")
    expected = sign(secret, timestamp, body)
    if not any(hmac.compare_digest(expected, c) for c in candidates):
        raise WebhookRejectedError("signature does not match")


def _json(body: bytes) -> dict[str, Any]:
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise WebhookRejectedError("body is not JSON") from exc
    if not isinstance(data, dict):
        raise WebhookRejectedError("body is not a JSON object")
    return data


def _uuid(value: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


# ----------------------------------------------------------------------------- mock
class MockBankingProvider:
    """[MOCK] Banking Channels. No money moves; a sandbox action sends the signed webhook."""

    code = "mock_banking"
    signature_header = "x-azinco-signature"

    def __init__(self, settings: Settings) -> None:
        self._secret = settings.payments_mock_secret

    def configured(self) -> bool:
        return self._secret is not None

    def secret(self) -> str:
        if self._secret is None:
            raise ProviderUnavailableError("Banking Channels are not configured")
        return self._secret.get_secret_value()

    async def start(self, req: CheckoutRequest) -> CheckoutStarted:
        self.secret()
        return CheckoutStarted(
            provider_ref=f"mockpay_{uuid.uuid4().hex}",
            redirect_url=None,
            instructions=(
                "[SANDBOX] No real Banking Channels provider is connected yet. Use "
                "'Complete sandbox payment' to simulate the provider's confirmation."
            ),
        )

    def verify(self, header: str | None, body: bytes, now: float | None = None) -> None:
        verify_signature(header, body, self.secret(), now=now)

    def parse(self, body: bytes) -> ProviderEvent:
        data = _json(body)
        obj = data.get("data") or {}
        if not isinstance(obj, dict) or not data.get("id"):
            raise WebhookRejectedError("event without id or data")
        amount: Decimal | None
        try:
            amount = Decimal(str(obj["amount"])) if "amount" in obj else None
        except InvalidOperation as exc:
            raise WebhookRejectedError("bad amount") from exc
        return ProviderEvent(
            event_id=str(data["id"]),
            event_type=str(data.get("type", "")),
            paid=data.get("type") == "payment.succeeded",
            provider_ref=str(obj.get("checkout_ref", "")),
            tenant_id=_uuid(obj.get("tenant_id")),
            invoice_id=_uuid(obj.get("invoice_id")),
            amount=amount,
            currency=str(obj["currency"]).upper() if obj.get("currency") else None,
            occurred_at=datetime.fromtimestamp(int(data.get("created", time.time())), UTC),
        )

    def sandbox_event(
        self,
        *,
        checkout_ref: str,
        tenant_id: uuid.UUID,
        invoice_id: uuid.UUID,
        amount: Decimal,
        currency: str,
    ) -> tuple[bytes, str]:
        """[SANDBOX] What the provider would send when the client pays: body and signature."""
        body = json.dumps(
            {
                "id": f"mockevt_{uuid.uuid4().hex}",
                "type": "payment.succeeded",
                "created": int(time.time()),
                "data": {
                    "checkout_ref": checkout_ref,
                    "tenant_id": str(tenant_id),
                    "invoice_id": str(invoice_id),
                    "amount": f"{amount:.2f}",
                    "currency": currency,
                },
            },
            separators=(",", ":"),
        ).encode()
        return body, signature_header(self.secret(), body)


# ----------------------------------------------------------------------------- stripe
def _stripe_reason(response: httpx.Response) -> str | None:
    """Stripe's own error message, if the body has one."""
    try:
        message = response.json()["error"]["message"]
    except (ValueError, KeyError, TypeError):
        return None
    return str(message)[:500]


class StripeProvider:
    """[SANDBOX] Card payments through Stripe Checkout, test mode only (DEC-14)."""

    code = "stripe"
    signature_header = "stripe-signature"

    def __init__(self, settings: Settings) -> None:
        self._key = settings.stripe_secret_key
        self._webhook_secret = settings.stripe_webhook_secret
        self._api = settings.stripe_api_url.rstrip("/")

    def configured(self) -> bool:
        return self._key is not None and self._webhook_secret is not None

    async def start(self, req: CheckoutRequest) -> CheckoutStarted:
        if self._key is None:
            raise ProviderUnavailableError("Card payments are not configured")
        if req.currency not in CARD_CURRENCIES:
            raise ProviderUnavailableError(f"Card payments are not available in {req.currency}")
        minor = int((req.amount * 100).to_integral_value())
        form = {
            "mode": "payment",
            "success_url": req.success_url,
            "cancel_url": req.cancel_url,
            "client_reference_id": str(req.checkout_id),
            # New Stripe accounts enable Managed Payments by default, which requires a product tax_code.
            "managed_payments[enabled]": "false",
            "line_items[0][quantity]": "1",
            "line_items[0][price_data][currency]": req.currency.lower(),
            "line_items[0][price_data][unit_amount]": str(minor),
            "line_items[0][price_data][product_data][name]": f"AZINCO invoice {req.invoice_number}",
            "metadata[tenant_id]": str(req.tenant_id),
            "metadata[invoice_id]": str(req.invoice_id),
            "metadata[checkout_id]": str(req.checkout_id),
        }
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                r = await client.post(
                    f"{self._api}/v1/checkout/sessions",
                    data=form,
                    headers={
                        "Authorization": f"Bearer {self._key.get_secret_value()}",
                        "Idempotency-Key": f"checkout-{req.checkout_id}",
                    },
                )
        except httpx.HTTPError as exc:
            raise ProviderUnavailableError("the card provider could not be reached") from exc
        if r.status_code >= 400:
            reason = _stripe_reason(r)
            log.warning("payment.provider_refused", http_status=r.status_code, reason=reason)
            raise ProviderUnavailableError(
                f"the card provider refused the checkout ({r.status_code})", reason
            )
        session = r.json()
        url = session.get("url")
        if not isinstance(url, str) or not url.startswith("https://"):
            raise ProviderUnavailableError("the card provider returned no checkout address")
        return CheckoutStarted(
            provider_ref=str(session["id"]),
            redirect_url=url,
            instructions="You will pay on the card provider's secure page.",
        )

    def verify(self, header: str | None, body: bytes, now: float | None = None) -> None:
        if self._webhook_secret is None:
            raise ProviderUnavailableError("Card payments are not configured")
        verify_signature(header, body, self._webhook_secret.get_secret_value(), now=now)

    def parse(self, body: bytes) -> ProviderEvent:
        data = _json(body)
        obj = (data.get("data") or {}).get("object") or {}
        if not isinstance(obj, dict) or not data.get("id"):
            raise WebhookRejectedError("event without id or object")
        etype = str(data.get("type", ""))
        meta = obj.get("metadata") or {}
        currency = str(obj.get("currency", "")).upper() or None
        amount = None
        if isinstance(obj.get("amount_total"), int) and currency in CARD_CURRENCIES:
            amount = Decimal(obj["amount_total"]) / 100
        return ProviderEvent(
            event_id=str(data["id"]),
            event_type=etype,
            paid=etype == "checkout.session.completed" and obj.get("payment_status") == "paid",
            provider_ref=str(obj.get("id", "")),
            tenant_id=_uuid(meta.get("tenant_id")),
            invoice_id=_uuid(meta.get("invoice_id")),
            amount=amount,
            currency=currency,
            occurred_at=datetime.fromtimestamp(int(data.get("created", time.time())), UTC),
        )


def providers(settings: Settings) -> dict[str, PaymentProvider]:
    return {"mock_banking": MockBankingProvider(settings), "stripe": StripeProvider(settings)}

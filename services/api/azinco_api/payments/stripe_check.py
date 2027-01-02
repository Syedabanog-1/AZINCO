"""[SANDBOX] Check the Stripe test-mode set-up: `python -m azinco_api.payments.stripe_check`.

Creates one unpaid USD 1.00 Checkout session in the test account (it expires by itself) and looks
for a stored USD rate, which a payment needs (ADR-0009). It records nothing in AZINCO and never
prints a key.
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from decimal import Decimal

from azinco_api.core.config import Environment, Settings, get_settings
from azinco_api.db.session import create_engine, create_session_factory
from azinco_api.db.tenancy import tenant_session
from azinco_api.fx.rates import FxMissingError, conversion_for
from azinco_api.payments.providers import (
    CheckoutRequest,
    ProviderUnavailableError,
    StripeProvider,
)
from azinco_api.payments.service import today_pkt


async def check_checkout(settings: Settings) -> bool:
    stripe = StripeProvider(settings)
    if not stripe.configured():
        print("FAIL  STRIPE_SECRET_KEY or STRIPE_WEBHOOK_SECRET is not set")
        return False
    web = settings.public_web_url.rstrip("/")
    req = CheckoutRequest(
        checkout_id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        invoice_id=uuid.uuid4(),
        invoice_number="SETUP-CHECK",
        amount=Decimal("1.00"),
        currency="USD",
        success_url=f"{web}/",
        cancel_url=f"{web}/",
    )
    try:
        started = await stripe.start(req)
    except ProviderUnavailableError as exc:
        print(f"FAIL  Stripe checkout: {exc}")
        if exc.reason:
            print(f"      Stripe says: {exc.reason}")
        return False
    if not started.provider_ref.startswith("cs_test_"):
        print("FAIL  Stripe did not return a test-mode session")
        return False
    print("PASS  Stripe accepted the key and created a test-mode checkout session")
    return True


async def check_rate(settings: Settings) -> bool:
    engine = create_engine(settings)
    try:
        async with tenant_session(create_session_factory(engine), None, None) as s:
            conv = await conversion_for(s, "USD", today_pkt(), production=False)
    except FxMissingError as exc:
        print(f"FAIL  {exc}; store one with python -m azinco_api.fx.sandbox")
        return False
    finally:
        await engine.dispose()
    print(f"PASS  USD rate found ({conv.source}, {conv.rate_date})")
    return True


async def run() -> int:
    settings = get_settings()
    if settings.env == Environment.PROD:
        raise SystemExit("this check is refused in production")
    checkout_ok = await check_checkout(settings)
    rate_ok = await check_rate(settings)
    return 0 if checkout_ok and rate_ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))

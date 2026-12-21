"""FX conversion for a payment (Base Standard §5.1; ADR-0009).

Rates are stored as PKR per unit of a currency for a day (SBP M2M READY). For a payment in
currency X on day D this module takes, for X and for USD, the latest stored rate dated on or before
D (the record keeps the rate's own date) and computes in code:

* rate to PKR  = PKR per X                      (1 for PKR)
* rate to USD  = PKR per X / PKR per USD        (1 for USD) - a cross rate, never typed in

both rounded half-up to 10 decimal places. In production only `SBP-M2M` rates are used; rates
from the sandbox seeder (`SANDBOX`) are accepted elsewhere and are marked as such on the payment.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

RATE_PLACES = Decimal("0.0000000001")
AMOUNT_PLACES = Decimal("0.0001")


class FxMissingError(LookupError):
    """No usable rate is stored for the currency on or before the day."""


@dataclass(frozen=True)
class Conversion:
    currency: str
    rate_usd: Decimal
    rate_pkr: Decimal
    rate_date: date | None
    source: str
    rate_ids: list[uuid.UUID] = field(default_factory=list)

    def amounts(self, amount: Decimal) -> tuple[Decimal, Decimal]:
        """(USD amount, PKR amount), each round_half_up(amount x rate, 4)."""
        return (
            (amount * self.rate_usd).quantize(AMOUNT_PLACES, rounding=ROUND_HALF_UP),
            (amount * self.rate_pkr).quantize(AMOUNT_PLACES, rounding=ROUND_HALF_UP),
        )


def cross(pkr_per_x: Decimal, pkr_per_usd: Decimal) -> Decimal:
    return (pkr_per_x / pkr_per_usd).quantize(RATE_PLACES, rounding=ROUND_HALF_UP)


async def _pkr_per(
    s: AsyncSession, currency: str, day: date, *, production: bool
) -> tuple[Decimal, uuid.UUID | None, date | None, str]:
    if currency == "PKR":
        return Decimal(1), None, None, "identity"
    row = (
        (
            await s.execute(
                text(
                    "SELECT id, pkr_per_unit, rate_date, source FROM app.fx_rates "
                    "WHERE currency = :c AND rate_date <= :d "
                    "AND (source = 'SBP-M2M' OR NOT :prod) "
                    "ORDER BY rate_date DESC, (source = 'SBP-M2M') DESC LIMIT 1"
                ),
                {"c": currency, "d": day, "prod": production},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise FxMissingError(f"no {currency}/PKR rate on or before {day}")
    return Decimal(row["pkr_per_unit"]), row["id"], row["rate_date"], str(row["source"])


async def conversion_for(
    s: AsyncSession, currency: str, day: date, *, production: bool
) -> Conversion:
    pkr_x, id_x, date_x, src_x = await _pkr_per(s, currency, day, production=production)
    pkr_usd, id_usd, date_usd, src_usd = await _pkr_per(s, "USD", day, production=production)
    rate_usd = Decimal(1) if currency == "USD" else cross(pkr_x, pkr_usd)
    sources = {x for x in (src_x, src_usd) if x != "identity"}
    dates = [d for d in (date_x, date_usd) if d is not None]
    return Conversion(
        currency=currency,
        rate_usd=rate_usd,
        rate_pkr=pkr_x.quantize(RATE_PLACES, rounding=ROUND_HALF_UP),
        rate_date=min(dates) if dates else None,
        source="SANDBOX" if "SANDBOX" in sources else "SBP-M2M",
        rate_ids=[i for i in (id_x, id_usd) if i is not None],
    )

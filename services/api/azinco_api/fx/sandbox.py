"""[SANDBOX] Store synthetic PKR rates so payments can be tried before the SBP importer exists.

    python -m azinco_api.fx.sandbox --date 2026-12-20 --rate USD=280.50 --rate GBP=355.25

The values are whatever the operator passes (no defaults, nothing invented here); every row is
stored with source SANDBOX and is refused in production. A rate already stored for a day is kept
(rates are never changed once captured). Real rates come from the SBP M2M sheet
(ADR-0009) through the importer that replaces this (GAP-ACC-04 parser).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy import text

from azinco_api.core.config import Environment, get_settings
from azinco_api.db.session import create_engine, create_session_factory
from azinco_api.db.tenancy import tenant_session


def parse_rate(value: str) -> tuple[str, Decimal]:
    code, _, raw = value.partition("=")
    code = code.strip().upper()
    if len(code) != 3 or not code.isalpha() or code == "PKR":
        raise argparse.ArgumentTypeError(f"bad currency in {value!r}")
    try:
        rate = Decimal(raw.strip())
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError(f"bad rate in {value!r}") from exc
    if rate <= 0:
        raise argparse.ArgumentTypeError("rates are above zero")
    return code, rate


async def store(day: date, rates: list[tuple[str, Decimal]]) -> int:
    settings = get_settings()
    if settings.env == Environment.PROD:
        raise SystemExit("sandbox rates are refused in production")
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    try:
        async with tenant_session(factory, None, None) as s:
            for code, rate in rates:
                await s.execute(
                    text(
                        "INSERT INTO app.fx_rates (rate_date, currency, pkr_per_unit, source) "
                        "VALUES (:d, :c, :r, 'SANDBOX') "
                        "ON CONFLICT (rate_date, currency, source) DO NOTHING"
                    ),
                    {"d": day, "c": code, "r": rate},
                )
    finally:
        await engine.dispose()
    return len(rates)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--date", type=date.fromisoformat, required=True)
    parser.add_argument("--rate", type=parse_rate, action="append", required=True)
    args = parser.parse_args(argv)
    if not any(code == "USD" for code, _ in args.rate):
        parser.error("include USD: every conversion to the platform base currency needs it")
    n = asyncio.run(store(args.date, args.rate))
    print(f"SANDBOX rates stored for {args.date}: {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

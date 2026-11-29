# ADR-0009: Money and FX — Decimal everywhere, NUMERIC(20,4), platform base currency USD

| Field | Value |
|---|---|
| Status | Accepted (implemented Steps 0.5, 0.9) |
| Date | 2026-11-18 |
| Base Standard | §5.1 (record FX at payment; report in client and platform base currency), §8.1 (code calculates) |
| Owner decision | DEC-12 (updated 2026-11-28): platform base **USD**; reporting USD **and** PKR (was PKR base, 2026-11-17) |

## Decision
* Python `Decimal` (`azinco_common.money.Money`) and PostgreSQL `NUMERIC(20,4)`; FX rates
  `NUMERIC(20,10)`; currency `CHAR(3)` ISO 4217. Floats are rejected at every boundary (API,
  ledger, rule packs); JSON money is a string.
* Base-currency amount = `round_half_up(amount × rate, 4)`, computed by the service, never sent
  by a caller; the database checks the same formula; a property test proves code = database.
* Functional-currency lines use rate 1. Journals balance in base currency; single-currency
  journals also balance in transaction currency.
* Two different "base" ideas, kept apart on purpose:
  * **Entity functional currency** — the currency a client's books are kept in (per entity;
    e.g. PKR for a Pakistani company, GBP for a UK company). Journals balance in this currency.
    Database default is still PKR for Pakistani entities; onboarding must set it explicitly
    from the entity's jurisdiction (Phase 1, [Recommended]).
  * **Platform base currency** — **USD** (DEC-12, 2026-11-28). Used for platform-level
    reporting, billing analytics and cross-client totals (BS §5.1). Amounts are converted from
    the functional/transaction currency at the FX rate stored with the transaction or payment.
* Reporting currencies: USD (base), PKR.

## Open
FX rate source per currency (GAP-ACC-04) and display rounding per currency — Reviewer + Admin.

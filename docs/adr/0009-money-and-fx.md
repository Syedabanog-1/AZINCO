# ADR-0009: Money and FX — Decimal everywhere, NUMERIC(20,4), platform base currency USD

| Field | Value |
|---|---|
| Status | Accepted (implemented Steps 0.5, 0.9); FX source decided 2026-11-30 (GAP-ACC-04) |
| Date | 2026-11-18 |
| Base Standard | §5.1 (record FX at payment; report in client and platform base currency), §8.1 (code calculates) |
| Founder decision | DEC-12 (updated 2026-11-28): platform base **USD**; reporting USD **and** PKR (was PKR base, 2026-11-17) |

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

## FX rate source (GAP-ACC-04) — Founder decision 2026-11-30
* **Source: State Bank of Pakistan (SBP) for every pair.** The rate used is the `READY` column of
  SBP's daily "Exchange Rates for Mark to Market Revaluation by Authorized Dealers in Foreign
  Exchange" (PKR per unit of USD, GBP, EUR, …).
* **Pairs.** USD/PKR and GBP/PKR are read directly. GBP/USD (and any other non-PKR pair) is a cross
  rate computed in code from the two SBP PKR rates — never typed in, never taken from another
  provider.
* **One snapshot per business day.** A scheduled job captures the SBP rates at a fixed time,
  **17:00 PKT**, and locks them. Every transaction dated that day uses the same snapshot; no live
  rate is fetched per invoice.
* **No publication that day** (weekend, bank holiday) **or not yet published:** the latest
  published business-day rate is used; the record keeps the rate's own date.
* **Storage.** `fx_rates(rate_date, base_ccy, quote_ccy, rate NUMERIC(20,10), source = 'SBP-M2M',
  source_doc_url, source_doc_sha256, captured_at, derived_from)`. Payments and journal lines
  reference the snapshot row, so an auditor can see where every rate came from.
* **Processor rates are not accounting rates.** Stripe's own conversion applies only to the payout;
  the difference from the SBP-rate amount is posted to FX gain/loss, computed by code.

### Notes and open points [Recommended]
* SBP states that its non-USD M2M rates are compiled from its USD/PKR rate and USD cross rates
  quoted on LSEG. The Reviewer of Record should confirm SBP rates are acceptable for the books of
  UK (GBP-functional) entities.
* SBP does not state a publication time in the rate sheet. The 17:00 PKT capture time is checked
  during the first week of runs; if the sheet is not yet published the job retries and alerts.
* SBP publishes the sheet as a PDF. The parser must check that the date printed in the document
  equals the rate date before storing. **[SANDBOX]** until the parser is built and tested.
* Still open: display rounding per currency — Reviewer + Admin.

### Sources (checked 2026-11-30)
* SBP, "Exchange Rates for Mark to Market Revaluation by Authorized Dealers in Foreign Exchange" —
  daily sheet with `READY` rates for USD, GBP, EUR and other currencies, and the note on how non-USD
  rates are compiled. Example: https://www.sbp.org.pk/ecodata/rates/m2m/2026/Jun/24-Jun-26.pdf

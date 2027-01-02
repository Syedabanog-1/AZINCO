# ADR-0027: Invoices, payments, FX, provider webhooks and daily settlement

| Field | Value |
|---|---|
| Status | Accepted (implemented 2026-12-20, Phase 1 Step 1.6; migration 0021) — **[SANDBOX] only** |
| Date | 2026-12-20 |
| Base Standard | §4.3 (task and payment state machine), §5.1 (advance before processing; deliverables after the balance; FX at payment time; client and base currency), §5.2 (gateways, idempotent signature-verified webhooks, daily reconciliation), §5.3 (escrow wording, Option A), §9.3 (late payment ends pay on completion), §8.7 (no agent moves money), §11.2, §12 |
| Related | ADR-0009 (money and FX), ADR-0011 (payment adapter), ADR-0026 (task state machine) |
| Label | [Source] the controls listed above; [Recommended] the design below |

## Context

Step 1.5 built the task state machine, but the payment moves were refused because
`app.task_payment_recorded()` always returned false. Step 1.6 adds invoices and payments so that
Pending Advance → In Escrow (Work Active) and the settlement moves can happen, in sandbox only.

## Decision

1. **Invoices are made by the database, never by a person or an agent.** A trigger on `tasks`
   issues the invoice when the task enters a billing state:
   - Pending Advance → **advance** invoice: the quote's advance amount, or the whole subtotal when
     the quote has no advance (retainer, GAP-PAY-03).
   - Pending Balance Approval → **balance** invoice: quote subtotal + accepted change quotes − paid
     advance.
   - Pending Payment (pay on completion) → **full** invoice: subtotal + accepted change quotes.
   - Cancelled or Closed → open invoices become void.

   A zero amount is marked paid at once. Numbers are `INV-YYYY-NNNNN`; the due date comes from the
   engagement's invoice terms. Amounts cannot be edited after issue.
2. **Payments are recorded only by the billing system user, from a verified provider event.** The
   `payment_guard` trigger refuses any other writer, any amount or currency that is not exactly the
   invoice's, and any wrong base or PKR amount. Recording a payment marks the invoice paid and moves
   the task (In Escrow (Work Active), or Completed & Settled). No agent and no staff member can
   record or move money (§8.7).
3. **One adapter, two client-facing methods** (ADR-0011):
   - **Banking Channels** — the domestic provider is chosen in back-office settings and never named
     to clients. Phase 1 uses `mock_banking` **[MOCK]/[SANDBOX]**.
   - **Card (processed by Stripe)** — Stripe Checkout in test mode only. Live keys (`sk_live_`) are
     refused at start-up. A full test payment with a real Stripe test account passed on 2027-01-02
     (GAP-PAY-05 closed): a [MOCK] client's USD 50.00 advance invoice was paid on Stripe's page, the
     signed webhook marked it Paid, and the task moved to In Escrow (Work Active).
     `setup/demo-stripe-payment.ps1` repeats this test on the local stack. Checkout sends
     `managed_payments[enabled]=false`, because new Stripe accounts can have it on by default.
     Locally, the `stripe-cli` container (compose profile `stripe`) forwards signed webhooks;
     `setup/run-stripe-sandbox.ps1` sets it up and checks it (added 2026-12-25).
4. **Webhooks** (`POST /api/v1/payments/webhooks/{provider}`, not behind the web proxy):
   - signature checked (HMAC-SHA256 `t=…,v1=…`, 5-minute tolerance) before anything is read;
   - each event stored once by (provider, event id); a repeat returns 200 without a second payment;
   - an event that fails a check is kept as `exception` with its reason and answered with 200, so
     the provider does not retry it forever; a missing FX rate answers 503 so the provider retries.
5. **FX at payment time** (§5.1, ADR-0009): each payment stores the rate date, source, the rate to
   USD (platform base) and to PKR, and the amounts in both. The USD cross rate is computed in code
   from SBP PKR-per-unit rates (10 dp, half-up); amounts are rounded to 4 dp. Phase 1 rates come
   from the **[SANDBOX]** seeder `python -m azinco_api.fx.sandbox`, which production refuses. The
   SBP importer is not built yet (GAP-FX-01).
6. **Daily settlement** (§5.2): the Platform Admin runs a reconciliation per provider and day
   (PKT). It compares recorded payments with the provider's report (CSV `provider_ref, amount,
   currency`) and lists matched lines and exceptions: missing in platform, missing in report,
   amount mismatch. The sandbox Banking Channels provider builds its own report from processed
   events. Scheduling the run is Step 1.9 (workers).
7. **Escrow wording** (§5.3 Option A): the client sees a notice before paying the advance that the
   money is held in AZINCO's operating account, not a segregated escrow account.
   `funds_handling = segregated` stays disabled.
8. **Late payment** (§9.3): once a client has a late or overdue invoice, the database refuses to
   accept a new pay-on-completion quote for that client; work moves to advance and balance.

## Open items

| ID | Item | Owner |
|---|---|---|
| GAP-PAY-02 | Refunds and disputes that move money need a person and a design | Founder + Reviewer of Record |
| GAP-PAY-03 | Retainer cycle (amount, period, top-up) | Founder |
| GAP-PAY-05 | **Closed 2027-01-02:** Stripe test account and end-to-end test with real test keys | Technical Lead |
| GAP-PAY-06 | Real domestic Banking Channels provider contract and sandbox | Founder |
| GAP-FX-01 | SBP M2M PDF importer and 17:00 PKT schedule | Technical Lead (Step 1.9) |

## Consequences

- Work cannot start before a recorded payment, in the API and in the database.
- Every payment can be traced to a signed provider event, an invoice, an FX rate and an audit event.
- Nothing here moves real money. Production stays refused until the open items close and the
  Phase 1 exit gate passes.

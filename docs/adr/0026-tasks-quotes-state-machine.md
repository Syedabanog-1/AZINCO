# ADR-0026: Tasks, completeness checklist, quotes and the task state machine

| Field | Value |
|---|---|
| Status | Accepted (implemented 2026-12-20, Phase 1 Step 1.5; migration 0020) |
| Date | 2026-12-20 |
| Base Standard | §4.2 steps 2–3 (task, checklist, quote and acceptance), §4.3 (task and payment state machine, pay-on-completion variant), §5.1 (no processing before the advance; deliverables only after the balance), §9.2 (quote states model, inclusions, re-quote triggers; complexity factors), §9.3 (credit limit for pay on completion), §9.4 (change requests; extra scope only after acceptance; rework charging), §9.5 (response period, paused clock, completeness checklist per service), §8.7, §12 |
| Related | ADR-0025 (engagement in force), ADR-0019 (documents), ADR-0011 (payment adapter, Step 1.6) |
| Label | [Source] states, moves, gates and quote content; [Recommended] the design below |

## Decision

1. **One transition table, in code and in the database.** `azinco_api.tasks.states.TRANSITIONS`
   lists every §4.3 move per payment model and names its actor: `quote`, `payment`,
   `client_owner`, `staff`, `reviewer_licensed` or `platform_admin`. Migration 0020 loads the same
   rows into `app.task_transitions`, and a unit test keeps the two equal. `app.task_guard()`
   refuses any change of state that is not in the table for the task's model, or that is made by
   the wrong actor. A reason is required where the table says so. Property-based tests walk the
   table at random. They check that:
   - work starts only after a payment, or after a confirmed engagement under pay on completion;
   - settlement comes only from a payment, after a licensed reviewer's approval.
2. **Pay on completion** uses Engagement Confirmed and Pending Payment in place of Pending
   Advance and Pending Balance Approval, as §4.3 says. **Retainer** follows the advance path until
   the retainer cycle is specified (GAP-PAY-03).
3. **Payment moves wait for Step 1.6.** `app.task_payment_recorded()` returns false, so the
   following moves are refused in the API and the database until payments exist:
   - Pending Advance → In Escrow (Work Active);
   - Pending Balance Approval or Pending Payment → Completed & Settled.

   `app.task_processing_allowed(task)` is the gate the orchestrator will read (Step 1.8).
4. **Tasks** are created by a client owner or support staff, only under the engagement in force,
   within its services and period. The scope can change only in Draft. Each change raises
   `scope_version` and supersedes the open quote. State history is written only by a trigger.
5. **Approval of work** (In Review → Pending Balance Approval / Pending Payment) needs a reviewer of
   the client with a verified, current licence for its jurisdiction. The approver, licence and time
   are stored (§8.7). Rework back to In Escrow needs a reason. Four-eyes thresholds stay GAP-REV-01.
6. **Paused clock (§9.5).** Entering Awaiting Client Info stores the pause time. The response date
   comes from the engagement's response period. Leaving adds the paused seconds to the task's
   total. Reminders come with the Communication Agent.
7. **Completeness checklist (§9.5).** `rule-packs/tasks/checklist/v1/pack.json` (draft, for the
   Reviewer of Record) lists the source records per service. A task's checklist is the union over
   its services, fixed when the task is created and stamped with the pack hash. Items are provided
   by attaching clean documents of the same client. An optional item can be marked not applicable,
   with a note. The checklist guides; it does not block the quote.
8. **Quotes (§9.2).** A platform admin (`platform:pricing_manage`, step-up MFA) issues them.
   - The admin chooses a pricing model (per-document tiers, fixed-fee package, retainer by volume
     band) and enters lines of quantity and unit price. The Base Standard sets no prices
     (GAP-PAY-01).
   - The admin also records the complexity factors, what is included and the re-quote triggers,
     and a validity of at most 90 days.
   - Code computes each line amount (half-up to 2 decimal places), the subtotal and the advance
     (the engagement's percentage, advance and balance only). The database recomputes them and
     refuses a quote that differs.
   - The client owner accepts a quote by its SHA-256. Acceptance moves the task out of Draft.
   - Under pay on completion, acceptance is refused if the client's open accepted quotes plus this
     one would exceed the engagement credit limit (§9.3). Reverting to advance and balance after a
     late payment needs invoices (Step 1.6).
9. **Change requests (§9.4)** are for open tasks.
   - Kinds: extra scope, or rework caused by missing, wrong or late client information. Rework
     caused by the platform's own error is never charged, so it is not a change request.
   - A change request is quoted like a task. Accepting its quote marks it accepted; the task state
     does not move.
10. **Screens.**
    - Client: `/tasks` (list, new task) and `/tasks/{id}`, showing progress in five stages, the
      "In Escrow (Work Active)" disclosure for Option A, scope, quotes, checklist uploads, change
      requests and history.
    - Reviewer: `/review/{tenant}/tasks`, with the staff moves.
    - Platform admin: `/admin/clients/{tenant}/tasks`, with the quote form (calculate, then
      issue), withdraw, close and archive.

## Consequences

- No task can reach processing or settlement by any path but the Base Standard's. The database
  holds that rule even against direct SQL.
- Open items:
  - Payments, invoices and the late-payment reversion (Step 1.6);
  - the retainer cycle (GAP-PAY-03);
  - price lists (GAP-PAY-01);
  - four-eyes thresholds (GAP-REV-01);
  - checklist approval by the Reviewer of Record;
  - reminders (Communication Agent).

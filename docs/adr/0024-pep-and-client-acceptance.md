# ADR-0024: PEP records and client acceptance

| Field | Value |
|---|---|
| Status | Accepted (implemented 2026-12-20, Phase 1 Step 1.3e; migration 0018) |
| Date | 2026-12-20 |
| Base Standard | §9.6 (client acceptance: identity and business verification, sanctions and PEP screening, conflict and independence check, accept or reject), §8.7 (decisions by named, qualified people with licence status and time; never by an agent), §12 (tenant isolation, audit) |
| Related | ADR-0021 (KYC checklist), ADR-0022 (risk), ADR-0023 (sanctions), reviewer licence register (ADR-0018, migration 0011); policies PEP-01, RISK-02, RISK-03 |
| Label | [Source] acceptance before work, human decision with licence status, audit; [Recommended] the design below |

## Context

Acceptance is the gate between onboarding and any work for a client. It rests on the KYC
checklist, the sanctions screening, the PEP review, the risk assessment and a conflict-of-interest
check. PEP-01 (draft) says the approach is a client declaration plus public sources plus human
review, that a negative declaration is not clearance, and that being a PEP is not an automatic
refusal.

## Decision

1. **PEP records.** `app.pep_records` keeps, for each current person behind the client, the
   client's *declaration* and the reviewer's *determination* (category, public position, country;
   the determination also notes the sources checked). Categories: none, foreign, domestic,
   international organisation, and family member or close associate of a foreign or domestic
   PEP. Records are never changed; a new record supersedes the current one of its kind, and a
   new declaration also supersedes the determination. Only a reviewer of the client determines,
   and only after a declaration exists (database-enforced).
2. **PEP feeds the risk assessment.** A foreign determination (or an associate of a foreign PEP)
   adds `foreign_pep`; any other PEP category adds `domestic_or_io_pep` (RISK-03) to every new risk
   assessment. These cannot be left out, and they set the band to high (ADR-0022).
3. **Acceptance decision.** `app.client_acceptance_decisions` holds `accepted` or `rejected`, the
   conflict-of-interest check (`no_conflict`, or `conflict_managed` with how it is managed), the
   reason, the checklist, risk assessment and screening run it rests on, a PEP summary, a SHA-256
   of the basis, whether the policies and packs were production-ready, and, from the session and
   the licence register, the decider, their name, the client's jurisdiction and the licence
   status. One current decision per client; a new one supersedes it.
4. **Prerequisites, twice.** The API lists every prerequisite with what is missing; the database
   (`app.acceptance_guard()`) refuses an `accepted` decision unless: the decider is a reviewer with
   a verified, unexpired licence for the client's jurisdiction; the open checklist has no
   outstanding required item and no party changed after it; the confirmed risk assessment rests
   on that checklist, is not prohibited and carries the escalations the PEP determinations call
   for; a high band is accepted by a second reviewer who did not prepare the assessment (RISK-02);
   the current screening used every active list import, has no open or confirmed match and no
   party changed after it; every current person has a PEP declaration and determination.
   A rejection needs only a reviewer and a reason.
5. **Production gate.** In the production environment an acceptance is refused unless all
   `PRODUCTION_REQUIRED` policies are active and the KYC, risk and sanctions packs match them.
   Elsewhere the decision records `production_ready = false`.
6. **No tipping off.** The client sees only `pending`, `accepted` or `not_accepted`, never the
   reasons, the PEP determinations, the risk or the screening.
7. **`app.client_accepted(tenant)`** answers whether the current decision is `accepted`. Step 1.5
   makes task creation depend on it in the database.

## Consequences

* Delivery-mode availability per jurisdiction is not yet checked here: there is no engagement
  record until Step 1.4. It is listed as a gap in the acceptance view.
* A decision is not withdrawn automatically when parties change later; the acceptance view shows
  the prerequisites that no longer hold, and a reviewer records a new decision. Periodic review
  (RISK-02) will schedule this from `next_review_due`.
* Conflict-of-interest checks are recorded as the reviewer's statement; a register of the firm's
  other clients and interests to check against is a later step.

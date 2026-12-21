# ADR-0022: Client risk assessment

| Field | Value |
|---|---|
| Status | Accepted (implemented 2026-12-19, Phase 1 Step 1.3c; migration 0016) |
| Date | 2026-12-19 |
| Base Standard | §9.6 (client acceptance and risk rating), §8.7 (decisions by named, qualified people, never by an agent), §12 (tenant isolation, audit) |
| Related | ADR-0020 (policy registry), ADR-0021 (KYC checklist); policies RISK-01, RISK-02, RISK-03 |
| Label | [Source] risk-based acceptance by a human, audit; [Recommended] the design below |

## Context

Every client gets a risk rating before acceptance. The weights, bands, review periods and mandatory
escalations are draft policies (RISK-01 to RISK-03) awaiting the Founder's approval. The platform
must compute the rating in code, never from a typed-in score, and must not present a draft
scoring as approved.

## Decision

1. **Risk pack.** `rule-packs/kyc/risk/<version>/pack.json` holds the seven factors with the
   RISK-01 weights (jurisdiction 20, business nature 20, ownership 15, identity 15, transactions and
   source of funds 15, PEP and adverse media 10, delivery channel 5), the points for each answer
   (proposed, from 0 to the factor's weight), the bands (low 0–29, medium 30–59, high 60–100), the
   review periods (24, 12 and 6 months), the second-reviewer rule and the mandatory escalations.
   The pack is validated strictly and identified by id, version and SHA-256.
2. **Deterministic engine.** `azinco_api.kyc.risk.assess` adds the points and places the total
   in a band. A factor not answered takes its full weight and marks the assessment incomplete
   (`missing_information_scores_zero = false`). Property tests check that the result is
   deterministic and that the total and bands are consistent.
3. **Factors from the KYC checklist.** Ownership complexity (simple, layered, complex) and
   identity verification (verified, incomplete) come from the open checklist (ADR-0021). The
   reviewer may raise them but never lower them.
4. **Mandatory escalations.** Reviewers raise the escalations that need judgement (possible
   sanctions match, suspected identity fraud, PEP, prohibited activity, suspicious source of
   funds). The checklist raises `unresolved_beneficial_ownership` and `missing_mandatory_kyc`;
   these cannot be raised or cleared by hand. Any escalation sets the final band to high
   (proposed, `escalation_sets_band`); a confirmed sanctions prohibition or prohibited activity
   marks the client as prohibited.
5. **Life cycle in the database** (`app.risk_assessment_guard()`):
   `prepared → confirmed → superseded`. Only a reviewer of the client prepares or confirms; both
   people are taken from the session. An incomplete assessment, or one whose checklist has since
   been replaced, cannot be confirmed. A high final band needs a second reviewer (role
   `second_reviewer`) who did not prepare it (RISK-02). Confirmation sets `next_review_due`.
   Figures never change after insert; nothing is deleted.
6. **Approval basis.** `risk_production_basis()` is true only when RISK-01 is ACTIVE and names
   this pack (id, version, SHA-256) with the same weights and bands, and RISK-02 and RISK-03 are
   ACTIVE with the same review periods, second-reviewer rule and escalations.
7. **API** (`/api/v1/tenants/{tenant_id}/risk`): current state, prepare (`kyc:verify`, verified
   MFA) and confirm (`kyc:verify` or `review:second_approve`, verified MFA). Every change is
   audited.

## Consequences

* The Founder approves the points per answer by approving the pack (its hash in RISK-01); a new
  scoring is a new pack version, never an edit.
* Step 1.3d (sanctions screening) will raise `possible_sanctions_match` from the screening result
  instead of by hand; Step 1.3e (acceptance) reads the confirmed assessment and refuses a
  prohibited client.
* The constraint "any escalation means a high band" is also enforced by the database; a future
  pack that changes `escalation_sets_band` needs a migration.

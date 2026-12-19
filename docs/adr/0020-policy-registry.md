# ADR-0020: Policy registry with approval evidence and a production gate

| Field | Value |
|---|---|
| Status | Accepted (implemented 2026-12-19, Phase 1 Step 1.3a; migration 0014) |
| Date | 2026-12-19 |
| Base Standard | §8.7 (approvals by named, qualified people; never by an agent), §9.6 (client acceptance), §12 (audit), §15 (phase gates) |
| Related | Client Acceptance, KYC and AML Policy v1.1; Security and Legal Review Response v1.1; ADR-0008 (rule packs), ADR-0012 (audit store) |
| Label | [Source] named human approval, audit; [Recommended] the registry design below |

## Context

Step 1.3 (KYC and client acceptance) depends on professional rules that are still proposals:
document lists, the beneficial-ownership threshold, risk scoring, sanctions sources, review
thresholds, delivery modes. The Founder has confirmed only some of them; others wait for Counsel
or an independent security reviewer. Development must continue with these draft settings, but a
draft must never act as an approved rule for a real client, and the platform must never present a
proposal as approved.

## Decision

1. **Register.** Each decision in the two policy documents is a row in `app.policies`
   (`KYC-01` ... `LEG-02`, 23 in total), seeded as version 1 in **draft**.
2. **Immutable versions.** `app.policy_versions` holds the content (jsonb), the source reference
   and the approvals it requires. Content, source and required approvals cannot be changed after
   insert (column grants); a change is a new version. Only one version may be open at a time, and
   at most one is active (partial unique index).
3. **Fixed approval order.** A version needs the approvals listed for it, always including the
   Founder, in this order: independent security reviewer, Counsel, Founder. Statuses:
   `draft → pending_security_review → pending_counsel_approval → pending_founder_approval →
   approved → active → superseded`, or `returned` when an approver asks for changes or rejects.
   Stages that are not required are skipped.
4. **Evidence, not assertion.** `app.policy_approvals` records the approver's name and
   organisation, the decision, the date signed, a reference to the signed document and its
   SHA-256. The officer who records it is taken from the session by the database. Records are
   insert-only. The database (`app.policy_version_guard`) refuses any status change that skips a
   stage or lacks the matching evidence, even if the API were bypassed.
5. **Reading rules.** Features read policies only through `app.active_policy(code)` (and
   `azinco_api.policy.gate.active_policy`), which returns the active, effective version or
   nothing. Drafts and approval evidence are visible only to platform administrators and
   compliance officers (RLS).
6. **Production gate.** `PRODUCTION_REQUIRED` lists the policies that must be active before live
   client onboarding; `GET /api/v1/platform/policies/readiness` reports it.
7. **API** (platform administrator or compliance officer, MFA step-up, CSRF, audited):
   `GET /api/v1/platform/policies`, `/outstanding`, `/readiness`, `/{code}`;
   `POST /api/v1/platform/policies/{code}/versions`;
   `POST /api/v1/platform/policy-versions/{id}/submit`, `/approvals`, `/activate`.

## Consequences

* Development uses the draft content openly; nothing reaches a real client until the signed
  approvals are recorded and the version is activated.
* The platform records approvals given by people; it cannot create one. Recording an approval
  requires a signed document and its hash.
* Activation takes effect from the day it is recorded; scheduling a future effective date is not
  supported yet.
* Later steps (1.3b document checklist, 1.3c risk engine, 1.3d sanctions screening) read their
  rules from this registry and report `production_ready = false` while their policy is a draft.

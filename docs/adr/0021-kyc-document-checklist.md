# ADR-0021: KYC document packs, parties and checklists

| Field | Value |
|---|---|
| Status | Accepted (implemented 2026-12-19, Phase 1 Step 1.3b; migration 0015) |
| Date | 2026-12-19 |
| Base Standard | §9.6 (client acceptance and KYC), §8.7 (decisions by named people, never by an agent), §12 (tenant isolation, audit) |
| Related | ADR-0019 (document upload and scan), ADR-0020 (policy registry); policies KYC-01, KYC-02, KYC-03, KYC-05 |
| Label | [Source] KYC before acceptance, human decisions, audit; [Recommended] the design below |

## Context

Before a client is accepted, AZINCO collects identity and registration documents for the client
and for the people behind it. The lists differ by country and client type, and the people whose
identity is checked depend on ownership and control. The lists are professional rules that wait
for Counsel and Founder approval (policy KYC-02, registry ADR-0020), so the platform must run on
the proposed lists in development without ever presenting them as approved.

## Decision

1. **Document pack.** The lists live in a versioned file,
   `rule-packs/kyc/documents/<version>/pack.json`: per jurisdiction (PK, GB) and client type
   (individual, sole proprietor, partnership, LLP, private company), each requirement has a code,
   subject (client or party roles), state (`required`, `optional`, `conditional` on a fact),
   recency rule and source. The pack is validated strictly on load and identified by id, version
   and SHA-256. A published version is never edited.
2. **Beneficial owners are computed, not declared.** Parties carry ownership percentage and a
   control flag. A person is a beneficial owner when the share meets the threshold or the person
   has control (KYC-03). The comparison is set per jurisdiction in the pack:
   United Kingdom "more than 25%" (Money Laundering Regulations 2017, reg. 5);
   Pakistan "25% or more", marked unconfirmed until Counsel confirms the wording.
3. **Escalate, never guess.** An owner that is itself an organisation, or no individual meeting
   the test, produces an escalation (`unresolved_beneficial_ownership`,
   `no_beneficial_owner_identified`) for a reviewer. The engine does not clear escalations.
4. **Deterministic engine.** `azinco_api.kyc.checklist.build_checklist` is pure code: the same
   pack, facts and parties always give the same checklist (property-tested). Missing facts are
   listed and refused, not assumed.
5. **Checklist records.** Each generation is stored with the pack id, version and SHA-256, the
   facts, the beneficial owners and the escalations. One open checklist per client; regenerating
   supersedes it and carries over progress for requirements that still apply. The checklist is
   marked stale when parties change or the pack file changes.
6. **Item life cycle in the database.** `app.kyc_item_guard()` enforces
   `missing → submitted → verified | rejected`, `missing | rejected → alternative_accepted`:
   only clean, scanned KYC documents of the same client can be attached; only a reviewer of the
   client decides; the decider is taken from the session and cannot be the submitter; reasons are
   required for rejection and alternatives; verified identity documents need an expiry date in
   the future, dated documents an issue date. Items and checklists cannot be deleted.
7. **Approval basis.** `production_basis()` reports `production_ready = true` only when the
   ACTIVE KYC-02 names this pack's id, version and SHA-256, and the ACTIVE KYC-03 and KYC-05 match
   the pack's threshold and recency limits. Until then every checklist is for development and
   testing only.
8. **API** (`/api/v1/tenants/{tenant_id}/kyc`): parties (list, add, update, remove), checklist
   (get, generate), attach document, reviewer decision. Decisions need the new tenant permission
   `kyc:verify` (Reviewer role) with a verified MFA session. Every change is audited.

## Consequences

* Counsel and the Founder approve one file; activating KYC-02 with its hash switches the
  checklist to production use without a code change.
* `app.kyc_outstanding_required(tenant)` gives Step 1.3e (acceptance decision) the number of
  required documents still outstanding.
* Proof-of-address age and registry-extract age are checked by the API from the pack; the
  database checks only that the dates are present.
* Removing a party keeps its record; its checklist items stay on the superseded checklist.

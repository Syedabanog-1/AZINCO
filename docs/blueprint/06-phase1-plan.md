# AZINCO — Blueprint Part 6: Phase 1 (MVP) Step-by-Step Build Plan

| Field | Value |
|---|---|
| Document | AZINCO Blueprint, Part 6 |
| Version | 0.1 (DRAFT — awaiting Founder approval) |
| Date | 2026-11-28 |
| Sources | Base Standard (BS) §3, §4.3, §5.1–5.3, §6, §7.3, §7.4, §8.4, §8.7, §8.8, §9, §12, §13, §15; Project Instructions (PI) §3, §5, §7, §12; Blueprint Parts 3 and 5 |
| Scope | Phase 1 MVP: Pakistan + United Kingdom (DEC-01); human review of **every** item (BS §8.8) |
| Labels | **[Source]** = Base Standard · **[PI]** = Project Instructions · **[Recommended]** = AZINCO enhancement |

> **Start condition.** Phase 1 code starts only after the Phase 0 exit gate passes: ADRs approved
> (row 6), legal review recorded (row 7) and security review signed (row 9) in
> `docs/governance/phase0-signoff.md` [Source BS §15; PI §12]. This document is a plan, not code.

---

## 6.1 Goal and definition of done

**Goal [Source BS §15, §8.8]:** the first end-to-end paid task, with a qualified Reviewer of Record
approving every item:

register → onboard (profile, KYC, acceptance) → engagement letter → task + quote → pay advance
([SANDBOX]) → upload documents → AI extraction and categorisation (drafts only) → reviewer approves
→ ledger posts → bank reconciliation → pay balance → download deliverables.

**Phase 1 exit gate [Source BS §13, §15; Blueprint Part 5 §5.3]:**

1. Extraction field accuracy ≥ 98% on the clean synthetic golden set.
2. 100% of journal lines carry an evidence link (document, page, field).
3. No unbalanced or edited-posted entry is possible (database-enforced; already true since Step 0.9).
4. Every approval records reviewer name, licence status and time; no agent can approve.
5. Deliverables can never be downloaded before the balance is settled (tested).
6. Reviewer of Record sign-off on a full pilot task.
7. Security review passed (pen test of auth, RLS, uploads, signed URLs, webhooks).

---

## 6.2 Currency rules for Phase 1 (DEC-12, 2026-11-28)

| Concept | Value | Where it lives | Label |
|---|---|---|---|
| Entity functional currency | Set at onboarding from the entity's jurisdiction (PK → PKR, GB → GBP); changeable only by a reviewer before the first posted journal | `entities.functional_currency` | [Source BS §5.1, §6.1] |
| Platform base currency | **USD** | `AZINCO_BASE_CURRENCY` | [PI] DEC-12 |
| Reporting currencies | USD (base), PKR | `AZINCO_REPORTING_CURRENCIES` | [PI] DEC-12 |
| FX at payment | Rate, source and timestamp stored on every payment; `amount_base` in USD computed by code | `payments.fx_rate / fx_source / fx_at / amount_base` | [Source BS §5.1] |
| FX rate source | **State Bank of Pakistan** M2M `READY` rates for all pairs; cross rates in code; one snapshot per day at 17:00 PKT (GAP-ACC-04, Founder 2026-11-30, ADR-0009) | `fx_rates` table; `accounting_policies.fx_rate_source = 'SBP-M2M'` | [Source BS §6.10] |

Journals always balance in the entity's functional currency; USD figures are a reporting view and
are never typed in by an agent or a user [Source BS §8.1].

---

## 6.3 Build steps

Each step is one branch, one pull request, CI green, and the same per-step structure as Phase 0
(objective, requirements, code, migrations, tests, run script, expected results).

| Step | Name | What gets built | Done when (tests) | Main BS refs |
|---|---|---|---|---|
| **1.1** | Onboarding: tenant vault + business profile | `POST /onboarding/tenants`, `PUT /entities/{id}`; entity type, jurisdiction, FYE, cash/accrual, functional currency from jurisdiction; `jurisdictions` table (`filing_enabled=false`, `option_b_enabled=false` by default); onboarding wizard UI (steps 1–2) | RLS isolation tests extended to new tables; every mutation audited; functional-currency rule tests | §4.2(1), §6.1, §5.3 |
| **1.2** | Secure document storage and upload | Pre-signed upload (`documents:init` / `:complete`), tenant-scoped object keys `t/{tenant_id}/…`, SHA-256, ClamAV scan → `clean/quarantined`, duplicate detection, signed time-limited download URLs; drag-and-drop UI. **Done 2026-12-18** (ADR-0019, migration 0013): signed POST form (exact size, 5 min), server-side copy to an API-only key before the scan, ClamAV fail-closed, SHA-256 + type sniffing, duplicate link, 60 s signed downloads (POST `download-link`), drag-and-drop page `/documents`. **Open:** move the scan into the worker with Step 1.8; bucket lifecycle for orphaned `incoming/` objects; quarantine notification (Communication Agent) | EICAR test file quarantined; cross-tenant URL refused; expired URL refused; size/MIME limits | §4.2(4), §6.3, §12 |
| **1.3** | KYC and client acceptance | KYC evidence upload (uses 1.2), `client_profiles` (KYC, sanctions, PEP, conflict check, risk rating), acceptance decision by reviewer/admin only; wizard step 3 | No task can be created for a tenant without `acceptance_decision = accepted`; decision audited with actor | §9.6 |
| **1.4** | Engagement and engagement letter | `engagements` (services, period, delivery mode, payment model, `funds_handling`), letter generated from template, client e-acceptance record (name, time, IP hash, document hash) | Delivery mode must be approved for the jurisdiction in `jurisdictions.allowed_modes` (from the legal review); Mode A rejected while `filing_enabled=false` | §3, §9.1, §9.3, §5.3 |
| **1.5** | Tasks, checklist, quote and task state machine | `tasks`, `task_state_history`, transition table in code **and** DB trigger, completeness checklist, quote + acceptance, change requests | Property test: no illegal state transition persists; no processing state reachable before advance (or confirmed pay-on-completion) is recorded | §4.3, §9.2, §9.4 |
| **1.6** | Billing and payments [SANDBOX] | Invoices (advance/balance), provider-agnostic payment adapter (ADR-0011): **Banking Channels** [MOCK until a domestic sandbox exists] + **Card via Stripe test mode**; signed, idempotent webhooks; FX capture; USD `amount_base`; daily settlement reconciliation job; Billing state machine moves the task to "In Escrow (Work Active)" (Option A wording) | Webhook replay and forged-signature tests; duplicate event processed once; no provider name in any client-facing string (test); FX stored on every payment | §5.1–5.3, §7.3(13) |
| **1.7** | Chart of accounts and opening balances | Master chart of accounts v1 (DEC-15, ADR-0017; loader, validator, `clearing` class — **done 2026-12-01**); v2/v3 with profile onboarding rules (**draft**, 2026-12-03 / 2026-12-18); opening trial-balance import as a draft journal (`opening_balances.py` — **done 2026-12-18**) → reviewer approval → post; per-client selection and client-chart mapping in the onboarding API (**done 2026-12-18**); ledger accounts created from the selection when the entity is set up (open) | Opening journal balances; cannot post without approval; template stays **Provisional** until the industry-extension gaps and Core list in ADR-0017 are confirmed; jurisdiction tax codes still GAP-TAX-01/02 | §6.2, §6.9 |
| **1.8** | Orchestrator graph v1 + Document Ingestion Agent | LangGraph task graph (extends Step 0.10b), OCR engine from the ADR-0010 spike, extraction to `extractions` / `extraction_fields` with page and bounding box; document text treated as data (prompt-injection fencing via the Model Gateway) | Golden-set run on the synthetic invoice set; prompt-injection documents do not change agent behaviour; crash/resume test | §7.3(3), §8.3, §12 |
| **1.9** | Validation and Dedup Agent | Totals and tax-line arithmetic checked **in code**, date/period checks, duplicate invoice detection across the tenant | Every failed check creates a review item; no LLM-produced number is trusted | §7.3(4), §8.1 |
| **1.10** | Categorisation + draft journals | Tenant rules first, then model suggestion with confidence; draft journal created through the Ledger Service internal API with evidence links on every line | 100% of draft lines have `extraction_field_id` or approved manual evidence; agents cannot call `post` | §7.3(5), §7.3(6), §8.4 |
| **1.11** | Reviewer of Record dashboard | Review queue, side-by-side (document image ↔ fields ↔ draft journal), approve / edit / reject / ask client / escalate, licence check at every approval, four-eyes for high-value items, step-up MFA; on approval the API posts via the Ledger Service | Approval stores name, licence status snapshot, time and item hash; same person cannot be first and second approver; agent actor rejected by DB check | §7.5, §8.7, PI §7 |
| **1.12** | Bank reconciliation | Bank statement import (CSV first; PDF via ingestion), matching engine (exact → rule → fuzzy), unmatched and explained items, tolerance from policy | Matching is deterministic and reproducible; differences computed in code; reviewer approves the reconciliation | §6.5, §7.3(7) |
| **1.13** | QA Critic Agent | Second-pass checks on each review bundle (evidence present, rule version cited, totals agree, anomalies flagged) shown to the reviewer as advice only | QA Critic can only add flags; it cannot approve or change figures | §7.3(10), §8.8 |
| **1.14** | Deliverables and release | General ledger, trial balance and bank reconciliation reports generated by code (PDF + CSV), locked until the balance invoice is paid; signed download URLs | E2E test: download refused before settlement, allowed after; every download audited | §4.3, §5.1 |
| **1.15** | Platform Admin basics | Payment provider config (provider names visible here only), jurisdictions and approved modes (approval-gated), rule-pack manager (PK + UK packs, **Provisional**), agent-ops view, kill switch, audit explorer basic, finance matrix (USD + PKR) | Admin-only routes enforced by RBAC tests; every config change audited | §5.2, §6.6, §8.6, PI §3 |
| **1.16** | Phase 1 hardening and pilot | Full Playwright E2E (register → download), golden-set report, PII masking check in logs and prompts, pen test, pilot task with the Reviewer of Record | All seven exit-gate items in §6.1 met and signed | §13, §14, §15 |

**Agent build order [Source BS §8.8]:** Orchestrator → Ingestion → Validation & Dedup →
Categorisation → Posting (drafts only) → Reconciliation → QA Critic. Billing & Escrow is a
deterministic state-machine service plus webhook handler, not an LLM agent. The remaining agents of
the 15-component roster (Compliance & Tax, Reporting, Anomaly & Risk, Communication, Knowledge/RAG)
start in Phases 2–3 as planned; Intake & Onboarding is delivered here as deterministic code
(Steps 1.1–1.4) with an agent layer added later.

---

## 6.4 Founder and Reviewer inputs needed (blocking items)

| ID | Needed from | What | Blocks step |
|---|---|---|---|
| Gate | Founder, reviewers, counsel | Phase 0 sign-off rows 6, 7, 9 | All of Phase 1 |
| GAP-LEG-01 | Counsel (PK, UK) | Approved delivery modes per jurisdiction | 1.4 |
| GAP-PAY-05 | Founder | Stripe **test-mode** account; domestic Banking Channels sandbox (if any) | 1.6 |
| GAP-ACC-04 | — | **Decided 2026-11-30:** SBP rates, 17:00 PKT daily snapshot (ADR-0009) | — |
| DEC-15 | — | **Provided 2026-12-01:** master chart of accounts v1 (ADR-0017) | — |
| ADR-0017 checks | Founder / Reviewer of Record | Industry-extension gaps (production overhead, service-charge income, common-area maintenance) and Core list without equity or tax accounts | 1.7 |
| GAP-TAX-01/02 | Reviewer of Record | PK and UK tax codes and any jurisdiction-specific accounts from official sources | 1.7, 1.10 |
| DEC-09 | — | **Decided 2026-11-30:** Google Document AI primary, Azure fallback; golden-set trial still required (ADR-0010) | 1.8 (trial) |
| Model keys | Founder | LLM provider API key(s) in `.env` only — never in chat | 1.8–1.13 |
| DEC-10 | — | **Decided 2026-11-30:** Google Cloud `europe-west2` London (ADR-0013); counsel review GAP-LEG-03 before real data | 1.16 |

---

## 6.5 What Phase 1 deliberately does not include

Tax computation and filing (Phase 2 Compliance & Tax Agent), confidence-tier automation (Tier A/B
only after calibration, Phase 2), Communication and Anomaly agents (Phase 3), bank and accounting
software connectors (Phase 3), US/Canada/Australia rule packs, live payments.

---

## Part 6 — Summary

| # | Item | Status | Notes |
|---|---|---|---|
| 6.1 | Goal and exit gate | Done | Seven measurable gate items [BS §13, §15] |
| 6.2 | Currency rules | Done | USD platform base, per-entity functional currency, FX source SBP (decided 2026-11-30) |
| 6.3 | Build steps | Done | 16 steps, agent order per BS §8.8 |
| 6.4 | Blocking inputs | Done | 10 items with owners (DEC-15 provided 2026-12-01) |
| 6.5 | Exclusions | Done | Phase 2+ work listed |

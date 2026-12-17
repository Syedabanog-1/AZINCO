# Phase 0 sign-off record

| Field | Value |
|---|---|
| Base Standard | §15 (exit gate), §8.7 (approvals record name, licence status and time) |
| Rule | Signatures are added by the people themselves (commit or signed PDF stored beside this file). An AI assistant never signs. |
| Founder | **Aun Ali Zaidi, FCMA** — Founder of AZINCO and also the named Reviewer of Record (DEC-13). Technical Lead: Syeda Gulzar Bano |
| Dual role | Allowed with safeguards: four-eyes approvals need a different second qualified reviewer (enforced by the platform); security review signed by someone independent of the Founder and the developer; legal review by external counsel |

## Items to approve

| Item | Document | Approver role | Name | Licence / registration | Decision | Date |
|---|---|---|---|---|---|---|
| ADR-0001 … ADR-0016 | `docs/adr/` (Pack 1) | Founder | Aun Ali Zaidi | — | | |
| Threat model | `threat-model.md` | Security reviewer | | — | | |
| Security checklist | `phase0-security-checklist.md` | Security reviewer | | — | | |
| Delivery-mode matrix | `delivery-mode-matrix.md` | Reviewer of Record + counsel | | | | |
| Rule-pack SOP | `rule-pack-sop.md` | Reviewer of Record | | | | |
| Golden-set plan | `golden-set-plan.md` | Reviewer of Record | | | | |
| Retention draft | `data-retention-draft.md` | Counsel | | — | | |
| Named Reviewer of Record (DEC-13) | — | Founder | Aun Ali Zaidi, FCMA | CIMA (UK) — membership no. `######` (masked); verified 2026-11-18 (evidence held outside the repository) | Named and verified — Founder signature pending | 2026-11-18 |

## Founder decisions

Decisions below were communicated by the Technical Lead; the Founder confirms them by signing Pack 1
(`signoff-pack/01-ADR-approval-pack-owner.pdf`). Decisions DEC-09, DEC-10 and GAP-ACC-04 were
briefed in `signoff-pack/04-Owner-Decision-Brief.pdf` and decided by the Founder on 2026-11-30.

| ID | Question | Current value |
|---|---|---|
| DEC-01 | First international market | **UK — confirmed by Founder 2026-11-18** |
| DEC-02 | Delivery mode per jurisdiction | Not approved anywhere; Mode A disabled |
| DEC-09 | OCR engine | **Google Cloud Document AI primary, Azure fallback — confirmed by Founder 2026-11-30** (ADR-0010; golden-set trial must pass first) |
| DEC-10 | Hosting provider and region, KMS | **Google Cloud `europe-west2` (London), Cloud KMS — confirmed by Founder 2026-11-30** (ADR-0013; counsel review pending) |
| GAP-ACC-04 | FX rate source and time | **State Bank of Pakistan for all pairs, daily snapshot 17:00 PKT — confirmed by Founder 2026-11-30** (ADR-0009) |
| DEC-11 | Auth approach | **FastAPI-native — confirmed by Founder 2026-11-18** |
| DEC-13 | Named Reviewer of Record and licence | **Aun Ali Zaidi, FCMA — CIMA (UK)**. Membership no. `######` (masked: the real number is kept outside this public repository). Verified on 2026-11-18; evidence held outside the repository. Legal review (GAP-LEG-01) must confirm which delivery modes this credential supports in PK and UK |

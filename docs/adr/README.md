# Architecture Decision Records

Template: `0000-template.md`. Number ADRs sequentially; never edit an Accepted ADR — supersede it.

| ADR | Title | Status |
|---|---|---|
| [0001](0001-repo-and-service-topology.md) | Repo & service topology (monorepo, modular-monolith API + ledger + worker) | **Accepted** (Step 0.12) |
| [0002](0002-orchestration-langgraph.md) | Orchestration — LangGraph, Postgres checkpointer, human interrupts | **Accepted** (Step 0.10b) |
| [0003](0003-tenant-isolation.md) | Tenant isolation (shared schema + RLS + transaction-local context) | **Accepted** (Step 0.6) |
| [0004](0004-model-gateway.md) | Model Gateway — model-agnostic, fenced untrusted data, masking, typed output | **Accepted** (Step 0.10b) |
| [0005](0005-queue.md) | Queue — Redis Streams, consumer groups, dead-letter stream | Proposed (Phase 1) |
| [0006](0006-authentication.md) | Authentication — FastAPI-native sessions, Argon2id, TOTP MFA | **Accepted** (Step 0.7) |
| [0007](0007-encryption-and-keys.md) | Encryption & keys | **Accepted** for Phase 0; envelope encryption Proposed (Phase 1) |
| [0008](0008-rule-pack-format.md) | Rule-pack format — YAML decision tables, pure evaluator, activation gate | **Accepted** (Step 0.10a) |
| [0009](0009-money-and-fx.md) | Money & FX — Decimal, NUMERIC(20,4), platform base USD (DEC-12, 2026-11-28) | **Accepted** |
| [0010](0010-ocr-engine.md) | OCR engine — Google Document AI primary, Azure fallback | **Decided** (DEC-09, 2026-11-30); free-engine trial recorded 2026-12-01 (Nastaliq target not met); Google / PaddleOCR results pending |
| [0011](0011-payment-adapter.md) | Payment adapter — "Banking Channels" + Card via Stripe, funds_handling | Proposed (Phase 1) |
| [0012](0012-audit-store.md) | Audit store — append-only, hash-chained Postgres table | **Accepted** (Step 0.8) |
| [0013](0013-hosting-and-region.md) | Hosting & region — Google Cloud, London (`europe-west2`) | **Decided** (DEC-10, 2026-11-30); counsel review pending |
| [0015](0015-ledger-invariants-in-database.md) | Ledger invariants in PostgreSQL, single writer, human approval to post | **Accepted** (Step 0.9a) |
| [0016](0016-ledger-service-internal-api.md) | Ledger Service: separate internal deployable, scoped service tokens | **Accepted** (Step 0.9b) |
| [0014](0014-local-object-storage-image.md) | Local object storage image (Chainguard MinIO, swappable via `S3_IMAGE`) | **Accepted** (Step 0.2) |
| [0017](0017-chart-of-accounts-template.md) | Chart-of-accounts template — AZINCO master chart, 5-digit codes, `clearing` class (DEC-15) | **Accepted** (2026-12-01); template `provisional` |
| [0018](0018-review-approve-and-post.md) | Reviewer of Record review, approve-and-post, reject, periods, licences | **Accepted** (2026-12-18) |
| [0019](0019-document-upload-and-scan.md) | Document upload, virus scan, storage and download (signed POST form, scan a server-only copy, fail-closed) | **Accepted** (Step 1.2, 2026-12-18) |
| [0020](0020-policy-registry.md) | Policy registry: immutable versions, approval evidence in a fixed order, production gate | **Accepted** (Step 1.3a, 2026-12-19) |

Founder decisions log (Founder: **Aun Ali Zaidi, FCMA**; communicated by the Technical Lead, confirmed by the Founder through Pack 1):

| Decision | Value | Date | Status |
|---|---|---|---|
| DEC-12 Base currency | **USD** platform base; reporting in USD **and** PKR. Client books stay in each entity's functional currency (e.g. PKR for Pakistani companies) | 2026-11-28 | Confirmed by Founder (supersedes PKR-base value of 2026-11-17) |
| DEC-14 International payments | **Stripe** only (PayPal removed). Client label: "Card" with "processed by Stripe". Adapter stays provider-agnostic | 2026-11-17 | Confirmed by Founder |
| DEC-01 First international market | UK | 2026-11-18 | **Confirmed by Founder** |
| DEC-11 Auth approach | (a) FastAPI-native (ADR-0006) | 2026-11-18 | **Confirmed by Founder** |
| DEC-13 Reviewer of Record | Aun Ali Zaidi, **FCMA** — Chartered Institute of Management Accountants (**CIMA**, UK); membership no. `######` (masked — kept outside the public repository); **certificate inspected and verified by Founder 2026-11-18**, evidence held outside the repository | 2026-11-18 | Confirmed; licence status `verified` (BS §8.7). Which delivery modes this credential supports: legal review GAP-LEG-01 |
| DEC-09 OCR engine | Google Cloud Document AI (Enterprise Document OCR) primary; Azure AI Document Intelligence fallback (ADR-0010) | 2026-11-30 | Confirmed by Founder; golden-set trial must pass before real documents |
| DEC-10 Hosting & region | Google Cloud, `europe-west2` (London); backups in the same region (ADR-0013) | 2026-11-30 | Confirmed by Founder; counsel review GAP-LEG-03 |
| GAP-ACC-04 FX rate source | State Bank of Pakistan M2M `READY` rates for all pairs; cross rates in code; daily snapshot 17:00 PKT (ADR-0009) | 2026-11-30 | Confirmed by Founder |
| DEC-15 Chart of accounts | AZINCO master chart of accounts v1 (283 accounts, 51 Core), provided as a workbook; 5-digit codes in the BS §6.2 class order plus 9xxxx memorandum (ADR-0017) | 2026-12-01 | Provided by Founder; industry-extension gaps and Core list to be checked (ADR-0017) |

# ADR-0018: Reviewer of Record review, approve-and-post, reject and periods

| Field | Value |
|---|---|
| Status | Accepted (implemented 2026-12-18, Phase 1 Step 1.7) |
| Date | 2026-12-18 |
| Base Standard | §7 (Reviewer of Record dashboard), §8.7 (sign-off by a qualified human; never an agent), §8.8 (first release: every item goes to the Reviewer), §6.4 (every entry links to its evidence) |
| Related | ADR-0015 (ledger invariants in the database), ADR-0016 (Ledger Service), ADR-0017 (chart of accounts, opening balances) |
| Label | [Source] human approval before posting; [Recommended] the API shape below |

## Context

Draft journals (first: the opening journal from the client's trial balance) must be checked and
approved by the Reviewer of Record before the Ledger Service posts them. The database already
enforces who may approve: `app.approvals` accepts a row only from the signed-in, active,
MFA-enabled human who holds the `reviewer` or `second_reviewer` role in that tenant, snapshots their
name and role, and is immutable; `ledger.post_journal` consumes an approval once and posts only
into an open period (migration 0005).

## Decision

Routes under `/api/v1/tenants/{tenant_id}/review` (tenant in the path, permission checked before
any database work, 404 for non-members):

| Endpoint | Permission | Behaviour |
|---|---|---|
| `GET /journals?status=draft` | `journal:read` | Queue, oldest first, with line count and total |
| `GET /journals/{id}` | `journal:read` | Lines (account, class, amounts, evidence type, document), totals and balance check, the evidence as received (opening trial balance text, SHA-256, warnings) for side-by-side review, and recorded approvals |
| `POST /journals/{id}/approve` | `review:decide` and an MFA-verified session | Refused unless the journal is a draft and an open period covers its date (no approval row is written then). Writes the approval (database-guarded), then the Ledger Service posts the draft with it. Audited |
| `POST /journals/{id}/reject` | `review:decide` | The draft is discarded in the ledger with "Rejected by reviewer: reason" (kept, never deleted). Audited |
| `GET /periods` / `POST /periods` | `journal:read` / `period:lock` (step-up MFA) | Periods through the Ledger Service; at most about one year; no overlaps (database exclusion constraint) |

Clients (`client_owner`) can read their journals but cannot approve, reject or open periods.

## Gaps kept open

* Reviewer licence status is recorded as `not_recorded` (the default) until reviewer licences are
  captured in the platform (BS §8.7 asks for name, licence status and time).
* Four-eyes approval for high-value or high-risk items (second reviewer) is not yet required by the
  API; the `second_reviewer` role and the approval table already support it.
* The approve call has two steps (approval row, then posting). If the Ledger Service fails between
  them, an unused approval remains; it authorises only that journal and is consumed by the next
  successful approve.

## Verification

`services/api/tests/test_review_api.py` runs the real Ledger Service in-process against PostgreSQL
16: queue and detail with evidence; approve refused without a period; period created; approved and
posted (journal number 1) with the reviewer's name and role snapshotted; second approval refused;
client re-upload refused once posted; reject discards with reason and allows a corrected upload;
client cannot approve or open periods; reviewer without MFA refused; reviewer of another
organisation refused. The API test image now installs the Ledger Service package so these tests also
run in `api-test`.

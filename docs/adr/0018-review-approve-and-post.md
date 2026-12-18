# ADR-0018: Reviewer of Record review, approve-and-post, reject and periods

| Field | Value |
|---|---|
| Status | Accepted (implemented 2026-12-18; Phase 1 Steps 1.7 and 1.11, licence check added the same day) |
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

* Four-eyes approval for high-value or high-risk items (second reviewer, BS §8.7) is not yet
  required by the API; the `second_reviewer` role and the approval table already support it. The
  trigger values (amount per currency, risk) are GAP-REV-01 and must come from the Founder / Reviewer
  of Record; none are assumed.
* The approve call has two steps (approval row, then posting). If the Ledger Service fails between
  them, an unused approval remains; it authorises only that journal and is consumed by the next
  successful approve.

## Licence check at every approval (migration 0011, 2026-12-18)

[Source] BS §8.7: each approval records the reviewer's name, licence status and time. Blueprint
§2.12: the approver needs a valid licence for the engagement's jurisdiction at approval time.

* `app.reviewer_licences`: the reviewer records a licence (professional body, number, jurisdiction,
  validity); it starts `pending`. A platform administrator or compliance officer (new permission
  `platform:reviewer_licences_manage`, step-up MFA) verifies or revokes it with a note, after
  checking it with the professional body outside the platform. Nobody decides on their own licence
  (API check and database CHECK). Holder, body, number and jurisdiction cannot be changed
  (column-level grant). RLS: a reviewer sees only their own licences; officers see all.
* The approval trigger now snapshots, from the database: the entity's `jurisdiction`, the
  approver's verified, unexpired licence for it (`licence_id`, `licence_status`), and
  `subject_hash` (SHA-256 of the journal header and every line, as approved).
* Approve-and-post refuses (`403 licence_not_verified`) unless the snapshot is `verified`; the
  approval is rolled back, so nothing is recorded or posted. A licence for another jurisdiction,
  a pending one or a revoked one does not count.

| Endpoint | Who | Behaviour |
|---|---|---|
| `POST /api/v1/me/reviewer-licences` | reviewer or second reviewer | Record a licence (`pending`) |
| `GET /api/v1/me/reviewer-licences` | signed-in user | Own licences, with `usable_for_approval` |
| `GET /api/v1/platform/reviewer-licences?status=pending` | officer | Register by status, with holder name |
| `POST /api/v1/platform/reviewer-licences/{id}/verify` / `revoke` | officer | Decision with note; audited |

**CSRF.** The onboarding, opening-balance, review and licence routers now apply the same
double-submit CSRF check as the auth routes (`csrf_protect`); before this change only logout and
MFA routes did. Tests prove a state change without the header is refused (`403 csrf_failed`).

## Verification

`services/api/tests/test_review_api.py` runs the real Ledger Service in-process against PostgreSQL
16: queue and detail with evidence; approve refused without a period; period created; approved and
posted (journal number 1) with the reviewer's name and role snapshotted; second approval refused;
client re-upload refused once posted; reject discards with reason and allows a corrected upload;
client cannot approve or open periods; reviewer without MFA refused; reviewer of another
organisation refused; approval refused with no licence, with a licence for another jurisdiction,
with a pending licence and after revocation; officer verifies once (second verify refused);
approval records licence id, status `verified`, jurisdiction and a 64-character hash; client cannot
record licences; reviewer cannot read the register; missing CSRF header refused. The API test
image now installs the Ledger Service package so these tests also
run in `api-test`.

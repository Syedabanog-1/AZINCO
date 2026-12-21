# ADR-0018: Reviewer of Record review, approve-and-post, reject and periods

| Field | Value |
|---|---|
| Status | Accepted (implemented 2026-12-18; Phase 1 Steps 1.7 and 1.11: licence check, edit, ask client and escalate added the same day) |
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

## Edit, ask client, escalate (migration 0012, 2026-12-18)

[Source] BS §7.5 / HITL-03: approve, edit, reject, ask client, escalate. HITL-04: an edit before
posting replaces the draft. FR-REV-06: every human correction is stored.

| Endpoint | Permission | Behaviour |
|---|---|---|
| `POST /review/journals/{id}/edit` | `review:decide` | Corrected lines (`account_code`, `debit` or `credit` as exact decimal strings, `memo`, optional `from_line`). Checked in code (one side per line, known active account, existing `from_line`, debits = credits), every problem listed. A new draft is created with the same source and date; the old draft is discarded with the reason; `app.journal_revisions` links them; open queries and the opening-balance upload follow the new draft. A line taken from the old draft keeps its evidence; a new line is `manual_with_approval` and is covered by the approval that posts the journal. If the old draft cannot be discarded, the new one is withdrawn |
| `POST /review/journals/{id}/ask-client` | `review:decide` | Question to the client (`app.review_queries`, kind `client_question`) |
| `POST /review/journals/{id}/escalate` | `review:decide` | Escalation to another reviewer (kind `escalation`) |
| `GET /review/queries?status=open` | `journal:read` | Queries by status |
| `POST /review/queries/{id}/resolve` | `review:decide` | Close with a response. An escalation is resolved only by a different reviewer (API and database CHECK). A client's answer is kept and the reviewer's note added |
| `GET /api/v1/tenants/{id}/questions` | `tenant:read` | The client sees only questions addressed to it, never escalations |
| `POST /api/v1/tenants/{id}/questions/{q}/answer` | `tenant:manage` | Answered once; an answer approves nothing |

Approve-and-post is refused (`409 open_queries`) while any question or escalation on the journal
is `open`. An answered client question no longer blocks; the reviewer decides. The text a person
wrote is never changed (column-level grants); queries and revisions are under tenant RLS.

The web proxy allowlist does not yet expose the question routes; they are added with the client
dashboard UI.

## Reviewer dashboard UI, first cut (2026-12-18)

Next.js pages in `apps/web/app/(review)/review/`, built on the shared UI kit:

| Route | Shows |
|---|---|
| `/review` | The reviewer's client workspaces; MFA and licence warnings |
| `/review/{tenant}` | Queue by status (awaiting review, posted, discarded) with open-question badges; accounting periods and "open period" |
| `/review/{tenant}/journals/{journal}` | Journal lines with evidence beside the source trial balance as received (warnings, totals, SHA-256); questions and escalations with resolve; approvals with licence, jurisdiction and item hash; decision panel: approve and post (with a "checked every line" confirmation), ask client, escalate, reject |
| `/review/licences` | Own licences and "record a licence" |

Amounts are shown from the API's exact decimal strings by string formatting only; the browser never
converts money to a JavaScript number (`lib/review/format.ts`, unit-tested). The uploaded CSV is
parsed for display only and rendered as escaped text. The same-origin proxy allow-list gains only the
routes listed in `lib/api/proxy-allowlist.ts` (exact segments, lowercase UUIDs; tested).

Second cut (same day):

| Route | Shows |
|---|---|
| Journal page, "Edit lines" | Lines pre-filled from the draft (evidence kept), account picker from `GET /review/accounts` (new, `journal:read`), add or remove lines, exact totals preview and difference, reason; saving opens the new draft. The preview uses BigInt counts of 0.0001 (`lib/review/decimal.ts`, unit-tested); the server checks again |
| `/admin/licences` | Licence officers (`platform:reviewer_licences_manage`): pending, verified and revoked licences with holder, body, number, validity; verify or revoke with a note |
| `/questions` | The client's inbox of reviewer questions; the owner answers once, staff read |

Navigation shows these links by role for clarity only; access is enforced by the API. Checked locally against the real API and Ledger
Service with synthetic data: period refusal, period opened, approval posted as journal no. 1 with
licence and hash, ask-client blocking approval; client answered a question; officer verified a
pending licence; reviewer edit refused while unbalanced (difference shown), then saved as a revision
with the question carried over.

## Verification

`services/api/tests/test_review_actions.py` (edit: invalid edits listed and refused, revision
created and linked, evidence kept or `manual_with_approval`, client view follows, old draft not
editable, revision approved and posted, posted journal not editable; ask client and escalation block
approval, follow an edit, client sees and answers only its question once, author cannot resolve own
escalation, another reviewer can, answered question closed with both texts kept, approval passes
the query gate). `services/api/tests/test_review_api.py` runs the real Ledger Service in-process against PostgreSQL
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

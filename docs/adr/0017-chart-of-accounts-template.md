# ADR-0017: Chart-of-accounts template — AZINCO master chart (DEC-15)

| Field | Value |
|---|---|
| Status | **Accepted** — v1 provided by the Founder (DEC-15, 2026-12-01), status `provisional`; v2 drafted 2026-12-03 and v3 prepared 2026-12-18 from the Founder's revised workbook, both status `draft` (awaiting Reviewer of Record approval) |
| Date | 2026-12-01 |
| Base Standard | §6.2 (chart of accounts template), §6.4(5) (suspense), §6.9 (import and mapping of the client's chart), §6.1 (framework per client) |
| Requirements | FR-LED-01, FR-LED-06, FR-ONB-03; Phase 1 step 1.7 |

## Context

BS §6.2 sets a template by class range — 1000 Assets, 2000 Liabilities, 3000 Equity, 4000 Revenue,
5000 Cost of goods sold, 6000 Operating expenses, 7000 Other income / expense, 8000 Tax — with
industry extensions for retail, factory, mall / property and corporate clients. The Base Standard
gives the ranges and examples, not the account list. The Founder, Aun Ali Zaidi, FCMA (also the
Reviewer of Record, DEC-13), provided the account list on 2026-12-01.

## Decision

1. **The provided workbook is the AZINCO master chart of accounts, version v1.** It is kept as
   received and read by code from a CSV export:

   | File | Purpose |
   |---|---|
   | `rule-packs/coa/master/v1/source/General_Chart_of_Accounts.xlsx` | Workbook as provided (SHA-256 `aae670f7…81fa17f`) |
   | `rule-packs/coa/master/v1/accounts.csv` | Same columns and rows, exported by `rule-packs/coa/import_xlsx.py`; never edited by hand |
   | `rule-packs/coa/master/v1/template.json` | Metadata: provider, date, status, source hash, ledger-class mapping, suspense code |

2. **Code ranges.** Five-digit codes; the first digit is the class range in the order of BS §6.2,
   plus 9 for memorandum items:

   | First digit | Template class | Accounts | Ledger class | BS §6.2 range |
   |---|---|---|---|---|
   | 1 | Assets | 99 | `asset` | 1000 |
   | 2 | Liabilities | 58 | `liability` | 2000 |
   | 2 | Clearing (temporary control) | 6 | `clearing` (new, migration 0007) | 2000 |
   | 3 | Equity | 19 | `equity` | 3000 |
   | 4 | Revenue | 11 | `revenue` | 4000 |
   | 5 | Cost of revenue | 14 | `cogs` | 5000 |
   | 6 | Operating expenses | 49 | `opex` | 6000 |
   | 7 | Other income and expenses | 19 | `other` | 7000 |
   | 8 | Income tax | 3 | `tax` | 8000 |
   | 9 | Memorandum | 5 | — (never a ledger account) | not in §6.2 |

   Total 283 accounts: 51 marked **Core**, 232 **If applicable**.
   The difference from BS §6.2 (five digits instead of four; a memorandum range) is a Founder
   decision recorded here, not a silent change; the class order of §6.2 is unchanged.

3. **Clearing accounts get their own ledger class.** The six clearing accounts (bank transfers,
   payroll, unidentified receipts and payments, opening-balance migration, payment processor,
   suspense) have no normal side and are reclassified before reporting, so they are not reported
   as liabilities. Migration `0007_coa_clearing_class` adds `clearing` to `ledger.account_class`;
   its downgrade refuses while any clearing account exists.

4. **Suspense.** `22206 Suspense` is the suspense account of BS §6.4(5) (`is_suspense = true`).

5. **Memorandum codes never post.** `91001–91005` (commitments, guarantees, contingencies,
   custody assets) are tracking only; selecting one for a ledger is refused.

6. **Per-client selection.** Onboarding starts from the Core list and adds the "If applicable"
   accounts the client uses (`CoaTemplate.select`). The client's own chart is mapped to master codes
   (workbook sheet "Client Mapping", BS §6.9); the mapping and every reporting line are confirmed by
   the Reviewer of Record against the client's framework (BS §6.1).

7. **Validation on every load** (`services/ledger/azinco_ledger/coa.py`): source hash, five-digit
   unique codes, class inside its code range, allowed normal side (Dr/Cr; "Either" only for
   Clearing; "Memo" only for Memorandum), Setup value, suspense code is a Clearing account,
   account count. Any error refuses the whole template.

## Coverage of the BS §6.2 industry extensions — to be checked by the Founder / Reviewer

| Extension (BS §6.2) | Item | Master account | Status |
|---|---|---|---|
| Retail | Daily sales summaries | 41001 Sales of goods (summary is a journal source, not an account) | To be checked |
| Retail | Stock shrinkage | 51201 Inventory count adjustments | To be checked |
| Retail | Card-settlement clearing | 22205 Payment processor clearing | Covered |
| Factory | Raw materials | 12002 Materials and supplies | To be checked (name) |
| Factory | Work in progress / finished goods | 12003 / 12004 | Covered |
| Factory | Production overhead | Only 51009 Direct overhead absorbed (credit); no overhead cost pool account | **Gap** |
| Factory | Wastage | 51205 Abnormal spoilage or waste | Covered |
| Mall / property | Rental income | 41006 Rent and royalty income - operating | Covered |
| Mall / property | Service charges (income) | No specific account | **Gap** |
| Mall / property | Tenant deposits | 21402 Refundable customer deposits; 22005 Other refundable deposits held | To be checked |
| Mall / property | Common-area maintenance | Only 61203 Repairs and maintenance (general) | **Gap** |
| Corporate | Inter-company balances | Related-party accounts (11611, 15808, 21807, 25005); no inter-company code for consolidation eliminations | To be checked |
| Corporate | Payroll, provisions | 21201–21207, 61001–61009; 22001–22003, 25204–25207 | Covered |
| Corporate | Multi-entity consolidation | 31012 Non-controlling interests | Covered |

**Also to be checked:** the Core list (51 accounts) contains no equity account (capital, retained
earnings) and no income-tax or indirect-tax account. A Core-only ledger cannot close a year
or record sales tax, so onboarding must add these from "If applicable" for every client — or the
Founder may mark some of them Core in v2.

Changes to the content are made by the Founder / Reviewer in a new workbook version (`v2`);
`v1` is never edited.

## v2 — draft proposal (2026-12-03), awaiting Reviewer of Record approval

Prepared by AZINCO engineering from v1 to close the findings above. **No v1 account is renamed,
re-coded or re-classed**, so clients on v1 map one-to-one. Built reproducibly by
`rule-packs/coa/derive_version.py` from `rule-packs/coa/master/v2/changes.json`. The workbook is
the client-facing reference and carries no change log: it gains a "Profile Accounts" sheet and a
Setup Guide step 10. The change log and reasons stay here and in `changes.json`; approval is
recorded in `template.json` (`approval`: name, licence, date).

| Change | Code | Account | Reason |
|---|---|---|---|
| New | 41008 | Service charge income | BS §6.2 mall / property: service charges |
| New | 51010 | Production overhead incurred | BS §6.2 factory: production overhead (51009 only absorbs it) |
| New | 51011 | Common-area maintenance costs | BS §6.2 mall / property: common-area maintenance |
| New | 11613 | Intercompany receivables - current | BS §6.2 corporate: inter-company balances, kept apart from other related parties for consolidation eliminations |
| New | 21808 | Intercompany payables - current | Same, amounts owed to group entities |
| Posting note | 12002 | Materials and supplies | "Includes raw materials of manufacturers." |
| Posting note | 51201 | Inventory count adjustments | "Includes stock shrinkage found at stock counts." |
| Posting note | 21402 | Refundable customer deposits | "Includes tenant security deposits (mall / property)." |

**Core list finding — answered by onboarding rules, not by changing Core.** Which equity and tax
accounts a client needs depends on its entity type and its sales-tax registration (the workbook's
own Setup Guide, step 6: tax treatment by registration, not by GL name). So v2 keeps the Core
flags of v1 and adds `onboarding_rules` that add accounts automatically from the client profile
(`CoaTemplate.for_client`):

| Profile | Accounts added on top of Core |
|---|---|
| Company | 31001 Ordinary share capital, 31009 Retained earnings, 21606 Current income tax payable, 81001 Current income tax expense |
| Sole proprietor | 31005 Owner capital contributions, 31006 Owner drawings |
| Partnership | 31007 Partner capital contributions, 31008 Partner drawings |
| Sales-tax registered | 12201 Recoverable input indirect tax, 21601 Output indirect tax on sales, 21602 Indirect tax settlement payable |
| Shop | 12001, 51001, 51201, 22205 |
| Factory | 12002, 12003, 12004, 51002, 51003, 51010, 51009, 51205 |
| Mall / property | 41006, 41008, 51011, 21402 |
| Corporate | 11611, 21807, 11613, 21808 |

**Status `draft`.** The loader refuses to use a draft template for any client, and refuses a
`provisional` or `active` template without an approval record (name, licence, date). Approval is
the Reviewer of Record's (BS §8.7); until then new clients stay on v1.

Verification: `services/ledger/tests/test_coa.py` — v2 adds exactly five accounts and changes no
v1 account; draft refused; approval record required; rules give the right accounts for four
profiles (company/factory, sole proprietor/shop, partnership/mall, company/corporate); unknown
profile and memorandum codes in rules refused. Ledger test suite: 56 passed on PostgreSQL 16.

## v3 — Founder revision (2026-12-18), awaiting Reviewer of Record approval

The Founder returned the v2 workbook with two edits. `rule-packs/coa/compare_workbook.py` compares
a received workbook with a published version cell by cell and runs the template rules on it before
any version is built. The received file is kept unchanged at
`rule-packs/coa/master/v3/received/General_Chart_of_Accounts_3.xlsx` (SHA-256 recorded in
`changes.json`); v3 is built from v2 by `derive_version.py` with the edits below.

| Code | Field | Received | v3 | Reason |
|---|---|---|---|---|
| 21601 | Account name | "Output indirect tax on sales" → "Sales Tax" | **Sales Tax / VAT** | The account holds output sales tax (Pakistan) and output VAT (United Kingdom), the two Phase 1 markets (DEC-01) |
| 21605 | Class | Liabilities → Assets | **Liabilities (unchanged)** | Income tax withheld from suppliers and other payees is held for payment to the tax authority: a liability. Its code (2xxxx), normal side (Cr) and statement section (Current liabilities) were unchanged in the received file; the template rules refuse an Assets class in the 2xxxx range. Tax withheld from the client by others is 12206 (Assets). To be confirmed at approval |

No account is added, re-coded or re-classed; only the name of 21601 changes, so clients map
one-to-one from v1 and v2. The "Profile Accounts" sheet shows the new name. `derive_version.py`
now supports name changes (`renames`, checked against the current name) and rebuilds an existing
"Profile Accounts" sheet instead of adding a second one.

**New template rule.** The statement section must fit the class (Assets → current / non-current
assets; Liabilities → current / non-current liabilities; Clearing → Temporary control; Equity →
Equity; income-statement classes → Profit or loss; Memorandum → Off-ledger). v1, v2 and v3 pass.

## Opening balances (Phase 1 step 1.7, 2026-12-18)

`services/ledger/azinco_ledger/opening_balances.py` turns a client's opening trial balance into a
**draft** opening journal (`source="opening"`) for the Ledger Service. It never posts; the Reviewer
of Record approves the draft, then the Ledger Service posts it (BS §8.7).

| Rule | Behaviour |
|---|---|
| Input | Trial balance CSV (`Client GL code, Client account name, Debit, Credit`) and the client mapping (export of the "Client Mapping" sheet: `Client GL code, Client account name, Master GL code`) |
| Amounts | Exact decimals, thousands separators allowed; negatives, exponents, more than 4 decimals and floats refused |
| Mapping | Every non-zero line needs a master code that is in the template, is not memorandum and exists as a ledger account of the entity; a client code mapped twice is refused |
| Balance | Debits must equal credits; a difference is reported and refused, never posted to suspense (setup guide step 9) |
| Template | A `draft` template is refused |
| Evidence | Every line: `evidence_type = opening`, the uploaded trial-balance `document_id`, memo with the client account (BS §6.4) |
| Reviewer warnings | Profit-or-loss balances (mid-year migration only), clearing or suspense balances, a balance opposite to the account's normal side |
| Errors | All problems listed at once |

Verification: `services/ledger/tests/test_opening_balances.py` (balanced draft accepted by
`prepare_lines`; unbalanced, unmapped, memorandum, missing account, both-sides, duplicate, draft
template refused; warnings; CSV readers; property test: any balanced input gives a ledger-valid
draft). `test_coa.py` adds v3 and the section rule. Ledger suite: 64 passed (16 PostgreSQL
integration tests run in the CI `stack` job).

## Onboarding selection and client mapping (Phase 1 step 1.7, 2026-12-18)

**One loader.** The template loader and validator moved to `packages/py-common/azinco_common/coa.py`;
`azinco_ledger.coa` re-exports it. The API (onboarding) and the Ledger Service therefore apply the
same rules on every load (source hash, code ranges, classes, statement sections, onboarding rules,
approval record).

| Endpoint | Permission | Behaviour |
|---|---|---|
| `POST /api/v1/onboarding/coa/select` | `tenant:manage` | Core + profile-rule accounts + `include_codes` (5-digit, non-memorandum) from the stored profile; stored in `app.tenant_coa_selections`; audited |
| `POST /api/v1/onboarding/client-mapping` | `tenant:manage` | Client mapping CSV checked against the template version **of the stored selection**; refused if a master code is unknown, memorandum, or not in the client's selection; every problem listed; replaces the previous mapping; audited |
| `GET /api/v1/onboarding/client-mapping` | `tenant:read` | Stored mapping |

| Profile value | Template rule key |
|---|---|
| Entity: private limited, LLC | `company` |
| Entity: sole proprietorship / partnership | `sole_proprietor` / `partnership` |
| Entity: other | none — equity accounts are chosen explicitly; the response says so |
| Business: shop, factory, mall, corporate | same key |
| Business: services, other | `other` |
| Sales-tax registered | the profile's own `sales_tax_registered` flag (migration `0009`), not the income-tax number |

A template without onboarding rules (v1) returns Core plus the included codes and a note to add
equity and tax accounts. Draft templates (v2, v3) are refused until the Reviewer of Record approves
them. Ledger accounts are created from the selection when the client's entity is set up, in the
entity's functional currency (Step 1.1, open).

**Onboarding API corrections made with this step.** Every onboarding endpoint now checks the
caller's role in the tenant before database work and answers 404 to non-members (Row-Level Security
filters by the tenant id it is given, so membership must be checked first; ADR-0003). Audit events
carry the tenant id. The signer's IP address is stored as a SHA-256 hash. An engagement letter can
be signed once. The letter states the delivery mode by its Base Standard name (BS §3, Mode B =
Prepare and Hand Over), the funds-handling option (BS §5.3), and is generated only from a stored
profile; Mode A and jurisdictions without an approved governing-law clause are refused. Fees,
refund, turnaround, revision allowance, liability, termination and data-retention clauses
(BS §9.1) are still to be added from counsel-approved terms (GAP-LEG-01) before any live client.

Verification: `services/api/tests/test_onboarding_coa.py` (unit) and
`services/api/tests/test_onboarding.py` (PostgreSQL 16: full onboarding flow, selection, mapping,
draft and memorandum refusals, single signing, and a second user refused on every endpoint).
API suite 178 passed; Ledger suite 80 passed with the PostgreSQL integration tests.

## Consequences

* Accounts are created only through the Ledger Service (`POST /internal/ledger/accounts`), one
  audited call per account; `account_payloads()` builds the request bodies.
* The `coa_templates` table of the data blueprint is not needed yet: the template is versioned in
  the repository and validated in code. A table is added when templates per jurisdiction and
  business type exist (Phase 1 step 1.7).
* Reporting lines and audit leads stay template metadata until the reporting module (Phase 2).

## Verification (2026-12-01)

* `services/ledger/tests/test_coa.py` — template loads; 283 accounts, 51 Core; class mapping;
  suspense; memorandum and unknown codes refused; seven kinds of broken template refused; changed
  workbook refused.
* `services/ledger/tests/test_api.py::test_master_template_accounts_are_created_and_clearing_posts`
  — against PostgreSQL 16: 53 accounts (Core + 22205 + 22206) created through the Ledger Service;
  a card sale drafted to `22205` and posted with reviewer approval.
* Migration 0007 upgrade and downgrade run on PostgreSQL 16; downgrade refused while a clearing
  account exists. Full API and Ledger test suites pass.

## Implementation note: opening balances (2026-12-18)

* The trial-balance rules (`parse_trial_balance_csv`, `build_opening_plan`) live in
  `azinco_common.opening_balances`, shared by the API and the Ledger Service, so both apply the
  same checks. `azinco_ledger.opening_balances` is a thin wrapper that turns the plan into a
  ledger `DraftIn`.
* `POST /api/v1/onboarding/opening-balances` (CSV: Client GL code, Client account name, Debit,
  Credit) maps each line through the stored client mapping to the entity's ledger accounts and
  refuses the file, listing every problem in `errors`, when an amount is invalid, a line has both
  sides, an account is unmapped or missing, or debits and credits differ. A difference is never
  posted to suspense. Reviewer warnings are returned for profit-or-loss balances, clearing
  balances and balances on the opposite side.
* The upload is stored as received (text and SHA-256) in `app.opening_balance_uploads`
  (migration 0010) and is the `document_id` of every opening journal line. The app role may change
  only `status` and `journal_id` and may not delete rows.
* The Ledger Service then creates a **draft** journal (`source = opening`). Posting needs the
  Reviewer of Record's approval (BS §8.7). A newer upload discards the earlier draft; after an
  opening journal is posted, uploads are refused and corrections go through reversal.
* `GET /api/v1/onboarding/opening-balances` returns the latest upload, its checks, and the
  journal's status and lines.

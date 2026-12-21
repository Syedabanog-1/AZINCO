# rule-packs

Governed jurisdiction rule-pack sources: `rule-packs/{cc}/{bookkeeping|tax}/{version}.yaml`
(Base Standard §6.6; ADR-0008; schema in `packages/rule-engine`).

**Empty on purpose.** Content is added only from official, current sources with citations and
effective dates, approved by the Reviewer of Record (GAP-TAX-01..05 in the blueprint).

## Adding a pack (lifecycle, blueprint §2.11)

1. Create the file at its canonical path with `status: draft`. Every rule needs `citations`
   (source title, reference, section, retrieved date). Decimals are quoted strings (`"0.17"`).
2. Add `tests:` for every decision table (`kind`), including boundary cases.
3. `python -m azinco_rules check rule-packs` must print `RULE-PACKS-OK`.
4. Reviewer (+ local adviser) approve the content → `testing`; golden-set comparison → the Reviewer
   and Platform Admin move it to `provisional` (owner and `review_due` required). Provisional output
   always goes to human review. `active` only after accuracy targets are met on real work.
5. A published version is never edited: changes create a new version; the old one gets
   `effective_to` and later `retired`.

The check refuses any gated pack (`testing` and later) with a missing citation, owner, review date,
an untested table or a failing test.

## Chart of accounts templates (`rule-packs/coa/`)

`coa/<template>/<version>/` holds a chart-of-accounts template (BS §6.2, ADR-0017): the workbook as
provided (`source/`), `accounts.csv` exported from it by `coa/import_xlsx.py`, and `template.json`
(provider, date, status, source SHA-256, ledger-class mapping, suspense codes). The Ledger Service
validates a template on every load (`azinco_ledger.coa.load_template`) and refuses it on any error.
A published version is never edited; changes come as a new workbook and a new version folder.

A workbook returned with changes is first checked with
`python rule-packs/coa/compare_workbook.py <version-dir> <received.xlsx>`: it lists every changed
cell and any template rule the received file breaks. The new version is then built with
`derive_version.py` from `changes.json` (new accounts, name changes, posting notes, profile rules)
and exported with `import_xlsx.py`; the received file is kept unchanged under `<version>/received/`.

## KYC document packs (`rule-packs/kyc/`)

`kyc/documents/<version>/pack.json` lists, per jurisdiction and client type, the documents a client
provides before acceptance, which parties need identity documents, the beneficial-ownership test
and the recency limits (BS §9.6; ADR-0021). The API validates the pack on load and refuses it on any
error. A pack is used for real clients only when the ACTIVE version of policy KYC-02 names its id,
version and SHA-256 (ADR-0020); until then checklists report `production_ready = false`. A published
version is never edited: changes come as a new version folder.

## Client risk and sanctions screening packs (`rule-packs/kyc/risk/`, `rule-packs/kyc/sanctions/`)

`kyc/risk/<version>/pack.json` holds the client risk factors, points per answer, bands, review
periods and mandatory escalations (ADR-0022); `kyc/sanctions/<version>/pack.json` holds the
sanctions sources and the name-matching settings (ADR-0023). Both are used for real clients only
when the matching policies (RISK-01 to RISK-03, SAN-01) are ACTIVE and name the pack's SHA-256.
The sanctions list files themselves are never stored in the repository (`.data/` is ignored);
they are imported with `docs/runbooks/sanctions-list-import.md`.

## Engagement letter templates (`rule-packs/engagement/`)

`engagement/letter/<version>/template.json` holds the wording of the engagement letter (Base
Standard §9.1, §9.3, §9.4, §9.5, §5.3; ADR-0025): every §9.1 clause as a section, the delivery-mode,
payment-model and funds-handling options, the services and their deliverables, and per jurisdiction
the governing law and dispute forum. The API validates it on load (every clause present, every
placeholder known) and stamps each letter with the template's SHA-256. Status `draft` until policy
ENG-01 is active and names that SHA-256 (counsel and founder). A published version is never edited:
changes come as a new version folder and a new ENG-01 version.

## Task completeness checklists (`rule-packs/tasks/`)

`tasks/checklist/<version>/pack.json` lists, per service, the source records a task needs (Base
Standard §9.5; ADR-0026): each item says for which services it is required or optional. A task's
checklist is the union over its services, fixed when the task is created and stamped with the
pack's SHA-256. Status `draft` until the Reviewer of Record approves the list. A published version
is never edited: changes come as a new version folder.

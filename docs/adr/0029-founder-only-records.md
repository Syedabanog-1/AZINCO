# ADR-0029: Founder-only encrypted company registration number

| Field | Value |
|---|---|
| Status | Proposed (implemented 2027-01-02, migration 0022) |
| Date | 2027-01-02 |
| Base Standard | §12 (encryption, access control, audit trail) |
| Related | ADR-0006 (authentication, MFA), ADR-0012 (audit), ADR-0020 (policy approvals) |
| Label | [Source] encryption, access control and audit; [Recommended] the design below |

## Context

AZINCO's registration number must be stored encrypted and be readable by the Founder only. For an
individual, the Federal Board of Revenue uses the 13-digit CNIC as the registration number
(https://www.fbr.gov.pk/registration-procedures/51147/71148/), so the number is treated as
sensitive identity data.

## Decision

1. **The number is never in code, `.env`, documents, tests or logs.** The Founder types it on
   `/admin/company-record`.
2. **Encryption in the application:** AES-256-GCM with its own key, `AZINCO_FOUNDER_DATA_KEY`. The
   record kind and the Founder's user id are authenticated with the value. The database accepts only
   text in the encrypted format.
3. **One designated account.** `app.founder` holds one row, written by the operator command
   `python -m azinco_api.founder.designate` with the schema owner's credentials. The account needs a
   confirmed e-mail address and MFA. No screen or API route can appoint a Founder. A Platform Admin
   receives 404.
4. **Database rules.** Row-level security shows the record to the Founder's account only. The worker
   (AI agents), ledger, audit and read-only roles have no grant.
5. **Fresh authenticator code** for every save and every view. Five wrong codes lock the record for
   15 minutes. The screen hides the number after 30 seconds or when the page is left.
6. **Audit.** Designation, saves, views and refused codes are recorded, without the number.
7. **Replacing the Founder** removes the stored record, which is bound to the earlier account.

## Limits

* A person who controls the server holds both the key and the database, and could decrypt the value.
  In production the key belongs in Secret Manager with access limited and logged (ADR-0013).
* A lost key cannot be recovered: the Founder enters the number again.
* The command's `--email` names an account; the operator must confirm that it is the Founder's.

## Verification

`services/api/tests/test_founder_records.py`: other accounts and a Platform Admin refused, lockout,
no number in the audit trail or in errors, plain text refused by the database, role grants.

# ADR-0019: Document upload, virus scan, storage and download

| Field | Value |
|---|---|
| Status | Accepted (implemented 2026-12-18, Phase 1 Step 1.2) |
| Date | 2026-12-18 |
| Base Standard | §4.2(4) (scan every upload before processing; tenant-scoped storage), §6.3 (document types), §6.4(2) (exact duplicates by hash), §10.1 (drag-and-drop upload), §12 (encryption, signed time-limited downloads, audit) |
| Related | Blueprint §2.10 (ingestion pipeline), §3 (documents API), ADR-0003 (RLS), ADR-0012 (audit store); threat model T5 |
| Label | [Source] scan before processing, tenant-scoped keys, hash de-duplication, signed downloads; [Recommended] everything marked so below |

## Context

Clients upload invoices, receipts, statements and spreadsheets. A file must never be opened by
anyone, or reach OCR or an agent, before ClamAV has passed it. Files are large compared to API
requests, so the browser should send them straight to object storage, while the API keeps control
of where they go, how big they are, and what happens next.

## Decision

### Flow

1. `POST /api/v1/tenants/{t}/documents` (`document:upload`). The API checks the file name, type
   (allowlist), size and the SHA-256 that the browser computed, inserts `app.documents` as
   `pending_upload`, and returns a **signed S3 POST form** [Recommended over the blueprint's signed
   PUT]: the form fixes the key `t/{t}/incoming/{id}`, the content type and the **exact size**
   (`content-length-range`), and expires after `AZINCO_UPLOAD_URL_TTL_SECONDS` (300 s). With a signed
   PUT the size cannot be enforced by storage.
2. The browser posts the file directly to storage (the API never carries upload bytes). Storage
   allows that origin only (`MINIO_API_CORS_ALLOW_ORIGIN`).
3. `POST .../{id}/complete` (`document:upload`). Under a row lock the API:
   * server-side copies the upload to `t/{t}/documents/{id}` — a key no browser can write — with
     encryption when `S3_SSE` is set, then removes every version of the upload;
   * streams that copy through clamd (`INSTREAM`) while computing the server SHA-256 and keeping the
     first 8 KiB;
   * records one outcome, in this order: virus → `quarantined`; size, hash or content type that does
     not match the declaration → `rejected` (`size_mismatch`, `hash_mismatch`, `type_mismatch`,
     `upload_missing`); otherwise `clean`, with `duplicate_of` set to the earliest clean document of
     the tenant with the same hash.
   * Scanner or storage down → `scan_failed`, HTTP 503 `scan_unavailable`; `complete` may be called
     again. **Fail-closed**: only clamd's literal `OK` reply makes a file clean.
4. `POST .../{id}/download-link` (`document:read`): a signed GET link for the scanned copy (pinned
   to its version) with `Content-Disposition: attachment`, valid `AZINCO_DOWNLOAD_URL_TTL_SECONDS`
   (60 s), only for `clean` documents. POST rather than the blueprint's GET [Recommended]: issuing a
   link is an audited act and must not be triggered by prefetching.

Every step writes an audit event in the same transaction (`document.upload_started`,
`document.scanned`, `document.download_link_issued`).

### Why the scan reads a copy

The upload form stays valid for minutes. If the API scanned the uploaded key in place, a client
could post a second file to the same form after the scan and replace a clean file with a bad one.
Copying first means the scanned object is one only the API writes; re-using the form afterwards
changes only the incoming key, which nothing reads (test
`test_upload_form_cannot_replace_the_scanned_file`).

### Database rules (migration 0013, `app.documents`)

* RLS ENABLE + FORCE with the tenant policy; other tenants' documents are 404.
* CHECK: `upload_key = 't/' || tenant_id || '/incoming/' || id` and the same for `object_key`.
* CHECK: `clean` needs the scan engine, scan time and `sha256 = declared_sha256`; `quarantined`
  needs the signature; `rejected` needs a reason; `duplicate_of` only on clean rows, and a
  composite FK keeps it inside the same tenant.
* Trigger: a document in `clean`, `quarantined` or `rejected` can never change again (a quarantined
  file can never be released by the application).
* Grants: the app role may INSERT, SELECT, and UPDATE only the scan-result columns; no DELETE.

### Limits [Recommended], configurable

| Setting | Default | Why |
|---|---|---|
| Accepted types | PDF, PNG, JPEG, TIFF, CSV, XLSX | The §6.3 records arrive as PDFs, scans/photos and spreadsheet exports. Office macros formats (`.xls`, `.xlsm`, `.docx`) are not accepted. |
| `AZINCO_UPLOAD_MAX_BYTES` | 20 MiB | Below ClamAV's default stream limit, so large files are never passed unscanned. |
| Upload form lifetime | 300 s | Blueprint §2.10 (5 minutes). |
| Download link lifetime | 60 s | Enough to start a download; a leaked link is useless quickly. |

Type is checked three times: extension against declared type (API), declared type against the
allowlist (API and database CHECK), and the file's first bytes against the declared type after
upload (sniffing; an HTML or SVG page is never accepted as CSV).

### Encryption at rest

`S3_SSE` (`AES256` or `aws:kms`, optional `S3_SSE_KMS_KEY_ID`) is applied to the stored copy. It is
**required outside local and CI** (settings refuse to start). Locally it is empty: the MinIO
container has no key service **[MOCK]**. Per-tenant envelope keys remain an open follow-up
(ADR-0007).

## Consequences

* The scan runs inside the `complete` request (a few seconds for 20 MiB) [Recommended for Phase 1].
  When the ingestion worker arrives (Step 1.8), `complete` will enqueue `doc.scan` instead and the
  same scanner module moves into the worker; the database rules do not change.
* A file that fails to arrive or is rejected stays recorded; orphaned objects under `incoming/` (a
  form re-used after completion) need a lifecycle rule in the managed bucket — follow-up.
* Notifying the reviewer of a quarantined file is logged only (`document.quarantined` warning) until
  the Communication Agent exists (Phase 3).
* Documents are not yet tied to a task: `purpose` (`bookkeeping`, `kyc`, `opening_balances`,
  `general`) groups them until Step 1.5 adds tasks.

## Verification

* `tests/test_documents_unit.py`: allowlist, name cleaning (property test), content sniffing,
  clamd framing, hashing in one pass, fail-closed reply parsing.
* `tests/test_documents_api.py` (real PostgreSQL, MinIO, ClamAV in `api-test`): EICAR quarantined
  and never downloadable; another tenant gets 404; expired link refused by storage; storage refuses
  a file larger than declared; hash and type mismatches rejected; duplicates linked; the form cannot
  replace a scanned file; database CHECKs, trigger and grants.

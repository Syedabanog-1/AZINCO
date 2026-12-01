# Runbook: Google Cloud project setup — AZINCO

| Field | Value |
|---|---|
| Status | Ready to execute once Google approves the project-limit increase (requested 2026-11-30) |
| Decisions | ADR-0013 (Google Cloud, `europe-west2`), ADR-0010 (Document AI OCR), ADR-0007 (keys), ADR-0009 (FX) |
| Base Standard | §12 (security, least privilege, encryption, backups), §11.2 (infrastructure) |
| Scope now | **Stage A** — OCR trial on synthetic golden sets only. Stages B–C are created later, each with its own approval |

Rules for every step: least privilege; no downloadable service-account keys; no real client data
until counsel's review (GAP-LEG-03); every change made by a named human and visible in Cloud Audit
Logs; nothing is shared publicly.

## 1. Project

| Setting | Value |
|---|---|
| Project name | `AZINCO Dev` |
| Project ID | `azinco-dev` (if taken, `azinco-dev-<4 digits>`; the ID cannot be changed later) |
| Organization | None (personal account) — move under a Google Workspace / Cloud Identity organization before production |
| Labels | `app=azinco`, `env=dev`, `owner=founder` |
| Billing | Billing account created and linked by the Founder or Technical Lead (payment details entered by them) |
| Budget alert | Budget on the project with e-mail alerts at 50%, 90% and 100% of the monthly amount the Founder sets |
| Production | Separate project `azinco-prod` later; dev and prod never share resources |

## 2. APIs to enable

| Stage | API | Service name |
|---|---|---|
| A | Cloud Document AI API | `documentai.googleapis.com` |
| A | IAM Service Account Credentials API (for impersonation) | `iamcredentials.googleapis.com` |
| B | Secret Manager | `secretmanager.googleapis.com` |
| B | Cloud Key Management Service | `cloudkms.googleapis.com` |
| B | Cloud Storage | `storage.googleapis.com` |
| C | Cloud Run Admin | `run.googleapis.com` |
| C | Cloud SQL Admin | `sqladmin.googleapis.com` |
| C | Memorystore for Redis | `redis.googleapis.com` |
| C | Artifact Registry | `artifactregistry.googleapis.com` |

## 3. Stage A — OCR trial (now)

| Resource | Setting |
|---|---|
| Document AI processor | Type **Enterprise Document OCR**; name `azinco-ocr-trial`; region `europe-west2` (London). If the single region is not yet granted to the project, request access through Google's Document AI single-region form; do not fall back to `eu` without Reviewer + counsel approval (ADR-0010) |
| Service account | `azinco-ocr-trial@<project-id>.iam.gserviceaccount.com`, display name "AZINCO OCR trial" |
| Role on the project | **Document AI API User** (`roles/documentai.apiUser`) — nothing else |
| Who may use it | Technical Lead's Google account gets **Service Account Token Creator** on *this service account only* (not on the project) |
| Keys | **No JSON key is created.** Local runs use impersonation (below). This removes the risk of a leaked key file |

Local configuration (developer machine):

```
gcloud auth application-default login --impersonate-service-account=azinco-ocr-trial@<project-id>.iam.gserviceaccount.com
```

`.env` (never committed): `AZINCO_DOCAI_PROJECT_ID=<project-id>`, `AZINCO_DOCAI_LOCATION=europe-west2`,
`AZINCO_DOCAI_PROCESSOR_ID=<id shown on the processor page>`, `AZINCO_DOCAI_LANGUAGE_HINTS=ur,en`.
Leave `GOOGLE_APPLICATION_CREDENTIALS` empty when using impersonation.

Run: `python -m azinco_worker.ocr trial goldens/sets/invoices-synthetic-ur/v1 --engine google-docai --out report.json`

## 4. Stage B — security baseline (before any `dev` deployment)

| Resource | Setting |
|---|---|
| Cloud KMS key ring | `azinco-dev`, location `europe-west2`; keys `data` (storage, Cloud SQL — CMEK) with 90-day rotation |
| Secret Manager | Secrets for DB role passwords, ledger service tokens, MFA encryption key, model-provider keys; replication: user-managed, `europe-west2` only |
| Cloud Storage | Buckets `azinco-dev-documents`, `azinco-dev-archive` in `europe-west2`; uniform bucket-level access; public access prevention enforced; CMEK; versioning on; object retention lock on `archive` |
| Audit | Data Access audit logs on for Document AI, Secret Manager, KMS and Storage |

## 5. Stage C — runtime (Phase 1, after the Phase 0 exit gate)

Cloud Run services `web`, `api`, `worker`, `ledger` (ledger: internal ingress only); Cloud SQL for
PostgreSQL 16 with `pgvector`, private IP, automated backups and point-in-time recovery in
`europe-west2`; Memorystore for Redis; Artifact Registry in `europe-west2`. One runtime service
account per service, each with only the roles that service needs. Created through Terraform, not by
hand, so the setup can be reviewed and repeated.

## 6. Who does what

| Step | Founder / Technical Lead | Assistant (with approval per step) |
|---|---|---|
| Project-limit increase, billing account, card details | ✔ | — |
| Create project, labels, budget | Approves | Performs |
| Enable APIs, create processor, service account, role bindings | Approves | Performs |
| Single-region access form | Approves before submit | Fills |
| `gcloud` login and `.env` on the developer machine | ✔ | Provides commands |

# ADR-0013: Hosting and region — Google Cloud, London (`europe-west2`)

| Field | Value |
|---|---|
| Status | **Decided by Founder 2026-11-30 (DEC-10)** — counsel review (GAP-LEG-03) required before any real client data |
| Date | 2026-11-18 (decided 2026-11-30) |
| Base Standard | §12 (privacy laws per jurisdiction, data residency, backups), §11.2 (Docker, CI/CD), §13 (RTO 4h / RPO 15m, indicative) |
| Gaps | GAP-OPS-02 (regions / data residency) — resolved for PK + UK; GAP-LEG-03 (privacy obligations) — open |
| Label | [Founder decision] for provider and region; [Recommended] for the service mapping |

## Decision

| Item | Choice |
|---|---|
| Provider | **Google Cloud** |
| Primary region | **`europe-west2` (London, UK)**. The decision brief wrote "eu-west-2", which is the AWS name; the Google Cloud name is `europe-west2` |
| Containers | Cloud Run: `web`, `api`, `worker`; `ledger` with **internal-only ingress** (ADR-0016) |
| Database | Cloud SQL for PostgreSQL 16 with `pgvector`, private IP, automated backups + point-in-time recovery. RLS and DB roles unchanged (ADR-0003, ADR-0015) |
| Queue / cache | Memorystore for Redis (ADR-0005) |
| Object storage | Cloud Storage with customer-managed keys (replaces MinIO outside local dev; ADR-0014 stays for local) |
| Keys and secrets | Cloud KMS (ADR-0007) and Secret Manager; `.env` only for local dev |
| OCR | Document AI processor in `europe-west2` (ADR-0010) |
| Backups and replicas | Stay in `europe-west2` (UK). Any second region needs a new decision |
| Edge | Cloudflare or Cloud CDN for static assets so Pakistani users get low latency; API responses are not cached |
| Local development | Unchanged: Docker Compose with synthetic data only |

## Why
* **First international market is the UK (DEC-01).** Keeping UK client data in a UK region avoids
  a restricted transfer for that market.
* **One region first, more only on demand.** This is the simplest option in the original
  comparison. `tenants.data_region` already exists, so a tenant can later be placed in another
  region if a client or a law requires it.
* **Managed services cover the Phase 0 design**: PostgreSQL + pgvector, Redis, KMS, encrypted object
  storage and container hosting, all in one region.

## Legal and technical facts behind the decision (checked 2026-11-30)
* **UK GDPR** does not require data to stay in the UK. A restricted transfer outside the UK must be
  covered by UK adequacy regulations, appropriate safeguards, or an exception. Hosting UK client data
  in London means no restricted transfer is needed for that market.
* **Pakistan** has not yet enacted a specific data-protection law. The Personal Data Protection
  Bill is a draft. Under the draft, critical personal data may only be processed on servers in
  Pakistan, and other personal data may go abroad only to a country with an adequate legal
  framework. Counsel must confirm the position for Pakistani tenants (GAP-LEG-03).
* **Region name.** Google Cloud's London region is `europe-west2`. London is in the UK, not the EU,
  so all data and backups stay in the UK region.
* **Document AI** offers limited single-region support in `europe-west2`, so OCR can run in the
  same region (ADR-0010).

## Sources
* ICO, "A brief guide to international transfers" (UK GDPR transfer rules):
  https://ico.org.uk/for-organisations/uk-gdpr-guidance-and-resources/international-transfers/international-transfers-a-guide
* DLA Piper, Data Protection Laws of the World — Pakistan: https://www.dlapiperdataprotection.com/?c=PK
* Chambers, Data Protection & Privacy 2026 — Pakistan:
  https://chambers.com/practice-guides/guides/data-protection-privacy-2026/pakistan/law-and-practice
* Google Cloud, Document AI regional and multi-regional support:
  https://docs.cloud.google.com/document-ai/docs/regions

## Consequences and risks
* **Pakistani tenants' data is stored in the UK.** If the Pakistani law is enacted and client
  financial data is classed as "critical", Pakistani tenants may need in-country hosting. Mitigation:
  keep `data_region` per tenant and keep infrastructure as code so a second region can be added.
* Counsel must confirm cross-border processing for Pakistani clients and the data-processing terms
  with Google before any real client data (GAP-LEG-03). The engagement letter's data-processing
  clause (BS §9.1) names the hosting country.
* New work in Phase 1: Terraform for the GCP project (network, Cloud SQL, Memorystore, buckets,
  KMS, Cloud Run, Secret Manager), CI deploy to `dev` and `staging`, and restore drills against the
  indicative RTO/RPO. A monthly cost estimate goes to the Founder before `staging` is created.
* Until `dev` exists, everything still runs locally in Docker with synthetic data only.

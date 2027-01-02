# ADR-0028: Orchestrator graph v1 and the Document Ingestion Agent

| Field | Value |
|---|---|
| Status | Proposed (Steps 1.8a and 1.8b implemented 2027-01-02, migration 0023; model is **[MOCK]**) |
| Date | 2027-01-02 |
| Base Standard | §5.1 (no processing before the advance), §7.3(1) (Supervisor), §7.3(3) (Ingestion Agent), §8.1 (code calculates), §8.3 (step contract), §8.5 (failure handling), §8.8 (every item to the Reviewer), §12 |
| Related | ADR-0002 (LangGraph), ADR-0004 (Model Gateway), ADR-0010 (OCR engine), ADR-0019 (uploads), ADR-0026 (task states) |
| Label | [Source] the controls listed above; [Recommended] the design below |

## Context

Uploaded documents are scanned and stored (ADR-0019) and tasks carry a payment state (ADR-0026).
The next step reads a document into fields that carry evidence, without letting a model supply a
figure.

## Decision

1. **One graph run per document**, thread id `tenant:task:document`:
   `gate → read_pages → extract → human_review`, with `manual_entry` for failures. Code:
   `services/worker/azinco_worker/ingestion/`.
2. **Supervisor gate.** The task state is read from the system of record. Only `in_escrow` ("In
   Escrow (Work Active)") passes. A test keeps this list equal to the API's state machine.
3. **The model proposes text, never values.** It returns what is printed. Code then looks for that
   text among the words the OCR engine found and takes the value, page and box from those words.
   Text that is not on the page gives no value and raises `evidence_missing`.
4. **Two readings of header fields.** Fixed rules and the model are compared. If they differ, the
   rules value is kept and `readings_conflict` is raised.
5. **Arithmetic is checked with Decimal** (line: quantity × unit price; lines against the total).
   A difference raises a flag; a printed figure is never corrected.
6. **Prompt injection.** The protection is structural: fenced data, strict output schema, evidence
   check, human decision. In addition, instruction-like wording raises
   `suspected_prompt_injection` for the Reviewer. The wording list cannot be complete.
7. **Failures** (§8.5). OCR is retried once, and invalid model output once. After that, or when the
   budget is used up, a person enters the values and the document becomes a golden-set candidate.
   A provider outage is raised; `retry()` continues from the last checkpoint.
8. **Every document waits for a person** (§8.8). There is no automatic acceptance and no tool that
   reaches the ledger. A decision is checked before the run resumes; one that cannot be applied
   leaves the run waiting.
9. **Checkpoint content.** OCR text goes to an artefact store under a tenant-scoped key. The
   checkpoint keeps that key and the extracted fields with their short source text. Audit events
   carry identifiers and outcomes only.

## Queue, storage and database (Step 1.8b)

10. **Queue in PostgreSQL.** `app.ingestion_runs` is filled by the database in the same transaction
    that moves a task to In Escrow (Work Active), or attaches a document to such a task. So a
    document cannot be queued before the advance, and a committed change cannot lose its job. The
    worker claims runs with `FOR UPDATE SKIP LOCKED` and a 15-minute lease. Trouble is retried with
    growing waits; after five attempts the run is `failed`. This differs from the planned Redis
    Streams (ADR-0005, PI §9): a stream would need this table anyway to be safe. Redis stays
    available for higher volume. **Needs the Founder's approval with this ADR.**
11. **The worker role has no write right on tables.** It has two functions: claim a run, and report
    the result of a run whose lease it holds. The database checks the file hash and refuses a value
    without evidence. `app.extractions` and `app.extraction_fields` cannot be changed or deleted.
12. **Files.** The stored file must match the scanned hash. PDF pages (up to 50, 200 dpi) and images
    become page images; files outside the limits go to manual entry. OCR text is stored under
    `t/{tenant}/derived/`.
13. **The process refuses to start with the [MOCK] model outside local and CI.**
14. **Documents already attached to a task in progress before migration 0023 are not queued.** They
    are queued when the task next returns to In Escrow (Work Active), or when attached again.

## Measured result

Set `invoices-synthetic/v1` (100 synthetic English invoices), Tesseract 5.3.4, **[MOCK] model**.
Report: `goldens/baselines/invoices-synthetic-v1.ingestion-tesseract-mock.json`.

| Metric | Result |
|---|---|
| Header field accuracy | 0.996 overall: clean 1.0, noisy 0.98, adversarial 1.0 |
| Reported values with page and box | 1.0 |
| Injection documents flagged | 1.0, no false flag |
| Totals-mismatch documents flagged | 1.0, 2 false flags on noisy pages |

The [MOCK] model uses the same fixed patterns as the rules reader, so the two readings are not
independent here. These figures test the pipeline. They are **not** evidence of the quality of a
real model or of results on real documents, and they do not meet the Phase 1 exit gate.

## Open items

| ID | Item | Step |
|---|---|---|
| — | Virus scan moved from the upload request to the worker (ADR-0019) | After 1.8c |
| 1.8c | Review screen for extractions and manual entry, with licence and MFA checks in the API | 1.8c |
| 1.8d | First real provider behind the gateway, run on the golden sets | Needs a model key in `.env` and provider data terms |
| — | Google Document AI trial (DEC-09) and the Urdu sets through this graph | Needs Google credentials |
| — | `duplicate` flag | 1.9 |
| — | Long digit runs (9 or more) are masked before the model; only the rules reading can find such invoice numbers | 1.8d |

## Verification

`services/worker/tests/test_ingestion.py`: gate, tenant isolation, invented and conflicting
figures, a model that obeys an injection, arithmetic, corrections, manual entry, provider outage,
and a crash test on PostgreSQL. `services/worker/tests/test_ingestion_service.py`: page limits and
reporting. `services/api/tests/test_ingestion_queue.py`: queueing, leases, evidence, grants and
tenant isolation in the real database.

```
python -m azinco_worker.ingestion goldens/sets/invoices-synthetic/v1 --out report.json
```

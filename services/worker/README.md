# services/worker — Model Gateway + LangGraph graphs

Background workers for the agent pipeline (Base Standard §7, §8). **No agent writes the posted
ledger**: agents propose, deterministic services calculate, humans approve.

## Model Gateway (`azinco_worker.gateway`, ADR-0004)

Agents call `ModelGateway.complete(ModelRequest, OutputModel)`, never a provider SDK.

* Routes each agent to a provider/model by configuration (`routes`), so OpenAI / Anthropic /
  Gemini can be swapped and compared. Phase 0 ships only the **[MOCK]** provider (deterministic,
  offline). Real providers are added in Phase 1 behind the same `Provider` protocol.
* Document text is **data**: masked (emails, 9+ digit numbers such as CNIC/IBAN/card/account) and
  fenced in `<untrusted_document>`; a document cannot close the fence (prompt-injection defence).
* Output must validate against the caller's Pydantic model (extra fields rejected — a model cannot
  smuggle figures in); one retry, then `OutputValidationError`.
* Per-run call/token **budget**; every call produces a `CallRecord` (agent, task, provider, model,
  tokens, latency, attempts, outcome, masked count — no prompt text) for audit.

## Review graph (`azinco_worker.graph`, ADR-0002)

`START → prepare → human_review (interrupt) → END`. `prepare` gets a categorisation **proposal**;
`human_review` pauses with `interrupt()` for **every** item (§8.8) and resumes only with a validated
`ReviewDecision`. Checkpoints go to PostgreSQL schema `agent_state` (migration 0006) as role
`azinco_worker`, which cannot write `app`, `ledger` or `audit`. Thread ids are tenant-prefixed.

Proven by tests: a child process reaches the interrupt and is killed with `os._exit(1)`; a fresh
process resumes from PostgreSQL and finishes **without calling the model again**.

## Document Ingestion Agent (`azinco_worker.ingestion`, ADR-0028, Step 1.8)

`gate → read_pages → extract → human_review`, one run per document. The gate refuses to read
anything unless the task is in a processing state. The model (**[MOCK]** for now) proposes printed
text; code finds it on the page, parses it and checks the arithmetic. Failures go to manual entry,
and every document waits for a person.

`python -m azinco_worker.ingestion.service` is the worker process (compose service `worker`): it
claims queued documents, reads them and stores the extraction. Review screens follow in Step 1.8c.

```
python -m azinco_worker.ingestion goldens/sets/invoices-synthetic/v1 --out report.json
```

## OCR trial harness (`azinco_worker.ocr`, ADR-0010, DEC-09)

Renders synthetic golden-set documents (English, and Urdu in Naskh / Nastaliq) as page images,
runs an `OcrEngine` (Tesseract self-hosted, or **[MOCK]**), reads fields with fixed rules and reports field accuracy, character error rate,
evidence-locatable rate and latency. Cloud engines are added only after the Owner approves the
DEC-09 trial. Synthetic data only.

```
python -m azinco_worker.ocr trial goldens/sets/invoices-synthetic/v1 --engine tesseract --out r.json
```

## Tests

`docker compose ... --profile test run --rm worker-test` → `WORKER-TESTS-OK`.

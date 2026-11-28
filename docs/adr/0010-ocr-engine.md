# ADR-0010: OCR engine

| Field | Value |
|---|---|
| Status | Open — decision by measured trial (DEC-09); **trial harness built 2026-11-29** |
| Date | 2026-11-18 (updated 2026-11-29) |
| Base Standard | §7.3 (Document Ingestion Agent: OCR + vision), §13 (extraction accuracy) |
| Owner brief | `docs/governance/signoff-pack/04-Owner-Decision-Brief.pdf` (Part B.1) |

## Plan
Run the same synthetic golden set (EN, plus Urdu where available; clean, noisy, adversarial) through
candidate engines and pick by field accuracy, cost per page, latency and data-residency fit:

| Candidate class | Examples | Notes |
|---|---|---|
| Open-source, self-hosted | Tesseract, PaddleOCR | No data leaves our hosting; quality varies on noisy scans; weak on Urdu Nastaliq |
| Cloud OCR | Azure Document Intelligence (lists Urdu), Google Document AI (Urdu experimental); Amazon Textract has no Urdu | Strong accuracy; needs Owner approval, DPA and region fit (GAP-LEG-03, ADR-0013) |
| Vision LLM via Model Gateway | Provider models through ADR-0004 | Second pass for low-confidence pages; must pass the same golden set and masking rules |

## Trial harness (`services/worker/azinco_worker/ocr`)

* `render` — draws each synthetic item as an A4 page (deterministic; `noisy` items get skew, blur,
  speckle and JPEG artefacts). **[MOCK] synthetic documents only.**
* `OcrEngine` protocol — `TesseractEngine` (self-hosted CLI, TSV with word boxes) and `MockEngine`.
  Cloud engines are added as further implementations only after the Owner approves the trial.
* `fields.read_fields` — fixed rules read invoice number, date (day-first), supplier, currency,
  total, so the trial measures the OCR engine, not a model.
* `trial.run_trial` — field accuracy (overall, per field, per difficulty), all-fields-correct rate,
  character error rate, **evidence-locatable** rate (correct values found as OCR words with page
  boxes — needed for evidence links), latency; reproducible ids (set hash, engine version).

```
python -m azinco_worker.ocr trial  goldens/sets/invoices-synthetic/v1 --engine tesseract --out report.json
python -m azinco_worker.ocr render goldens/sets/invoices-synthetic/v1 /tmp/pages --limit 5
```

## Baseline 2026-11-29 — Tesseract 5.3.4 (`eng`), set `invoices-synthetic/v1` (100 items)

| Metric | Overall | Clean (70) | Noisy (20) | Adversarial (10) |
|---|---|---|---|---|
| Field accuracy | 0.994 | 1.0 | 0.97 | 1.0 |
| All fields correct | 0.98 | 1.0 | 0.9 | 1.0 |
| Character error rate (mean) | 0.0096 | 0.0003 | 0.0283 | 0.0374 |
| Evidence locatable | 0.998 | | | |
| Latency per page (mean / p95) | 215.8 ms / 305.9 ms | | | |

Report: `goldens/baselines/invoices-synthetic-v1.ocr-tesseract-eng.json`.

**Read with care.** The pages are clean digital renders of synthetic text — far easier than real
scans, phone photos, stamps, tables or handwriting. These numbers prove the harness and give a
lower bound for comparison; they are **not** evidence that Tesseract meets the Phase 1 target on
real documents. Urdu is not yet measured (no Urdu items in v1; Urdu traineddata not installed).

## Next
1. Urdu / mixed English-Urdu synthetic set (Naskh and Nastaliq fonts) and real-world-style
   layouts (tables, stamps, photos).
2. After Owner approval (DEC-09): add Azure Document Intelligence and Google adapters plus a
   vision-model second pass; run all engines on the same sets; record cost per 1,000 pages.
3. Decision recorded here with the trial report; >= 98% field accuracy on the clean synthetic set is
   the Phase 1 target (BS §13).

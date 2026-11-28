# ADR-0010: OCR engine

| Field | Value |
|---|---|
| Status | Open — decision by measured trial (DEC-09); **trial harness + English and Urdu baselines 2026-11-29** |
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
scans, phone photos, stamps, tables or handwriting. These numbers prove the harness and are an
optimistic reference point (real documents will score lower); they are **not** evidence that Tesseract meets the Phase 1 target on
real documents.

## Urdu baseline 2026-11-29 — Tesseract 5.3.4 (`urd+eng`), set `invoices-synthetic-ur/v1` (60 items)

Synthetic Pakistani bills: Urdu labels and supplier names, Western digits, PKR; drawn with the
OFL Noto Naskh Arabic and Noto Nastaliq Urdu fonts (`goldens/fonts`), shaped with HarfBuzz.

| Slice | Items | Field accuracy | All fields correct | Character error rate |
|---|---|---|---|---|
| Overall | 60 | 0.447 | 0.217 | 0.299 |
| Naskh — all | 34 | 0.788 | 0.382 | 0.132 |
| Naskh — clean, Urdu labels | 15 | 0.907 | — | — |
| Mixed — English labels, Urdu supplier (Naskh) | 10 | 0.72 | 0.20 | — |
| **Nastaliq — all** | 26 | **0.0** | **0.0** | **0.516** |
| Noisy (Naskh + Nastaliq) | 14 | 0.271 | 0.143 | 0.341 |

Report: `goldens/baselines/invoices-synthetic-ur-v1.ocr-tesseract-urd-eng.json`.
Language order `eng+urd` gave the same field accuracy (0.45) with a worse character error rate.

**Finding.** Open-source Tesseract cannot read Nastaliq — the script most Urdu print uses — and
misreads Latin tokens (invoice numbers, "PKR", "From") inside Urdu pages. This matches published
research (Tesseract weakest on Nastaliq) and means a self-hosted Tesseract-only design cannot meet
the Phase 1 target for Pakistani Urdu documents. The DEC-09 trial must test cloud OCR and the
vision-model second pass on this set before a choice is made; until then Urdu pages go to manual
entry by staff (BS §8.5).

The reader handles right-to-left lines emitted in visual order ("PKR 162575.32 کل رقم:"),
invisible direction marks, Urdu/Arabic-Indic digits and Arabic letter forms, so the remaining
misses are OCR errors (dropped lines, wrong characters), not parsing errors. A Tesseract run
that returns no TSV now fails loudly instead of being scored as an empty page.

## Next
1. Real-world-style layouts (tables, stamps, logos, phone photos, handwriting) in both languages.
2. After Owner approval (DEC-09): add Azure Document Intelligence and Google adapters plus a
   vision-model second pass; run all engines on the same sets; record cost per 1,000 pages.
3. Decision recorded here with the trial report; >= 98% field accuracy on the clean synthetic set is
   the Phase 1 target (BS §13).

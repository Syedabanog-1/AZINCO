# ADR-0010: OCR engine

| Field | Value |
|---|---|
| Status | **Decided by Founder 2026-11-30 (DEC-09):** Google Cloud Document AI primary, Azure AI Document Intelligence fallback — production use conditional on the golden-set trial below |
| Date | 2026-11-18 (updated 2026-12-03) |
| Base Standard | §7.3 (Document Ingestion Agent: OCR + vision), §13 (extraction accuracy) |
| Founder brief | `docs/governance/signoff-pack/04-Owner-Decision-Brief.pdf` (Part B.1) |

## Plan
Run the same synthetic golden set (EN, plus Urdu where available; clean, noisy, adversarial) through
candidate engines and pick by field accuracy, cost per page, latency and data-residency fit:

| Candidate class | Examples | Notes |
|---|---|---|
| Open-source, self-hosted | Tesseract, PaddleOCR | No data leaves our hosting; quality varies on noisy scans; weak on Urdu Nastaliq |
| Cloud OCR | Azure Document Intelligence (lists Urdu), Google Document AI (Urdu in the Enterprise Document OCR language list); Amazon Textract has no Urdu | Strong accuracy; needs Founder approval, DPA and region fit (GAP-LEG-03, ADR-0013) |
| Vision LLM via Model Gateway | Provider models through ADR-0004 | Second pass for low-confidence pages; must pass the same golden set and masking rules |

## Trial harness (`services/worker/azinco_worker/ocr`)

* `render` — draws each synthetic item as an A4 page (deterministic; `noisy` items get skew, blur,
  speckle and JPEG artefacts). **[MOCK] synthetic documents only.**
* `OcrEngine` protocol — `TesseractEngine` (self-hosted CLI, TSV with word boxes), `MockEngine`
  and `GoogleDocumentAiEngine` (`google_docai.py`, **[SANDBOX]**): Enterprise Document OCR over
  the REST API, location `europe-west2` by default, Application Default Credentials, retries on
  429/5xx, word boxes normalised for evidence links. Unit-tested offline with a fake transport;
  not yet run against Google.
* `fields.read_fields` — fixed rules read invoice number, date (day-first), supplier, currency,
  total, so the trial measures the OCR engine, not a model.
* `trial.run_trial` — field accuracy (overall, per field, per difficulty), all-fields-correct rate,
  character error rate, **evidence-locatable** rate (correct values found as OCR words with page
  boxes — needed for evidence links), latency; reproducible ids (set hash, engine version).

```
python -m azinco_worker.ocr trial  goldens/sets/invoices-synthetic/v1 --engine tesseract --out report.json
python -m azinco_worker.ocr render goldens/sets/invoices-synthetic/v1 /tmp/pages --limit 5
# [SANDBOX] needs AZINCO_DOCAI_* and GOOGLE_APPLICATION_CREDENTIALS (see .env.example)
pip install -e "services/worker[gcp]"
python -m azinco_worker.ocr trial goldens/sets/invoices-synthetic-ur/v1 --engine google-docai --out report.json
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

## Free-engine trial 2026-12-01 — EasyOCR 1.7.2 (CPU, self-hosted, no payment method)

Requested by the Technical Lead to check whether a free engine can replace the paid one. Same
golden sets, same renderer (`render-v2`), same field reader. The reader was improved in this run
to accept right-to-left lines in visual order with a colon ("value : label") and to keep a
label and its value on the same line; the Tesseract English baseline re-run with the new reader
gave the same 0.994, so the comparison stays fair.

| Set / slice | EasyOCR field accuracy | Tesseract (baseline) | Phase 1 target |
|---|---|---|---|
| English — overall (100) | 0.972 | 0.994 | — |
| English — clean (70) | **1.0** | 1.0 | ≥ 0.98 |
| English — noisy (20) | 0.86 | 0.97 | — |
| Urdu — overall (60) | 0.49 | 0.447 | — |
| Urdu — Naskh (34) | 0.729 | 0.788 | — |
| Urdu — **Nastaliq (26)** | **0.177** | 0.0 | ≥ 0.98 |

Mean latency per page: EasyOCR 8.9 s (English) and 12.4 s (Urdu) on 2 CPU cores; Tesseract
0.23 s. Tesseract's Urdu figures are the 2026-11-29 baseline (older reader) because the Urdu
model could not be downloaded in the trial environment.
Reports: `goldens/baselines/invoices-synthetic-v1.ocr-easyocr-en.json`,
`goldens/baselines/invoices-synthetic-ur-v1.ocr-easyocr-ur-en.json`.

**Finding.** EasyOCR reads clean English pages perfectly and reads Nastaliq better than Tesseract,
but no free engine tested so far comes close to the Phase 1 target on Nastaliq Urdu. A free,
self-hosted engine is acceptable for English pages; Urdu Nastaliq pages still need a stronger
engine or manual entry by staff (BS §8.5).

**PaddleOCR** (PP-OCRv5 Arabic-script model) was installed but not measured: its model hosts were
not reachable from the trial environment. The `PaddleOcrEngine` adapter (`paddle_engine.py`,
`--engine paddleocr`) is built and unit-tested offline; it is measured on a developer machine with
`setup\run-ocr-paddle-trial.ps1`, which writes `goldens/baselines/*.ocr-paddleocr-*.json`.

## Free-engine pipeline 2026-12-01 — EasyOCR at 2x + Latin passes + field voting

Built to find out how far a free, self-hosted stack can go on Urdu Nastaliq. Every setting was
chosen on a separate **development set** (generator seed 424242, 26 Nastaliq pages); the golden set
was run **once** with the final settings and not tuned on.

| Step | What it does | Code |
|---|---|---|
| Upscale | The page is enlarged 2x before the Urdu reading; Nastaliq is read much better at 2x | `EasyOcrEngine(upscale=2)` |
| Latin passes | EasyOCR `en` and Tesseract `eng` each read the original page; their words replace Latin and numeric words of the Urdu reading at the same place, only when they cover the same stretch and read similarly | `layout.merge_latin` |
| Field voting | Fields are read from three readings (EasyOCR-`en` merge, Tesseract merge, Urdu only); a value found in two readings wins, otherwise the first reading's value | `fields.read_fields_voted` |
| Reading order | Lines written mostly in Urdu are ordered right to left | `layout._layout` |
| Reader tolerance | Vowel marks ignored in names; spaces, `_`, `,` and quotes around date separators; table rules (`\|`) removed from names; damaged supplier label (`منجاب`) | `fields.py` |
| Vendor matching (optional) | The read supplier name is matched to the tenant's vendor master; no clear match → no value, item goes to the Reviewer (BS §7.3(4)) | `validation.match_counterparty` |

**Results — golden set `invoices-synthetic-ur/v1` (60 items), field accuracy**

| Slice | Items | EasyOCR baseline (above) | OCR only | OCR + vendor master | Phase 1 target |
|---|---|---|---|---|---|
| Urdu — overall | 60 | 0.49 | 0.913 | 0.96 | — |
| Urdu — clean | 40 | — | 0.94 | **0.98** | ≥ 0.98 |
| Naskh — all | 34 | 0.729 | 0.929 | 0.977 | — |
| Naskh — clean | 25 | — | 0.952 | — | — |
| **Nastaliq — all** | 26 | 0.177 | **0.892** | **0.939** | — |
| **Nastaliq — clean** | 15 | — | **0.92** | **0.973** | ≥ 0.98 |
| Noisy (Naskh + Nastaliq) | 14 | — | 0.80 | 0.886 | — |

Per field, OCR only (all 60): currency 1.0, total 0.983, date 0.967, invoice number 0.933,
**supplier 0.683**. With the vendor master, supplier rises to 0.917 with **no wrong match**
(2 names unmatched and sent to review). Mean latency 33 s per page on 2 CPU cores.
English re-run with the changed reader (Tesseract `eng`, 100 items): 0.996 (was 0.994), no regression.

Reports: `goldens/baselines/invoices-synthetic-ur-v1.ocr-easyocr-ur-en-x2-latin.json` (OCR only)
and `...-x2-latin-vendor-master.json` (derived from the same run; vendor master
`goldens/master-data/suppliers-synthetic-ur.txt`).

**Status against the target**

* **Nastaliq: target not met** — 0.92 on clean pages from OCR alone, 0.973 with the vendor master.
* Urdu clean pages overall: 0.98 only **with** the vendor master; 0.94 without.
* The vendor-master figure is an upper bound: the synthetic master lists every supplier in the
  set, while a real tenant's master will not list first-time suppliers.
* The remaining errors are Urdu recognition errors in supplier names (ک/گ, ئ/ن, dropped words)
  and noisy scans — not reader or layout errors. They need a stronger Urdu recogniser
  (Google Document AI, DEC-09; PaddleOCR trial pending) or staff entry (BS §8.5).
* In Release 1 every item goes to the Reviewer of Record anyway (BS §8.8), so these misses are
  caught; they cost review time, not correctness.

## PaddleOCR trial 2026-12-03 — developer machine (Windows, CPU), PaddleOCR 3.7.0

Run with `setup\run-ocr-urdu-trial.ps1` on the pre-rendered pages (`goldens/pages`, pixel-hash
checked). Text detector `PP-OCRv5_mobile_det`.

| Set | Recogniser | Field accuracy | Per field | Mean latency |
|---|---|---|---|---|
| English (100) | `PP-OCRv6_medium_rec` | **0.992** (clean 1.0, noisy 0.96, adversarial 1.0) | number, date, currency, total 1.0; supplier 0.96 | 33.8 s / page |
| Urdu (60) | `PP-OCRv6_medium_rec` — **not the Urdu model** | not a valid Urdu measurement | number, date, currency 1.0; total 0.983; supplier 0.0 | 23.4 s / page |

Report: `goldens/baselines/invoices-synthetic-v1.ocr-paddleocr-en.json`.

**Urdu run invalid.** Naming the detector makes PaddleOCR ignore `lang`, so the Latin recogniser ran
on Urdu pages. The fix (`REC_MODELS` in `paddle_engine.py`: Urdu → `arabic_PP-OCRv5_mobile_rec`)
did not reach the machine before this run; the Urdu trial is repeated once it is in place. The run
does show that PaddleOCR reads invoice numbers, dates, currency codes and totals on Urdu pages
almost perfectly; the open question is Urdu supplier names.

EasyOCR on the same machine took about 5 minutes per Urdu page (2x pipeline, CPU) — too slow to
complete there; its results above were measured in the cloud trial environment.

## Decision (DEC-09) — Founder, 2026-11-30

| Item | Decision |
|---|---|
| Primary engine | **Google Cloud Document AI — Enterprise Document OCR processor** (`OCR_PROCESSOR`). Urdu (`ur`, Arabic script) is in its supported-language list. Form Parser may be added for tables and key-value pairs |
| Processing location | `europe-west2` (London), to stay with the hosting region (ADR-0013). Single-region locations have limited support and need Google's access request; until granted, use of the `eu` multi-region needs Reviewer + counsel approval |
| Fallback | **Azure AI Document Intelligence** (UK South), used only when Google is unavailable; must pass the same golden-set bar |
| Tesseract | Kept for offline/CI tests and as the baseline only — not for production Urdu documents |
| Field extraction | Invoice number, NTN/GST registration, line items and totals are **not** taken from the OCR processor as authoritative; they are read by fixed rules + the Model Gateway and totals are re-checked in code (BS §8.1) |

**Conditions before any real client document is processed**
1. A `GoogleDocumentAiEngine` (and later `AzureDocIntelEngine`) implements the `OcrEngine`
   protocol and is run on `invoices-synthetic/v1` and `invoices-synthetic-ur/v1`; results are
   recorded in this ADR. Target: ≥ 98% field accuracy on the clean set (BS §13), reported
   separately for the Nastaliq slice.
2. Data-processing terms with Google (and Microsoft for the fallback) reviewed by counsel;
   no-training / retention settings confirmed (GAP-LEG-03).
3. Credentials only in `.env` / Secret Manager — never in code or chat.

**Facts behind the decision (checked 2026-11-30)**
* Urdu (`ur`, Arabic script) is in the supported-language list of the Enterprise Document OCR
  processor (`OCR_PROCESSOR`).
* Document AI supports the `us` and `eu` multi-regions and offers limited single-region support,
  including `europe-west2` (London); the OCR processor is listed for `europe-west2`.
* Which engine reads Nastaliq best is decided by our measured trial, not assumed.
* The OCR processor returns text and layout; invoice fields (number, NTN/GST registration, line
  items, totals) come from AZINCO's extraction step and are checked in code.

**Sources**
* Google Cloud, Document AI processor list (OCR processor, supported languages):
  https://docs.cloud.google.com/document-ai/docs/processors-list
* Google Cloud, Document AI regional and multi-regional support:
  https://docs.cloud.google.com/document-ai/docs/regions

## Next
1. Real-world-style layouts (tables, stamps, logos, phone photos, handwriting) in both languages.
2. DEC-09 decided: build the Google Document AI adapter first, then the Azure fallback and the
   vision-model second pass; run all engines on the same sets; record cost per 1,000 pages.
3. Decision recorded here with the trial report; >= 98% field accuracy on the clean synthetic set is
   the Phase 1 target (BS §13).

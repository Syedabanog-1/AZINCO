"""OCR trial harness and engine interface (ADR-0010, DEC-09). Synthetic data only."""

from azinco_worker.ocr.engines import MockEngine, OcrEngine, OcrError, TesseractEngine
from azinco_worker.ocr.fields import read_fields
from azinco_worker.ocr.metrics import cer
from azinco_worker.ocr.model import BBox, OcrResult, Word
from azinco_worker.ocr.trial import TrialReport, run_trial

__all__ = [
    "BBox",
    "MockEngine",
    "OcrEngine",
    "OcrError",
    "OcrResult",
    "TesseractEngine",
    "TrialReport",
    "Word",
    "cer",
    "read_fields",
    "run_trial",
]

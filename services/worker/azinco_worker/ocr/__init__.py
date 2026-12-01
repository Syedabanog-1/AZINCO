"""OCR trial harness and engine interface (ADR-0010, DEC-09). Synthetic data only."""

from azinco_worker.ocr.easyocr_engine import EasyOcrEngine
from azinco_worker.ocr.engines import MockEngine, OcrEngine, OcrError, TesseractEngine
from azinco_worker.ocr.fields import read_fields, read_fields_voted
from azinco_worker.ocr.google_docai import DocAiConfig, GoogleDocumentAiEngine
from azinco_worker.ocr.metrics import cer
from azinco_worker.ocr.model import BBox, OcrResult, Word
from azinco_worker.ocr.paddle_engine import PaddleOcrEngine
from azinco_worker.ocr.trial import TrialReport, run_trial

__all__ = [
    "BBox",
    "DocAiConfig",
    "EasyOcrEngine",
    "GoogleDocumentAiEngine",
    "MockEngine",
    "OcrEngine",
    "OcrError",
    "OcrResult",
    "PaddleOcrEngine",
    "TesseractEngine",
    "TrialReport",
    "Word",
    "cer",
    "read_fields",
    "read_fields_voted",
    "run_trial",
]

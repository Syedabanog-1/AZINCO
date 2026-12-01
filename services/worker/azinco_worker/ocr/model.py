"""OCR result types shared by every engine (ADR-0010; BS §7.3(3) evidence links).

Coordinates are normalised to the page (0..1) so evidence links survive re-rendering at another
resolution. Confidence is the engine's own 0..1 score - it is NOT calibrated (BS §7.4).
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

Unit = Annotated[float, Field(ge=0.0, le=1.0)]


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class BBox(_Frozen):
    x: Unit
    y: Unit
    w: Unit
    h: Unit


class Word(_Frozen):
    text: Annotated[str, Field(min_length=1)]
    page: Annotated[int, Field(ge=1)]
    bbox: BBox
    confidence: Unit | None = None  # None when the engine does not report one


class OcrResult(_Frozen):
    engine_id: str  # e.g. "tesseract"
    engine_version: str
    text: str  # reading order, lines separated by "\n"
    words: tuple[Word, ...]
    pages: Annotated[int, Field(ge=1)] = 1
    # Other complete readings of the same page (e.g. with a different Latin-script recogniser);
    # the field reader votes across `text` and these. Empty for single-reading engines.
    alternatives: tuple[str, ...] = ()

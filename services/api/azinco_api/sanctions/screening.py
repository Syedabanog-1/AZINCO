"""Sanctions screening pack and deterministic name matching (Phase 1 Step 1.3d, ADR-0023).

Names are normalised the same way at import and at screening (`NORMALISER_VERSION`):
Unicode compatibility decomposition, accents removed, case folded, every character that is not a
letter or digit turned into a space, and the pack's `ignore_tokens` (titles, legal-form words)
dropped.

A list name is a *possible match* when its score reaches `match_threshold`. The score is the
higher of:

* the similarity of the two names with their words sorted (so word order does not matter);
* when both names have at least `min_tokens_for_partial_match` words: every word of the shorter
  name matches a word of the longer one with at least `token_match_ratio`, scored as the
  average of those word similarities (so "Ali Khan" is caught inside "Ali Raza Khan").

Similarity is `difflib.SequenceMatcher.ratio()`: standard library, deterministic. The engine
only flags; a reviewer decides every possible match. Nobody is cleared automatically.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from azinco_api.onboarding.coa import rule_packs_dir

NORMALISER_VERSION = "1"
_NON_ALNUM = re.compile(r"[^0-9a-z]+")


class ScreeningPackError(ValueError):
    """The screening pack is missing or breaks a pack rule."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Source(_Strict):
    code: Literal["un_consolidated", "uk_sanctions_list"]
    title: str
    format: Literal["un_xml", "uk_csv"]
    url: str = Field(pattern=r"^https://")


class ScreeningPack(_Strict):
    pack_id: Literal["azinco-sanctions-screening"]
    version: str = Field(pattern=r"^v[1-9][0-9]{0,2}$")
    status: Literal["draft", "approved"]
    prepared_on: str
    policy_codes: tuple[str, ...]
    approvals_required: tuple[str, ...]
    note: str
    sources: tuple[Source, ...] = Field(min_length=1)
    gaps: tuple[str, ...] = ()
    max_import_age_days: int = Field(ge=1, le=30)
    match_threshold: Decimal = Field(gt=Decimal("0.5"), le=Decimal(1))
    token_match_ratio: Decimal = Field(gt=Decimal("0.5"), le=Decimal(1))
    min_tokens_for_partial_match: int = Field(ge=2, le=5)
    max_candidates_reported: int = Field(ge=1, le=20)
    ignore_tokens: tuple[str, ...] = ()
    sha256: str = ""

    @field_validator("sources")
    @classmethod
    def _unique(cls, v: tuple[Source, ...]) -> tuple[Source, ...]:
        if len({s.code for s in v}) != len(v):
            raise ValueError("a source is listed twice")
        return v

    @field_validator("ignore_tokens")
    @classmethod
    def _plain(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        for t in v:
            if not re.fullmatch(r"[0-9a-z]+", t):
                raise ValueError(f"ignore token '{t}' must be lower-case letters or digits")
        return v

    @property
    def reference(self) -> dict[str, str]:
        return {"id": self.pack_id, "version": self.version, "sha256": self.sha256}

    def source(self, code: str) -> Source | None:
        return next((s for s in self.sources if s.code == code), None)


def parse_screening_pack(raw: bytes) -> ScreeningPack:
    try:
        data: Any = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ScreeningPackError(f"screening pack is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ScreeningPackError("screening pack must be a JSON object")
    data["sha256"] = hashlib.sha256(raw).hexdigest()
    try:
        return ScreeningPack.model_validate(data)
    except ValueError as exc:
        raise ScreeningPackError(str(exc)) from exc


@lru_cache(maxsize=8)
def load_screening_pack(version: str = "v1") -> ScreeningPack:
    path = rule_packs_dir() / "kyc" / "sanctions" / version / "pack.json"
    if not path.is_file():
        raise ScreeningPackError(f"sanctions screening pack {version} not found")
    pack = parse_screening_pack(path.read_bytes())
    if pack.version != version:
        raise ScreeningPackError(f"pack folder {version} holds version {pack.version}")
    return pack


# ----------------------------------------------------------------------------- matching
def normalise(name: str, ignore: tuple[str, ...] | frozenset[str] = ()) -> list[str]:
    """Words of a name, normalised (see module docstring). Order kept, duplicates removed."""
    decomposed = unicodedata.normalize("NFKD", name)
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()
    words: list[str] = []
    for w in _NON_ALNUM.sub(" ", plain).split():
        if w not in ignore and w not in words:
            words.append(w)
    return words


def _ratio(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def score(query: list[str], candidate: list[str], pack: ScreeningPack) -> Decimal:
    """Similarity of two normalised names, from 0 to 1, rounded to 4 places."""
    if not query or not candidate:
        return Decimal(0)
    full = _ratio(" ".join(sorted(query)), " ".join(sorted(candidate)))
    best = full
    shorter, longer = (query, candidate) if len(query) <= len(candidate) else (candidate, query)
    if len(shorter) >= pack.min_tokens_for_partial_match:
        threshold = float(pack.token_match_ratio)
        word_scores = []
        for w in shorter:
            top = max(_ratio(w, other) for other in longer)
            if top < threshold:
                break
            word_scores.append(top)
        else:
            best = max(best, sum(word_scores) / len(word_scores))
    return Decimal(str(round(best, 4)))


@dataclass(frozen=True)
class Candidate:
    source: str
    entry_id: str
    external_ref: str
    entry_type: str
    matched_name: str
    primary_name: str
    reference: str | None
    regime: str | None
    score: Decimal


def best_candidates(
    query: list[str], rows: list[dict[str, Any]], pack: ScreeningPack
) -> list[Candidate]:
    """Possible matches among candidate list names (`rows`), best first, one per list entry."""
    best: dict[str, Candidate] = {}
    for r in rows:
        s = score(query, list(r["tokens"]), pack)
        if s < pack.match_threshold:
            continue
        key = str(r["entry_id"])
        if key not in best or s > best[key].score:
            best[key] = Candidate(
                source=r["source"],
                entry_id=key,
                external_ref=r["external_ref"],
                entry_type=r["entry_type"],
                matched_name=r["name"],
                primary_name=r["primary_name"],
                reference=r["reference"],
                regime=r["regime"],
                score=s,
            )
    ranked = sorted(best.values(), key=lambda c: (-c.score, c.source, c.external_ref))
    return ranked[: pack.max_candidates_reported]

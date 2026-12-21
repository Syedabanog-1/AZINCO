"""Client risk assessment: scoring pack and deterministic engine (Phase 1 Step 1.3c, ADR-0022).

The reviewer answers one option per risk factor (KYC Policy v1.1 s3; RISK-01). Points per option
come from the risk pack `rule-packs/kyc/risk/<version>/pack.json`; the engine adds them up and
places the total in a band (low, medium, high). Two factors are *derived* from the KYC checklist
(Step 1.3b): ownership complexity and identity verification. The reviewer may raise a derived
factor but never lower it below what the checklist shows.

Mandatory escalations (RISK-03) do not depend on the score: some come from the reviewer
(for example a possible sanctions match), some from the checklist (unresolved beneficial
ownership, missing mandatory KYC). Any escalation sets the final band to the pack's
`escalation_sets_band`; an escalation marked `prohibits` means the client cannot be accepted.

A factor left unanswered never scores zero (`missing_information_scores_zero = false`): it takes
its full weight and the assessment is marked incomplete.

Pure code: no database, no clock, no model.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from azinco_api.onboarding.coa import rule_packs_dir

Band = Literal["low", "medium", "high"]
BAND_ORDER: tuple[Band, ...] = ("low", "medium", "high")


class RiskPackError(ValueError):
    """The risk pack is missing or breaks a pack rule."""


class RiskInputError(ValueError):
    """The reviewer's answers cannot be scored. `problems` lists each issue."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Option(_Strict):
    code: str = Field(pattern=r"^[a-z][a-z0-9_]{1,40}$")
    title: str = Field(min_length=3, max_length=200)
    points: int = Field(ge=0, le=100)


class Factor(_Strict):
    code: str = Field(pattern=r"^[a-z][a-z0-9_]{1,40}$")
    title: str
    weight: int = Field(ge=1, le=100)
    derived: bool = False
    options: tuple[Option, ...] = Field(min_length=2)

    @model_validator(mode="after")
    def _scale(self) -> Factor:
        points = [o.points for o in self.options]
        if min(points) != 0 or max(points) != self.weight:
            raise ValueError(f"{self.code}: options must run from 0 to the weight {self.weight}")
        if points != sorted(points):
            raise ValueError(f"{self.code}: options are listed from lowest to highest risk")
        if len({o.code for o in self.options}) != len(self.options):
            raise ValueError(f"{self.code}: option codes repeat")
        return self

    def option(self, code: str) -> Option | None:
        return next((o for o in self.options if o.code == code), None)


class EscalationRule(_Strict):
    code: str = Field(pattern=r"^[a-z][a-z0-9_]{1,40}$")
    title: str
    source: Literal["input", "checklist"]
    prohibits: bool = False


class RiskPack(_Strict):
    pack_id: Literal["azinco-client-risk"]
    version: str = Field(pattern=r"^v[1-9][0-9]{0,2}$")
    status: Literal["draft", "approved"]
    prepared_on: str
    policy_codes: tuple[str, ...]
    approvals_required: tuple[str, ...]
    note: str
    factors: tuple[Factor, ...]
    missing_information_scores_zero: bool
    bands: dict[Band, tuple[int, int]]
    periodic_review_months: dict[Band, int]
    high_risk_needs_second_reviewer: bool
    escalation_sets_band: Band
    escalations: tuple[EscalationRule, ...]
    sha256: str = ""

    @model_validator(mode="after")
    def _consistent(self) -> RiskPack:
        if sum(f.weight for f in self.factors) != 100:
            raise ValueError("factor weights must add up to 100")
        if len({f.code for f in self.factors}) != len(self.factors):
            raise ValueError("factor codes repeat")
        if set(self.bands) != set(BAND_ORDER) or set(self.periodic_review_months) != set(
            BAND_ORDER
        ):
            raise ValueError("bands and review periods are needed for low, medium and high")
        expected_start = 0
        for band in BAND_ORDER:
            lo, hi = self.bands[band]
            if lo != expected_start or hi < lo:
                raise ValueError("bands must be contiguous from 0, in the order low, medium, high")
            expected_start = hi + 1
        if expected_start != 101:
            raise ValueError("bands must end at 100")
        if any(not (1 <= m <= 60) for m in self.periodic_review_months.values()):
            raise ValueError("review periods are between 1 and 60 months")
        if len({e.code for e in self.escalations}) != len(self.escalations):
            raise ValueError("escalation codes repeat")
        return self

    def factor(self, code: str) -> Factor | None:
        return next((f for f in self.factors if f.code == code), None)

    def band_for(self, total: int) -> Band:
        for band in BAND_ORDER:
            lo, hi = self.bands[band]
            if lo <= total <= hi:
                return band
        raise RiskPackError(f"score {total} is outside every band")

    @property
    def reference(self) -> dict[str, str]:
        return {"id": self.pack_id, "version": self.version, "sha256": self.sha256}


def parse_risk_pack(raw: bytes) -> RiskPack:
    try:
        data: Any = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RiskPackError(f"risk pack is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise RiskPackError("risk pack must be a JSON object")
    data["sha256"] = hashlib.sha256(raw).hexdigest()
    try:
        return RiskPack.model_validate(data)
    except ValueError as exc:
        raise RiskPackError(str(exc)) from exc


@lru_cache(maxsize=8)
def load_risk_pack(version: str = "v1") -> RiskPack:
    path = rule_packs_dir() / "kyc" / "risk" / version / "pack.json"
    if not path.is_file():
        raise RiskPackError(f"client risk pack {version} not found")
    pack = parse_risk_pack(path.read_bytes())
    if pack.version != version:
        raise RiskPackError(f"pack folder {version} holds version {pack.version}")
    return pack


# ----------------------------------------------------------------------------- engine
@dataclass(frozen=True)
class FactorScore:
    code: str
    option: str
    points: int
    weight: int
    source: Literal["reviewer", "derived", "missing"]


@dataclass(frozen=True)
class Assessment:
    factors: tuple[FactorScore, ...]
    total: int
    score_band: Band
    escalations: tuple[str, ...]
    final_band: Band
    incomplete: bool
    prohibited: bool
    review_months: int
    needs_second_reviewer: bool


def assess(
    pack: RiskPack,
    answers: Mapping[str, str | None],
    derived: Mapping[str, str],
    flags: Iterable[str],
    checklist_escalations: Iterable[str],
) -> Assessment:
    """Score one client. Raises `RiskInputError` for unknown or lowered answers."""
    problems: list[str] = []
    unknown = sorted(set(answers) - {f.code for f in pack.factors})
    if unknown:
        problems.append(f"unknown factor(s): {unknown}")
    input_codes = {e.code for e in pack.escalations if e.source == "input"}
    flag_set = set(flags)
    bad_flags = sorted(flag_set - input_codes)
    if bad_flags:
        problems.append(f"these escalations are not raised by hand: {bad_flags}")

    scores: list[FactorScore] = []
    incomplete = False
    for f in pack.factors:
        chosen = answers.get(f.code)
        floor_code = derived.get(f.code) if f.derived else None
        floor = f.option(floor_code) if floor_code else None
        if f.derived and floor is None:
            problems.append(f"{f.code}: the checklist value is missing")
            continue
        if chosen is not None:
            opt = f.option(chosen)
            if opt is None:
                problems.append(f"{f.code}: unknown option '{chosen}'")
                continue
            if floor is not None and opt.points < floor.points:
                problems.append(
                    f"{f.code}: the checklist shows '{floor.code}'; the rating cannot be lower"
                )
                continue
            source: Literal["reviewer", "derived", "missing"] = (
                "derived" if floor is not None and opt.code == floor.code else "reviewer"
            )
            scores.append(FactorScore(f.code, opt.code, opt.points, f.weight, source))
        elif floor is not None:
            scores.append(FactorScore(f.code, floor.code, floor.points, f.weight, "derived"))
        else:
            incomplete = True
            pts = 0 if pack.missing_information_scores_zero else f.weight
            scores.append(FactorScore(f.code, "not_assessed", pts, f.weight, "missing"))
    if problems:
        raise RiskInputError(problems)

    checklist_codes = {e.code for e in pack.escalations if e.source == "checklist"}
    raised = flag_set | (set(checklist_escalations) & checklist_codes)
    ordered = tuple(e.code for e in pack.escalations if e.code in raised)
    prohibited = any(e.prohibits for e in pack.escalations if e.code in raised)

    total = sum(s.points for s in scores)
    score_band = pack.band_for(total)
    final_band = score_band
    if ordered and BAND_ORDER.index(pack.escalation_sets_band) > BAND_ORDER.index(score_band):
        final_band = pack.escalation_sets_band
    return Assessment(
        factors=tuple(scores),
        total=total,
        score_band=score_band,
        escalations=ordered,
        final_band=final_band,
        incomplete=incomplete,
        prohibited=prohibited,
        review_months=pack.periodic_review_months[final_band],
        needs_second_reviewer=final_band == "high" and pack.high_risk_needs_second_reviewer,
    )


def derive_from_checklist(
    *,
    has_checklist: bool,
    outstanding_required: int | None,
    checklist_escalations: Iterable[str],
    organisation_owner: bool,
    identity_outstanding: bool,
) -> tuple[dict[str, str], list[str]]:
    """Derived factor values and checklist escalations from the KYC checklist (Step 1.3b)."""
    escalation_codes = set(checklist_escalations)
    bo_unresolved = bool(
        escalation_codes & {"unresolved_beneficial_ownership", "no_beneficial_owner_identified"}
    )
    if bo_unresolved:
        ownership = "complex"
    elif organisation_owner:
        ownership = "layered"
    else:
        ownership = "simple"
    identity = "incomplete" if (not has_checklist or identity_outstanding) else "verified"
    raised: list[str] = []
    if bo_unresolved:
        raised.append("unresolved_beneficial_ownership")
    if not has_checklist or (outstanding_required or 0) > 0:
        raised.append("missing_mandatory_kyc")
    return {"ownership_complexity": ownership, "identity_verification": identity}, raised

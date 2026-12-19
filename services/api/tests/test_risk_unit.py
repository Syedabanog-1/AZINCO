"""Client risk pack and engine: pure unit tests (Step 1.3c, ADR-0022)."""

from __future__ import annotations

import json
from datetime import date
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from azinco_api.kyc import basis as basis_module
from azinco_api.kyc.risk import (
    BAND_ORDER,
    RiskInputError,
    RiskPack,
    RiskPackError,
    assess,
    derive_from_checklist,
    load_risk_pack,
    parse_risk_pack,
)
from azinco_api.onboarding.coa import rule_packs_dir
from azinco_api.policy.gate import ActivePolicy

CLEAN = {"ownership_complexity": "simple", "identity_verification": "verified"}
LOW_ANSWERS = {
    "jurisdiction": "standard",
    "business_nature": "standard",
    "transactions_source_of_funds": "explained",
    "pep_adverse_media": "none",
    "delivery_channel": "direct",
}


@pytest.fixture(scope="module")
def pack() -> RiskPack:
    return load_risk_pack("v1")


def _raw() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(
        (rule_packs_dir() / "kyc" / "risk" / "v1" / "pack.json").read_bytes()
    )
    return data


def test_pack_v1_matches_the_draft_policy_weights(pack: RiskPack) -> None:
    assert pack.status == "draft" and len(pack.sha256) == 64
    # RISK-01 draft weights (migration 0014 seed).
    assert {f.code: f.weight for f in pack.factors} == {
        "jurisdiction": 20,
        "business_nature": 20,
        "ownership_complexity": 15,
        "identity_verification": 15,
        "transactions_source_of_funds": 15,
        "pep_adverse_media": 10,
        "delivery_channel": 5,
    }
    assert pack.bands == {"low": (0, 29), "medium": (30, 59), "high": (60, 100)}
    assert pack.periodic_review_months == {"low": 24, "medium": 12, "high": 6}


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["factors"][0].update(weight=25),
        lambda d: d["factors"][0]["options"][2].update(points=15),
        lambda d: d["factors"][0]["options"].reverse(),
        lambda d: d["bands"].update(medium=[31, 59]),
        lambda d: d["bands"].update(high=[60, 99]),
        lambda d: d["periodic_review_months"].pop("high"),
        lambda d: d["escalations"].append(dict(d["escalations"][0])),
        lambda d: d.update(extra=1),
    ],
    ids=[
        "weights-not-100",
        "top-option-not-weight",
        "options-out-of-order",
        "band-gap",
        "band-short",
        "missing-review-period",
        "duplicate-escalation",
        "unknown-key",
    ],
)
def test_a_broken_risk_pack_is_refused(mutate: Any) -> None:
    data = _raw()
    mutate(data)
    with pytest.raises(RiskPackError):
        parse_risk_pack(json.dumps(data).encode())


def test_lowest_answers_score_zero_low_band(pack: RiskPack) -> None:
    a = assess(pack, LOW_ANSWERS, CLEAN, [], [])
    assert (a.total, a.score_band, a.final_band) == (0, "low", "low")
    assert a.review_months == 24 and not a.needs_second_reviewer
    assert not a.incomplete and not a.prohibited and a.escalations == ()
    assert {f.code: f.source for f in a.factors}["identity_verification"] == "derived"


def test_band_boundaries(pack: RiskPack) -> None:
    # 10 + 10 + 8 = 28 -> low; + 5 = 33 -> medium; then 20 + 20 + 15 + 5 = 60 -> high.
    low = {
        **LOW_ANSWERS,
        "jurisdiction": "increased_monitoring",
        "business_nature": "cash_intensive",
        "transactions_source_of_funds": "partly_explained",
    }
    assert assess(pack, low, CLEAN, [], []).total == 28
    assert assess(pack, low, CLEAN, [], []).score_band == "low"
    medium = {**low, "delivery_channel": "intermediary"}
    assert (
        assess(pack, medium, CLEAN, [], []).total,
        assess(pack, medium, CLEAN, [], []).score_band,
    ) == (33, "medium")
    high = {
        **LOW_ANSWERS,
        "jurisdiction": "high_risk",
        "business_nature": "higher_risk_sector",
        "transactions_source_of_funds": "unexplained",
        "delivery_channel": "intermediary",
    }
    a = assess(pack, high, CLEAN, [], [])
    assert (a.total, a.score_band, a.review_months, a.needs_second_reviewer) == (
        60,
        "high",
        6,
        True,
    )


def test_unanswered_factor_takes_full_weight_and_is_incomplete(pack: RiskPack) -> None:
    answers = {k: v for k, v in LOW_ANSWERS.items() if k != "jurisdiction"}
    a = assess(pack, answers, CLEAN, [], [])
    assert a.incomplete is True
    assert a.total == 20
    assert {f.code: f.source for f in a.factors}["jurisdiction"] == "missing"


def test_derived_factors_can_rise_but_never_fall(pack: RiskPack) -> None:
    derived = {"ownership_complexity": "layered", "identity_verification": "incomplete"}
    a = assess(pack, {**LOW_ANSWERS, "ownership_complexity": "complex"}, derived, [], [])
    scores = {f.code: (f.option, f.source) for f in a.factors}
    assert scores["ownership_complexity"] == ("complex", "reviewer")
    assert scores["identity_verification"] == ("incomplete", "derived")
    with pytest.raises(RiskInputError) as err:
        assess(pack, {**LOW_ANSWERS, "identity_verification": "verified"}, derived, [], [])
    assert "cannot be lower" in err.value.problems[0]


@pytest.mark.parametrize(
    ("answers", "flags", "fragment"),
    [
        ({"colour": "red"}, [], "unknown factor"),
        ({"jurisdiction": "moon"}, [], "unknown option"),
        ({}, ["missing_mandatory_kyc"], "not raised by hand"),
        ({}, ["made_up"], "not raised by hand"),
    ],
)
def test_bad_input_is_refused(
    pack: RiskPack, answers: dict[str, str], flags: list[str], fragment: str
) -> None:
    with pytest.raises(RiskInputError) as err:
        assess(pack, {**LOW_ANSWERS, **answers}, CLEAN, flags, [])
    assert any(fragment in p for p in err.value.problems)


def test_escalations_set_the_band_high_whatever_the_score(pack: RiskPack) -> None:
    a = assess(pack, LOW_ANSWERS, CLEAN, ["foreign_pep"], ["missing_mandatory_kyc", "noise"])
    assert a.total == 0 and a.score_band == "low"
    assert a.escalations == ("foreign_pep", "missing_mandatory_kyc")  # pack order
    assert a.final_band == "high" and a.needs_second_reviewer and not a.prohibited
    b = assess(pack, LOW_ANSWERS, CLEAN, ["prohibited_activity"], [])
    assert b.prohibited is True and b.final_band == "high"


def test_derivation_from_the_checklist() -> None:
    values, raised = derive_from_checklist(
        has_checklist=False,
        outstanding_required=None,
        checklist_escalations=[],
        organisation_owner=False,
        identity_outstanding=False,
    )
    assert values == {"ownership_complexity": "simple", "identity_verification": "incomplete"}
    assert raised == ["missing_mandatory_kyc"]

    values, raised = derive_from_checklist(
        has_checklist=True,
        outstanding_required=0,
        checklist_escalations=["no_beneficial_owner_identified"],
        organisation_owner=True,
        identity_outstanding=False,
    )
    assert values == {"ownership_complexity": "complex", "identity_verification": "verified"}
    assert raised == ["unresolved_beneficial_ownership"]

    values, raised = derive_from_checklist(
        has_checklist=True,
        outstanding_required=0,
        checklist_escalations=[],
        organisation_owner=True,
        identity_outstanding=False,
    )
    assert values["ownership_complexity"] == "layered" and raised == []


@given(data=st.data())
def test_properties_of_any_assessment(data: st.DataObject) -> None:
    pack = load_risk_pack("v1")
    answers: dict[str, str | None] = {}
    for f in pack.factors:
        if not f.derived:
            answers[f.code] = data.draw(
                st.one_of(st.none(), st.sampled_from([o.code for o in f.options]))
            )
    derived = {
        "ownership_complexity": data.draw(st.sampled_from(["simple", "layered", "complex"])),
        "identity_verification": data.draw(st.sampled_from(["verified", "incomplete"])),
    }
    manual = [e.code for e in pack.escalations if e.source == "input"]
    flags = data.draw(st.lists(st.sampled_from(manual), unique=True, max_size=3))
    a = assess(pack, answers, derived, flags, [])
    assert a == assess(pack, answers, derived, flags, [])  # deterministic
    assert 0 <= a.total <= 100 and a.total == sum(f.points for f in a.factors)
    lo, hi = pack.bands[a.score_band]
    assert lo <= a.total <= hi
    assert BAND_ORDER.index(a.final_band) >= BAND_ORDER.index(a.score_band)
    assert (a.final_band == "high") == (a.score_band == "high" or bool(flags))
    assert a.incomplete == any(v is None for v in answers.values())
    assert a.review_months == pack.periodic_review_months[a.final_band]


class _NoSession:
    pass


@pytest.mark.asyncio
async def test_risk_basis_needs_all_three_policies(
    pack: RiskPack, monkeypatch: pytest.MonkeyPatch
) -> None:
    good: dict[str, dict[str, Any] | None] = {
        "RISK-01": {
            "scoring_pack": pack.reference,
            "factors": {f.code: f.weight for f in pack.factors},
            "bands": {"low": [0, 29], "medium": [30, 59], "high": [60, 100]},
            "missing_information_scores_zero": False,
        },
        "RISK-02": {
            "periodic_review_months": {"low": 24, "medium": 12, "high": 6},
            "high_risk_needs_second_reviewer": True,
        },
        "RISK-03": {"escalations": [e.code for e in reversed(pack.escalations)]},
    }
    current = dict(good)

    async def fake_active(_s: object, code: str) -> ActivePolicy | None:
        content = current.get(code)
        if content is None:
            return None
        return ActivePolicy(code=code, version=2, content=content, effective_from=date(2027, 1, 1))

    monkeypatch.setattr(basis_module, "active_policy", fake_active)
    session: Any = _NoSession()
    assert (await basis_module.risk_production_basis(session, pack))["production_ready"] is True

    # The draft RISK-01 (no scoring_pack) is not enough.
    current["RISK-01"] = {k: v for k, v in (good["RISK-01"] or {}).items() if k != "scoring_pack"}
    assert (await basis_module.risk_production_basis(session, pack))["production_ready"] is False

    current = dict(good)
    current["RISK-03"] = {"escalations": ["possible_sanctions_match"]}
    assert (await basis_module.risk_production_basis(session, pack))["production_ready"] is False

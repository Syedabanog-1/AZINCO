"""PEP category mapping and acceptance input rules: pure unit tests (Step 1.3e)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from azinco_api.kyc.acceptance import DecisionIn, DeterminationIn, PepIn, pep_flag


@pytest.mark.parametrize(
    ("category", "flag"),
    [
        ("none", None),
        ("foreign", "foreign_pep"),
        ("associate_foreign", "foreign_pep"),
        ("domestic", "domestic_or_io_pep"),
        ("international_organisation", "domestic_or_io_pep"),
        ("associate_domestic", "domestic_or_io_pep"),
    ],
)
def test_pep_category_maps_to_the_risk03_escalation(category: str, flag: str | None) -> None:
    assert pep_flag(category) == flag


def test_a_pep_needs_a_position_and_a_determination_needs_sources() -> None:
    with pytest.raises(ValidationError):
        PepIn(category="domestic")
    assert PepIn(category="none").position is None
    with pytest.raises(ValidationError):
        DeterminationIn(category="none", note="short")
    with pytest.raises(ValidationError):
        PepIn(category="foreign", position="Minister", country="pk")


def test_a_managed_conflict_needs_a_description() -> None:
    reason = "Reviewed all prerequisites."
    with pytest.raises(ValidationError):
        DecisionIn(decision="accepted", conflict_check="conflict_managed", reason=reason)
    ok = DecisionIn(
        decision="accepted",
        conflict_check="conflict_managed",
        conflict_note="Separate engagement team assigned.",
        reason=reason,
    )
    assert ok.conflict_check == "conflict_managed"
    with pytest.raises(ValidationError):
        DecisionIn(decision="accepted", conflict_check="no_conflict", reason="too short")

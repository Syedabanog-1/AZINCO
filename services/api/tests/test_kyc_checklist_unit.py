"""KYC document pack and checklist engine: pure unit tests (Step 1.3b, ADR-0021)."""

from __future__ import annotations

import json
import uuid
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from azinco_api.kyc import basis as basis_module
from azinco_api.kyc.checklist import (
    ChecklistInputError,
    Party,
    build_checklist,
    client_type_for_entity,
    validate_parties,
)
from azinco_api.kyc.pack import (
    CLIENT_TYPES,
    KycPack,
    KycPackError,
    load_pack,
    pack_path,
    parse_pack,
)
from azinco_api.policy.gate import ActivePolicy


@pytest.fixture(scope="module")
def pack() -> KycPack:
    return load_pack("v1")


def person(name: str, *roles: str, pct: str | None = None, control: bool = False) -> Party:
    return Party(
        id=uuid.uuid4(),
        kind="person",
        full_name=name,
        roles=frozenset(roles),
        ownership_percent=None if pct is None else Decimal(pct),
        has_control=control,
    )


def org(name: str, pct: str, role: str = "shareholder") -> Party:
    return Party(uuid.uuid4(), "organisation", name, frozenset({role}), Decimal(pct))


def by_code(plan: Any, code: str, party: Party | None = None) -> Any:
    hits = [i for i in plan.items if i.code == code and i.party_id == (party.id if party else None)]
    assert len(hits) <= 1
    return hits[0] if hits else None


# ----------------------------------------------------------------------------- the pack
def test_pack_v1_loads_with_both_jurisdictions_and_all_client_types(pack: KycPack) -> None:
    assert pack.status == "draft"
    assert len(pack.sha256) == 64
    assert set(pack.jurisdictions) == {"PK", "GB"}
    for rules in pack.jurisdictions.values():
        assert set(rules.client_types) == set(CLIENT_TYPES)
    assert pack.beneficial_ownership.by_jurisdiction["GB"].comparison == "gt"
    assert pack.beneficial_ownership.by_jurisdiction["GB"].confirmed is True
    # Pakistan's wording stays unconfirmed until Counsel answers.
    assert pack.beneficial_ownership.by_jurisdiction["PK"].confirmed is False


def _raw() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(pack_path("v1").read_bytes())
    return data


def test_pack_hash_changes_with_any_byte() -> None:
    raw = pack_path("v1").read_bytes()
    assert parse_pack(raw).sha256 != parse_pack(raw + b"\n").sha256


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["jurisdictions"]["PK"]["client_types"].pop("llp"),
        lambda d: d["jurisdictions"]["PK"]["client_types"]["individual"]["requirements"][0].update(
            roles=["chairman"]
        ),
        lambda d: d["jurisdictions"]["GB"]["client_types"]["individual"]["requirements"][2].pop(
            "condition"
        ),
        lambda d: d["jurisdictions"]["GB"]["client_types"]["individual"]["requirements"][0].update(
            code="PK.ID"
        ),
        lambda d: d["beneficial_ownership"].update(threshold_percent="125"),
        lambda d: d["beneficial_ownership"]["by_jurisdiction"].pop("PK"),
        lambda d: d.update(unexpected=True),
    ],
    ids=[
        "missing-type",
        "unknown-role",
        "conditional-without-condition",
        "code-under-wrong-country",
        "threshold-out-of-range",
        "no-bo-rule",
        "unknown-key",
    ],
)
def test_a_broken_pack_is_refused(mutate: Any) -> None:
    data = _raw()
    mutate(data)
    with pytest.raises(KycPackError):
        parse_pack(json.dumps(data).encode())


# ----------------------------------------------------------------------------- beneficial owners
def test_pk_company_owners_control_and_corporate_shareholder(pack: KycPack) -> None:
    a = person("Amna Siddiqui", "director", "shareholder", pct="30")
    b = person("Bilal Khan", "shareholder", pct="20")
    c = org("Synthetic Holdings (Pvt) Ltd", "50")
    d = person("Danish Ali", "director")
    plan = build_checklist(
        pack, "PK", "private_company", {"sales_tax_registered": False}, [a, b, c, d]
    )

    assert plan.beneficial_owners == (a.id,)
    assert [e.code for e in plan.escalations] == ["unresolved_beneficial_ownership"]
    assert plan.escalations[0].party_id == c.id
    # Identity for every director and beneficial owner; not for a 20% shareholder who is neither.
    assert by_code(plan, "PK.ID", a) is not None
    assert by_code(plan, "PK.ID", d) is not None
    assert by_code(plan, "PK.ID", b) is None
    assert by_code(plan, "PK.ID", a).basis == "role:beneficial_owner,director"
    # No identity item for an organisation.
    assert all(i.party_id != c.id for i in plan.items)
    assert by_code(plan, "PK.STRN").state == "not_applicable"
    assert by_code(plan, "PK.CO.INCORPORATION").state == "required"
    assert "NADRA CNIC or SNIC (Pakistani nationals)" in by_code(plan, "PK.ID", a).accepted_forms


@pytest.mark.parametrize(("jurisdiction", "is_owner"), [("PK", True), ("GB", False)])
def test_exactly_25_percent_follows_each_jurisdictions_comparison(
    pack: KycPack, jurisdiction: str, is_owner: bool
) -> None:
    a = person("Owner At Threshold", "member", pct="25")
    b = person("Other Member", "member", pct="75")
    plan = build_checklist(
        pack,
        jurisdiction,
        "llp",
        {"sales_tax_registered": False, "income_tax_registered": True},
        [a, b],
    )
    assert (a.id in plan.beneficial_owners) is is_owner
    assert b.id in plan.beneficial_owners


def test_control_makes_a_beneficial_owner_regardless_of_percent(pack: KycPack) -> None:
    a = person("Controlling Director", "director", "shareholder", pct="5", control=True)
    b = person("Small Holder", "shareholder", pct="10")
    plan = build_checklist(
        pack,
        "GB",
        "private_company",
        {"sales_tax_registered": True, "income_tax_registered": True},
        [a, b],
    )
    assert plan.beneficial_owners == (a.id,)
    assert plan.escalations == ()
    assert by_code(plan, "GB.VAT").state == "required"


def test_no_beneficial_owner_is_escalated_not_guessed(pack: KycPack) -> None:
    parties = [person(f"Director {n}", "director") for n in range(2)]
    plan = build_checklist(
        pack,
        "GB",
        "private_company",
        {"sales_tax_registered": False, "income_tax_registered": True},
        parties,
    )
    assert plan.beneficial_owners == ()
    assert [e.code for e in plan.escalations] == ["no_beneficial_owner_identified"]


def test_sole_proprietor_and_individual_have_no_bo_test(pack: KycPack) -> None:
    p = person("Sana Traders Owner", "proprietor", pct="100")
    plan = build_checklist(
        pack,
        "PK",
        "sole_proprietor",
        {"sales_tax_registered": False, "income_tax_registered": True},
        [p],
    )
    assert plan.beneficial_owners == () and plan.escalations == ()
    assert by_code(plan, "PK.ID", p).state == "required"


# ----------------------------------------------------------------------------- facts and states
def test_pending_registration_and_false_condition(pack: KycPack) -> None:
    p = [person("Partner One", "partner", pct="50"), person("Partner Two", "partner", pct="50")]
    plan = build_checklist(
        pack,
        "PK",
        "partnership",
        {
            "income_tax_registered": "pending",
            "firm_registered": False,
            "sales_tax_registered": True,
        },
        p,
    )
    assert by_code(plan, "PK.FIRM.NTN").state == "registration_pending"
    assert by_code(plan, "PK.FIRM.NTN").basis == "income_tax_registered=pending"
    assert by_code(plan, "PK.FIRM.REGISTRATION").state == "not_applicable"
    assert by_code(plan, "PK.STRN").state == "required"
    assert by_code(plan, "PK.FIRM.DEED").state == "required"


def test_missing_facts_are_listed_not_assumed(pack: KycPack) -> None:
    p = [person("Partner One", "partner"), person("Partner Two", "partner")]
    with pytest.raises(ChecklistInputError) as err:
        build_checklist(pack, "PK", "partnership", {}, p)
    assert err.value.code == "facts_missing"
    assert err.value.problems == [
        "answer needed: firm_registered",
        "answer needed: income_tax_registered",
        "answer needed: sales_tax_registered",
    ]


def test_optional_documents_stay_optional(pack: KycPack) -> None:
    p = [person("Partner One", "partner"), person("Partner Two", "partner")]
    plan = build_checklist(
        pack, "GB", "partnership", {"income_tax_registered": True, "sales_tax_registered": False}, p
    )
    assert by_code(plan, "GB.PART.AGREEMENT").state == "optional"


# ----------------------------------------------------------------------------- party validation
@pytest.mark.parametrize(
    ("client_type", "parties", "fragment"),
    [
        ("partnership", [person("Only Partner", "partner")], "at least two partners"),
        ("llp", [person("M One", "member"), person("M Two", "member")] * 0, "at least two"),
        ("private_company", [person("Holder", "shareholder", pct="100")], "at least one director"),
        ("individual", [person("Two", "individual"), person("Three", "individual")], "exactly one"),
        ("sole_proprietor", [person("X", "director")], "do not apply"),
        (
            "private_company",
            [
                person("D", "director", "shareholder", pct="60"),
                person("E", "shareholder", pct="50"),
            ],
            "more than 100%",
        ),
        (
            "private_company",
            [person("D", "director", pct="10")],
            "ownership is recorded for owners only",
        ),
    ],
)
def test_invalid_parties_are_refused_with_reasons(
    client_type: str, parties: list[Party], fragment: str
) -> None:
    problems = validate_parties(client_type, parties)
    assert any(fragment in p for p in problems), problems


def test_an_organisation_cannot_be_a_director() -> None:
    bad = Party(uuid.uuid4(), "organisation", "Corp Director Ltd", frozenset({"director"}))
    problems = validate_parties("private_company", [bad])
    assert any("organisation can only be an owner" in p for p in problems)


def test_client_type_from_profile() -> None:
    assert client_type_for_entity("private_limited") == "private_company"
    assert client_type_for_entity("sole_proprietorship") == "sole_proprietor"
    assert client_type_for_entity("llc") is None
    assert client_type_for_entity(None) is None


# ----------------------------------------------------------------------------- properties
shares = st.lists(
    st.decimals(min_value=0, max_value=60, places=2, allow_nan=False, allow_infinity=False),
    min_size=1,
    max_size=4,
)


@given(
    shares=shares,
    control=st.lists(st.booleans(), min_size=4, max_size=4),
    cc=st.sampled_from(["PK", "GB"]),
)
def test_properties_of_company_checklists(
    shares: list[Decimal], control: list[bool], cc: str
) -> None:
    assume(sum(shares) <= 100)  # more than 100% is refused (tested above)
    pack = load_pack("v1")
    parties = [
        person(f"Holder {n}", "director", "shareholder", pct=str(s), control=control[n])
        for n, s in enumerate(shares)
    ]
    facts: dict[str, Any] = {"sales_tax_registered": False, "income_tax_registered": True}
    first = build_checklist(pack, cc, "private_company", facts, parties)
    again = build_checklist(pack, cc, "private_company", facts, parties)
    assert first == again  # deterministic

    rule = pack.beneficial_ownership.by_jurisdiction[cc].comparison
    threshold = pack.beneficial_ownership.threshold
    for p in parties:
        pct = p.ownership_percent or Decimal(0)
        expected = (pct > threshold if rule == "gt" else pct >= threshold) or p.has_control
        assert (p.id in first.beneficial_owners) is expected
        # every director has exactly one identity item
        assert sum(1 for i in first.items if i.party_id == p.id and i.code == f"{cc}.ID") == 1
    keys = [(i.code, i.party_id) for i in first.items]
    assert len(keys) == len(set(keys))  # never two items for the same requirement and party
    assert (not first.beneficial_owners) == any(
        e.code == "no_beneficial_owner_identified" for e in first.escalations
    )


# ----------------------------------------------------------------------------- production basis
class _NoSession:
    pass


def _active(content: dict[str, Any]) -> ActivePolicy:
    return ActivePolicy(code="X", version=2, content=content, effective_from=date(2027, 1, 1))


@pytest.mark.asyncio
async def test_production_basis_needs_all_three_policies_to_match(
    pack: KycPack, monkeypatch: pytest.MonkeyPatch
) -> None:
    good: dict[str, dict[str, Any] | None] = {
        "KYC-02": {"document_pack": pack.reference},
        "KYC-03": {"beneficial_owner_threshold_percent": "25.0"},
        "KYC-05": {
            "identity_document_must_be_unexpired": True,
            "registry_extract_max_age_days": 90,
            "proof_of_address_max_age_days": 90,
        },
    }
    current: dict[str, dict[str, Any] | None] = dict(good)

    async def fake_active(_s: object, code: str) -> ActivePolicy | None:
        content = current.get(code)
        return None if content is None else _active(content)

    monkeypatch.setattr(basis_module, "active_policy", fake_active)
    result = await basis_module.production_basis(_NoSession(), pack)  # type: ignore[arg-type]
    assert result["production_ready"] is True

    current["KYC-02"] = {"document_pack": {**pack.reference, "sha256": "0" * 64}}
    assert (await basis_module.production_basis(_NoSession(), pack))["production_ready"] is False  # type: ignore[arg-type]

    current = dict(good)
    current["KYC-05"] = None  # still a draft
    result = await basis_module.production_basis(_NoSession(), pack)  # type: ignore[arg-type]
    assert result["production_ready"] is False
    assert [c["policy"] for c in result["policies"] if not c["active"]] == ["KYC-05"]

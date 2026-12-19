"""Deterministic KYC checklist engine (Phase 1 Step 1.3b, ADR-0021).

Given a document pack, the client's jurisdiction and client type, a few facts about registration,
and the parties the client declared (proprietor, partners, members, directors, shareholders,
authorised signatories), the engine decides:

* who the beneficial owners are, from ownership percentages and control (KYC-03). The
  comparison (`more than` or `at least` the threshold) comes from the pack per jurisdiction;
* which documents are needed and in which state: required, optional, not_applicable or
  registration_pending (KYC-02 document states);
* which matters must go to a human because the engine cannot resolve them (for example an
  owner that is itself a company, whose individual owners must be traced). These are the
  mandatory escalations of RISK-03; the engine never clears them.

This module is pure: no database, no clock, no model. The same input always gives the same
output, which the tests check property by property.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from azinco_api.kyc.pack import KycPack, Requirement

FactValue = bool | Literal["pending"]
PartyKind = Literal["person", "organisation"]
ItemState = Literal["required", "optional", "not_applicable", "registration_pending"]

# Declared roles each client type accepts (authorised_signatory is accepted everywhere).
ROLES_FOR_TYPE: dict[str, frozenset[str]] = {
    "individual": frozenset({"individual", "authorised_signatory"}),
    "sole_proprietor": frozenset({"proprietor", "authorised_signatory"}),
    "partnership": frozenset({"partner", "authorised_signatory"}),
    "llp": frozenset({"member", "authorised_signatory"}),
    "private_company": frozenset({"director", "shareholder", "authorised_signatory"}),
}
# Roles that carry an ownership share.
OWNER_ROLES = frozenset({"proprietor", "partner", "member", "shareholder"})
# Roles an organisation (rather than a person) may hold.
ORGANISATION_ROLES = frozenset({"partner", "member", "shareholder"})
# Client types for which beneficial owners are worked out (legal persons and partnerships).
BO_TYPES = frozenset({"partnership", "llp", "private_company"})
HUNDRED = Decimal(100)


class ChecklistInputError(ValueError):
    """The declared parties or facts cannot produce a checklist. `problems` lists each issue."""

    def __init__(self, code: str, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.code = code
        self.problems = problems


@dataclass(frozen=True)
class Party:
    id: uuid.UUID
    kind: PartyKind
    full_name: str
    roles: frozenset[str]
    ownership_percent: Decimal | None = None
    has_control: bool = False


@dataclass(frozen=True)
class PlannedItem:
    code: str
    title: str
    party_id: uuid.UUID | None
    state: ItemState
    basis: str
    recency: str | None
    accepted_forms: tuple[str, ...]
    source: str


@dataclass(frozen=True)
class Escalation:
    code: str
    party_id: uuid.UUID | None
    detail: str


@dataclass(frozen=True)
class ChecklistPlan:
    items: tuple[PlannedItem, ...]
    beneficial_owners: tuple[uuid.UUID, ...]
    escalations: tuple[Escalation, ...]
    bo_rule: Mapping[str, object] = field(default_factory=dict)


def validate_parties(client_type: str, parties: Iterable[Party]) -> list[str]:
    """Every problem with the declared parties for this client type (empty when valid)."""
    plist = list(parties)
    problems: list[str] = []
    allowed = ROLES_FOR_TYPE[client_type]
    for p in plist:
        if not p.roles:
            problems.append(f"{p.full_name}: no role given")
        bad = sorted(p.roles - allowed)
        if bad:
            problems.append(f"{p.full_name}: role(s) {bad} do not apply to {client_type}")
        if p.kind == "organisation":
            if p.roles - ORGANISATION_ROLES:
                problems.append(f"{p.full_name}: an organisation can only be an owner")
            if p.has_control:
                problems.append(f"{p.full_name}: control is recorded for individuals only")
        if p.ownership_percent is not None:
            if not (p.roles & OWNER_ROLES):
                problems.append(f"{p.full_name}: ownership is recorded for owners only")
            if not (Decimal(0) <= p.ownership_percent <= HUNDRED):
                problems.append(f"{p.full_name}: ownership must be between 0 and 100")

    def count(role: str) -> int:
        return sum(1 for p in plist if role in p.roles)

    if client_type == "individual" and count("individual") != 1:
        problems.append("an individual client has exactly one person with the role 'individual'")
    if client_type == "sole_proprietor" and count("proprietor") != 1:
        problems.append("a sole proprietorship has exactly one proprietor")
    if client_type == "partnership" and count("partner") < 2:
        problems.append("a partnership has at least two partners")
    if client_type == "llp" and count("member") < 2:
        problems.append("an LLP has at least two members")
    if client_type == "private_company" and count("director") < 1:
        problems.append("a company has at least one director")
    for role in ("individual", "proprietor"):
        if any(role in p.roles and p.kind != "person" for p in plist):
            problems.append(f"the {role} must be a person")
    total = sum((p.ownership_percent or Decimal(0)) for p in plist)
    if total > HUNDRED:
        problems.append(f"declared ownership adds up to {total}%, more than 100%")
    return problems


def _meets(percent: Decimal | None, threshold: Decimal, comparison: str) -> bool:
    if percent is None:
        return False
    return percent > threshold if comparison == "gt" else percent >= threshold


def beneficial_owners(
    pack: KycPack, jurisdiction: str, client_type: str, parties: Iterable[Party]
) -> tuple[list[uuid.UUID], list[Escalation]]:
    """Persons who own or control enough (KYC-03); escalations for what must be traced."""
    if client_type not in BO_TYPES:
        return [], []
    bo = pack.beneficial_ownership
    rule = bo.by_jurisdiction[jurisdiction]
    owners: list[uuid.UUID] = []
    escalations: list[Escalation] = []
    for p in parties:
        meets = _meets(p.ownership_percent, bo.threshold, rule.comparison)
        if p.kind == "organisation":
            if meets and bo.trace_indirect_ownership:
                escalations.append(
                    Escalation(
                        "unresolved_beneficial_ownership",
                        p.id,
                        f"{p.full_name} is an owner that is not a person; the individuals who "
                        "own or control it must be identified.",
                    )
                )
            continue
        if meets or (bo.effective_control_regardless_of_percent and p.has_control):
            owners.append(p.id)
    if not owners:
        escalations.append(
            Escalation(
                "no_beneficial_owner_identified",
                None,
                "No individual meets the ownership or control test; the reviewer records who "
                "exercises control (for example the senior managing official).",
            )
        )
    return owners, escalations


def _client_state(
    req: Requirement, facts: Mapping[str, FactValue], missing: set[str]
) -> tuple[ItemState, str] | None:
    if req.state != "conditional":
        return req.state, "always"
    if req.condition is None or req.if_false is None:  # guaranteed by pack validation
        raise ValueError(f"{req.code}: incomplete condition")
    if req.condition not in facts:
        missing.add(req.condition)
        return None
    value = facts[req.condition]
    if value == "pending":
        return "registration_pending", f"{req.condition}=pending"
    if value is True:
        return "required", f"{req.condition}=true"
    return req.if_false, f"{req.condition}=false"


def build_checklist(
    pack: KycPack,
    jurisdiction: str,
    client_type: str,
    facts: Mapping[str, FactValue],
    parties: Iterable[Party],
) -> ChecklistPlan:
    """The checklist for one client. Raises `ChecklistInputError` on invalid input."""
    rules = pack.rules(jurisdiction, client_type)
    plist = list(parties)
    problems = validate_parties(client_type, plist)
    if problems:
        raise ChecklistInputError("parties_invalid", problems)

    owners, escalations = beneficial_owners(pack, jurisdiction, client_type, plist)
    owner_set = set(owners)
    identity_forms = pack.jurisdictions[jurisdiction].identity_forms

    missing: set[str] = set()
    client_items: list[PlannedItem] = []
    for req in rules.requirements:
        if req.subject != "client":
            continue
        decided = _client_state(req, facts, missing)
        if decided is None:
            continue
        client_state, basis = decided
        client_items.append(
            PlannedItem(
                req.code,
                req.title,
                None,
                client_state,
                basis,
                req.recency,
                req.accepted_forms,
                req.source,
            )
        )
    if missing:
        raise ChecklistInputError(
            "facts_missing", [f"answer needed: {name}" for name in sorted(missing)]
        )

    party_items: list[PlannedItem] = []
    for p in plist:
        if p.kind != "person":
            continue
        roles = set(p.roles) | ({"beneficial_owner"} if p.id in owner_set else set())
        for req in rules.requirements:
            if req.subject != "party" or not (roles & set(req.roles)):
                continue
            state: ItemState = "optional" if req.state == "optional" else "required"
            forms = req.accepted_forms or (identity_forms if req.recency == "identity" else ())
            matched = ",".join(sorted(roles & set(req.roles)))
            party_items.append(
                PlannedItem(
                    req.code,
                    req.title,
                    p.id,
                    state,
                    f"role:{matched}",
                    req.recency,
                    forms,
                    req.source,
                )
            )

    rule = pack.beneficial_ownership.by_jurisdiction[jurisdiction]
    return ChecklistPlan(
        items=(*client_items, *party_items),
        beneficial_owners=tuple(owners),
        escalations=tuple(escalations),
        bo_rule={
            "threshold_percent": pack.beneficial_ownership.threshold_percent,
            "comparison": rule.comparison,
            "confirmed": rule.confirmed,
            "source": rule.source,
        },
    )


def client_type_for_entity(entity_type: str | None) -> str | None:
    """The KYC client type implied by the onboarding profile, when it is unambiguous."""
    return {
        "sole_proprietorship": "sole_proprietor",
        "partnership": "partnership",
        "private_limited": "private_company",
    }.get(entity_type or "")

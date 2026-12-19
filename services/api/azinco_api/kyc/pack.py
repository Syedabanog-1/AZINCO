"""KYC document packs: load and validate (Phase 1 Step 1.3b, ADR-0021).

A document pack lists, per jurisdiction and client type, the documents a client provides before
acceptance (KYC Policy v1.1 s2; Base Standard §9.6). Packs live in
`rule-packs/kyc/documents/<version>/pack.json`, are never edited once published, and are
identified by id, version and the SHA-256 of the file. The platform treats a pack as approved
only when the ACTIVE version of policy KYC-02 names exactly that id, version and SHA-256
(see `production_basis`).

Validation is strict: an unknown key, role, state, condition or recency rule refuses the pack.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from azinco_api.onboarding.coa import rule_packs_dir

PACK_ID = "azinco-kyc-documents"

ClientType = Literal["individual", "sole_proprietor", "partnership", "llp", "private_company"]
CLIENT_TYPES: tuple[ClientType, ...] = (
    "individual",
    "sole_proprietor",
    "partnership",
    "llp",
    "private_company",
)
# Roles a client declares for a party. `beneficial_owner` is never declared: the engine derives
# it from ownership and control (KYC-03).
DeclaredRole = Literal[
    "individual",
    "proprietor",
    "partner",
    "member",
    "director",
    "shareholder",
    "authorised_signatory",
]
DECLARED_ROLES: tuple[str, ...] = (
    "individual",
    "proprietor",
    "partner",
    "member",
    "director",
    "shareholder",
    "authorised_signatory",
)
ROLES: tuple[str, ...] = (*DECLARED_ROLES, "beneficial_owner")
Condition = Literal["income_tax_registered", "sales_tax_registered", "firm_registered"]
CONDITIONS: tuple[str, ...] = ("income_tax_registered", "sales_tax_registered", "firm_registered")
Recency = Literal["identity", "registry_extract", "proof_of_address"]


class KycPackError(ValueError):
    """The pack file is missing or breaks a pack rule."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Requirement(_Strict):
    code: str = Field(pattern=r"^(PK|GB)\.[A-Z0-9_.]{2,40}$")
    title: str = Field(min_length=3, max_length=200)
    subject: Literal["client", "party"]
    roles: tuple[str, ...] = ()
    state: Literal["required", "optional", "conditional"]
    condition: Condition | None = None
    if_false: Literal["not_applicable", "registration_pending"] | None = None
    recency: Recency | None = None
    accepted_forms: tuple[str, ...] = ()
    source: str = Field(min_length=3, max_length=200)

    @model_validator(mode="after")
    def _consistent(self) -> Requirement:
        if self.subject == "party":
            if not self.roles:
                raise ValueError(f"{self.code}: a party requirement names its roles")
            unknown = set(self.roles) - set(ROLES)
            if unknown:
                raise ValueError(f"{self.code}: unknown roles {sorted(unknown)}")
        elif self.roles:
            raise ValueError(f"{self.code}: only party requirements name roles")
        if (self.state == "conditional") != (self.condition is not None):
            raise ValueError(f"{self.code}: a conditional requirement names exactly one condition")
        if (self.state == "conditional") != (self.if_false is not None):
            raise ValueError(f"{self.code}: a conditional requirement says what applies if false")
        return self


class ClientTypeRules(_Strict):
    title: str
    requirements: tuple[Requirement, ...] = Field(min_length=1)

    @field_validator("requirements")
    @classmethod
    def _unique_codes(cls, v: tuple[Requirement, ...]) -> tuple[Requirement, ...]:
        codes = [r.code for r in v]
        if len(codes) != len(set(codes)):
            raise ValueError("requirement codes repeat within a client type")
        return v


class JurisdictionRules(_Strict):
    name: str
    identity_forms: tuple[str, ...] = Field(min_length=1)
    client_types: dict[ClientType, ClientTypeRules]

    @model_validator(mode="after")
    def _all_types(self) -> JurisdictionRules:
        missing = set(CLIENT_TYPES) - set(self.client_types)
        if missing:
            raise ValueError(f"client types missing: {sorted(missing)}")
        return self


class BoJurisdiction(_Strict):
    comparison: Literal["gt", "gte"]
    source: str
    confirmed: bool


class BeneficialOwnership(_Strict):
    threshold_percent: str
    effective_control_regardless_of_percent: bool
    trace_indirect_ownership: bool
    by_jurisdiction: dict[str, BoJurisdiction]

    @field_validator("threshold_percent")
    @classmethod
    def _percent(cls, v: str) -> str:
        try:
            d = Decimal(v)
        except InvalidOperation as exc:
            raise ValueError("threshold_percent must be a decimal string") from exc
        if not (Decimal(0) < d < Decimal(100)):
            raise ValueError("threshold_percent must be between 0 and 100")
        return v

    @property
    def threshold(self) -> Decimal:
        return Decimal(self.threshold_percent)


class RecencyRules(_Strict):
    identity_must_be_unexpired: bool
    registry_extract_max_age_days: int = Field(ge=1, le=3650)
    proof_of_address_max_age_days: int = Field(ge=1, le=3650)


class KycPack(_Strict):
    pack_id: Literal["azinco-kyc-documents"]
    version: str = Field(pattern=r"^v[1-9][0-9]{0,2}$")
    status: Literal["draft", "approved"]
    prepared_on: str
    policy_codes: tuple[str, ...]
    approvals_required: tuple[str, ...]
    note: str
    recency: RecencyRules
    beneficial_ownership: BeneficialOwnership
    jurisdictions: dict[str, JurisdictionRules]
    sha256: str = ""

    @model_validator(mode="after")
    def _bo_for_every_jurisdiction(self) -> KycPack:
        missing = set(self.jurisdictions) - set(self.beneficial_ownership.by_jurisdiction)
        if missing:
            raise ValueError(f"beneficial ownership rule missing for {sorted(missing)}")
        for cc, rules in self.jurisdictions.items():
            for ct in rules.client_types.values():
                for req in ct.requirements:
                    if not req.code.startswith(cc + "."):
                        raise ValueError(f"{req.code} is listed under {cc}")
        return self

    def rules(self, jurisdiction: str, client_type: str) -> ClientTypeRules:
        j = self.jurisdictions.get(jurisdiction)
        if j is None or client_type not in j.client_types:
            raise KycPackError(f"no document list for {jurisdiction}/{client_type}")
        return j.client_types[client_type]

    @property
    def reference(self) -> dict[str, str]:
        return {"id": self.pack_id, "version": self.version, "sha256": self.sha256}


def parse_pack(raw: bytes) -> KycPack:
    try:
        data: dict[str, Any] = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise KycPackError(f"pack is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise KycPackError("pack must be a JSON object")
    data["sha256"] = hashlib.sha256(raw).hexdigest()
    try:
        return KycPack.model_validate(data)
    except ValueError as exc:
        raise KycPackError(str(exc)) from exc


def pack_path(version: str) -> Path:
    return rule_packs_dir() / "kyc" / "documents" / version / "pack.json"


@lru_cache(maxsize=8)
def load_pack(version: str = "v1") -> KycPack:
    path = pack_path(version)
    if not path.is_file():
        raise KycPackError(f"KYC document pack {version} not found")
    pack = parse_pack(path.read_bytes())
    if pack.version != version:
        raise KycPackError(f"pack folder {version} holds version {pack.version}")
    return pack

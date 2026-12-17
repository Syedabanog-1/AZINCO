"""Onboarding chart-of-accounts selection and Client Mapping CSV validation (Step 1.1 / 1.7)."""

from __future__ import annotations

import csv
import io
import json
import os
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

USABLE_STATUSES = frozenset({"provisional", "active"})
MAPPING_COLUMNS = ("Client GL code", "Client account name", "Master GL code")
_VERSION_RE = re.compile(r"^v[1-9][0-9]*$")

# Maps `app.tenant_profiles` values to CoA template onboarding rule keys.
_ENTITY_TYPE_MAP = {
    "private_limited": "company",
    "llc": "company",
    "sole_proprietorship": "sole_proprietor",
    "partnership": "partnership",
    "other": "company",
}
_BUSINESS_TYPE_MAP = {
    "shop": "shop",
    "factory": "factory",
    "mall": "mall",
    "corporate": "corporate",
    "services": "other",
    "other": "other",
}


class CoaOnboardingError(ValueError):
    """Raised when template loading, account selection, or client mapping validation fails."""

    def __init__(self, problems: list[str] | str) -> None:
        if isinstance(problems, str):
            problems = [problems]
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True, slots=True)
class CoaAccount:
    code: str
    name: str
    template_class: str
    group: str
    statement_section: str
    normal_side: str
    core: bool
    ledger_class: str | None
    is_suspense: bool


@dataclass(frozen=True, slots=True)
class OnboardingRules:
    entity_type: dict[str, tuple[str, ...]]
    sales_tax_registered: tuple[str, ...]
    business_type: dict[str, tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class CoaTemplate:
    template_id: str
    version: str
    status: str
    accounts: tuple[CoaAccount, ...]
    rules: OnboardingRules | None = None

    @property
    def usable_for_clients(self) -> bool:
        return self.status in USABLE_STATUSES

    def by_code(self) -> dict[str, CoaAccount]:
        return {a.code: a for a in self.accounts}

    def select_for_profile(
        self,
        *,
        entity_type: str,
        business_type: str,
        sales_tax_registered: bool,
        include: Iterable[str] = (),
    ) -> list[CoaAccount]:
        """Select Core + profile-required + extra accounts; refuse draft or memorandum codes."""
        if not self.usable_for_clients:
            raise CoaOnboardingError(
                f"Chart template {self.version} is {self.status!r}; "
                "it must be approved by the Reviewer of Record before client onboarding."
            )

        index = self.by_code()
        wanted: set[str] = set()
        if self.rules is not None:
            mapped_entity = _ENTITY_TYPE_MAP.get(entity_type, entity_type)
            mapped_business = _BUSINESS_TYPE_MAP.get(business_type, business_type)
            if mapped_entity not in self.rules.entity_type:
                raise CoaOnboardingError(f"Unsupported entity_type {entity_type!r} for {self.version}")
            if mapped_business not in self.rules.business_type:
                raise CoaOnboardingError(
                    f"Unsupported business_type {business_type!r} for {self.version}"
                )
            wanted.update(self.rules.entity_type[mapped_entity])
            wanted.update(self.rules.business_type[mapped_business])
            if sales_tax_registered:
                wanted.update(self.rules.sales_tax_registered)

        extras = {c.strip() for c in include if c.strip()}
        wanted.update(extras)

        unknown = sorted(c for c in wanted if c not in index)
        if unknown:
            raise CoaOnboardingError(f"Unknown template codes: {', '.join(unknown)}")
        memo = sorted(c for c in wanted if index[c].ledger_class is None)
        if memo:
            raise CoaOnboardingError(
                f"Memorandum codes are off-ledger and cannot be selected: {', '.join(memo)}"
            )

        return [
            a
            for a in self.accounts
            if a.ledger_class is not None and (a.core or a.code in wanted)
        ]


@dataclass(frozen=True, slots=True)
class ClientMappingEntry:
    client_gl_code: str
    client_account_name: str
    master_gl_code: str
    master_account_name: str
    ledger_class: str


def resolve_rule_packs_dir() -> Path:
    """Locate `rule-packs/` via `AZINCO_RULE_PACKS_DIR` or by walking up from this module."""
    if env := os.environ.get("AZINCO_RULE_PACKS_DIR"):
        return Path(env)
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "rule-packs"
        if candidate.is_dir():
            return candidate
    raise CoaOnboardingError("rule-packs directory not found (set AZINCO_RULE_PACKS_DIR)")


def load_coa_template(version: str = "v1") -> CoaTemplate:
    """Load a master CoA template version from `rule-packs/coa/master/<version>`."""
    if not _VERSION_RE.match(version):
        raise CoaOnboardingError(f"Invalid template version {version!r}")
    version_dir = resolve_rule_packs_dir() / "coa" / "master" / version
    meta_path = version_dir / "template.json"
    if not meta_path.is_file():
        raise CoaOnboardingError(f"CoA template {version!r} does not exist")

    meta: dict[str, Any] = json.loads(meta_path.read_text("utf-8"))
    mapping: dict[str, str | None] = meta["ledger_class"]
    suspense = set(meta.get("suspense_codes", []))

    accounts: list[CoaAccount] = []
    with (version_dir / meta["accounts_file"]).open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            cls = row["Class"]
            accounts.append(
                CoaAccount(
                    code=row["GL code"],
                    name=row["Account name"],
                    template_class=cls,
                    group=row["Account group"],
                    statement_section=row["Statement section"],
                    normal_side=row["Normal side"],
                    core=row["Setup"] == "Core",
                    ledger_class=mapping.get(cls),
                    is_suspense=row["GL code"] in suspense,
                )
            )

    rules: OnboardingRules | None = None
    if raw_rules := meta.get("onboarding_rules"):
        rules = OnboardingRules(
            entity_type={k: tuple(v) for k, v in raw_rules["entity_type"].items()},
            sales_tax_registered=tuple(raw_rules["sales_tax_registered"]),
            business_type={k: tuple(v) for k, v in raw_rules["business_type"].items()},
        )

    return CoaTemplate(
        template_id=meta["template_id"],
        version=meta["version"],
        status=meta["status"],
        accounts=tuple(accounts),
        rules=rules,
    )


def parse_client_mapping_csv(
    csv_content: str, template: CoaTemplate
) -> list[ClientMappingEntry]:
    """Parse and validate a Client Mapping CSV against `template`."""
    if not template.usable_for_clients:
        raise CoaOnboardingError(
            f"Chart template {template.version} is {template.status!r}; "
            "it must be approved before validating client mappings."
        )

    index = template.by_code()
    reader = csv.DictReader(io.StringIO(csv_content.lstrip("\ufeff")))
    missing = [c for c in MAPPING_COLUMNS if c not in (reader.fieldnames or ())]
    if missing:
        raise CoaOnboardingError(f"Client mapping CSV is missing columns: {', '.join(missing)}")

    problems: list[str] = []
    seen: dict[str, str] = {}
    entries: list[ClientMappingEntry] = []

    for line_no, row in enumerate(reader, start=2):
        client_code = (row.get("Client GL code") or "").strip()
        client_name = (row.get("Client account name") or "").strip()
        master_code = (row.get("Master GL code") or "").strip()
        if not client_code and not client_name and not master_code:
            continue
        if not client_code or not master_code:
            problems.append(f"line {line_no}: both Client GL code and Master GL code are required")
            continue
        if client_code in seen:
            if seen[client_code] != master_code:
                problems.append(f"line {line_no}: client GL code {client_code!r} is mapped twice")
            continue
        account = index.get(master_code)
        if account is None:
            problems.append(
                f"line {line_no}: master GL code {master_code!r} is not in template {template.version}"
            )
            continue
        if account.ledger_class is None:
            problems.append(
                f"line {line_no}: master GL code {master_code!r} is a memorandum code and cannot post"
            )
            continue
        seen[client_code] = master_code
        entries.append(
            ClientMappingEntry(
                client_gl_code=client_code,
                client_account_name=client_name or account.name,
                master_gl_code=master_code,
                master_account_name=account.name,
                ledger_class=account.ledger_class,
            )
        )

    if not entries and not problems:
        problems.append("Client mapping CSV contains no mapping rows")

    if problems:
        raise CoaOnboardingError(problems)
    return entries


def ledger_account_payloads(
    accounts: Sequence[CoaAccount], entity_id: str, currency: str | None = None
) -> list[dict[str, object]]:
    """Build `POST /internal/ledger/accounts` payloads for selected accounts."""
    return [
        {
            "entity_id": entity_id,
            "code": a.code,
            "name": a.name,
            "account_class": a.ledger_class,
            "is_suspense": a.is_suspense,
            "currency": currency,
        }
        for a in accounts
        if a.ledger_class is not None
    ]

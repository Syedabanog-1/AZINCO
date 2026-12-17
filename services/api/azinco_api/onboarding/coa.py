"""Onboarding: chart-of-accounts selection and Client Mapping validation (Step 1.7, ADR-0017).

The template is loaded and validated by `azinco_common.coa.load_template` - the same code the
Ledger Service uses - so a template that fails any rule (source hash, code ranges, classes,
statement sections, onboarding rules, approval record) is never used for a client.

Profile -> template rule keys:

* entity type: private limited and LLC -> `company`; sole proprietorship -> `sole_proprietor`;
  partnership -> `partnership`. Entity type `other` adds **no** entity accounts: its equity
  accounts are chosen explicitly (`include_codes`) and the response says so. It is never treated
  as a company by default.
* business type: shop, factory, mall, corporate as named; services and other -> `other`.
* sales-tax registration comes from the profile's own `sales_tax_registered` flag, never from
  the presence of an income-tax number.

A template version without onboarding rules (v1) gives Core plus `include_codes` only; the
response lists that as a note. Draft templates are refused (BS §8.7).
"""

from __future__ import annotations

import csv
import io
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from azinco_common.coa import CoaTemplate, CoaTemplateError, TemplateAccount, load_template

MAPPING_COLUMNS = ("Client GL code", "Client account name", "Master GL code")
MAX_MAPPING_ROWS = 5000
_VERSION = re.compile(r"^v[1-9][0-9]{0,2}$")
_CLIENT_CODE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._/-]{0,39}$")

ENTITY_RULE_KEY: dict[str, str | None] = {
    "private_limited": "company",
    "llc": "company",
    "sole_proprietorship": "sole_proprietor",
    "partnership": "partnership",
    "other": None,
}
BUSINESS_RULE_KEY: dict[str, str] = {
    "shop": "shop",
    "factory": "factory",
    "mall": "mall",
    "corporate": "corporate",
    "services": "other",
    "other": "other",
}


class CoaOnboardingError(ValueError):
    """Selection or mapping refused; `problems` lists every reason found."""

    def __init__(self, problems: list[str] | str) -> None:
        self.problems = [problems] if isinstance(problems, str) else problems
        super().__init__("; ".join(self.problems))


@dataclass(frozen=True, slots=True)
class Selection:
    template: CoaTemplate
    accounts: tuple[TemplateAccount, ...]
    notes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ClientMappingEntry:
    client_gl_code: str
    client_account_name: str
    master_gl_code: str
    master_account_name: str
    ledger_class: str


def rule_packs_dir() -> Path:
    """`AZINCO_RULE_PACKS_DIR`, or the repository's `rule-packs/` found above this module."""
    if env := os.environ.get("AZINCO_RULE_PACKS_DIR"):
        return Path(env)
    for parent in Path(__file__).resolve().parents:
        if (parent / "rule-packs" / "coa").is_dir():
            return parent / "rule-packs"
    raise CoaOnboardingError("chart-of-accounts templates not found (set AZINCO_RULE_PACKS_DIR)")


def load_master_template(version: str) -> CoaTemplate:
    """Load and validate `rule-packs/coa/master/<version>`."""
    if not _VERSION.match(version):
        raise CoaOnboardingError(f"invalid template version {version!r}")
    path = rule_packs_dir() / "coa" / "master" / version
    if not (path / "template.json").is_file():
        raise CoaOnboardingError(f"chart template {version} does not exist")
    try:
        return load_template(path)
    except CoaTemplateError as exc:
        raise CoaOnboardingError(f"chart template {version} failed validation: {exc}") from exc


def select_for_profile(
    template: CoaTemplate,
    *,
    entity_type: str,
    business_type: str,
    sales_tax_registered: bool,
    include: Iterable[str] = (),
) -> Selection:
    """Core + the accounts the template's onboarding rules require for this profile + `include`."""
    if not template.usable_for_clients:
        raise CoaOnboardingError(
            f"chart template {template.version} is {template.status!r}; it needs approval by "
            "the Reviewer of Record before it can be used for a client"
        )
    if entity_type not in ENTITY_RULE_KEY:
        raise CoaOnboardingError(f"unknown entity type {entity_type!r}")
    if business_type not in BUSINESS_RULE_KEY:
        raise CoaOnboardingError(f"unknown business type {business_type!r}")

    notes: list[str] = []
    required: list[str] = []
    rules = template.rules
    if rules is None:
        notes.append(
            f"Chart template {template.version} has no profile rules: Core accounts plus the "
            "accounts you add are selected. Add equity and tax accounts for this client."
        )
    else:
        entity_key = ENTITY_RULE_KEY[entity_type]
        if entity_key is None:
            notes.append(
                "Entity type 'other': no equity accounts are added automatically; add the "
                "client's capital and retained-earnings accounts to the selection."
            )
        else:
            required.extend(rules.entity_type[entity_key])
        required.extend(rules.business_type[BUSINESS_RULE_KEY[business_type]])
        if sales_tax_registered:
            required.extend(rules.sales_tax_registered)

    extras = [c.strip() for c in include if c.strip()]
    try:
        accounts = template.select(include=[*required, *extras])
    except CoaTemplateError as exc:
        raise CoaOnboardingError(str(exc)) from exc
    return Selection(template, tuple(accounts), tuple(notes))


def parse_client_mapping_csv(
    csv_content: str, template: CoaTemplate, selected_codes: Iterable[str]
) -> list[ClientMappingEntry]:
    """Validate the client's mapping against the template and the tenant's selected accounts.

    Refuses: missing columns, empty codes, a client code mapped to two master codes, unknown or
    memorandum master codes, and master codes outside the tenant's selection (they would have no
    ledger account; add them to the selection first). Every problem is listed at once.
    """
    index = template.by_code()
    selected = set(selected_codes)
    reader = csv.DictReader(io.StringIO(csv_content.lstrip("\ufeff")))
    missing = [c for c in MAPPING_COLUMNS if c not in (reader.fieldnames or ())]
    if missing:
        raise CoaOnboardingError(f"client mapping is missing columns: {', '.join(missing)}")

    problems: list[str] = []
    seen: dict[str, str] = {}
    entries: list[ClientMappingEntry] = []
    not_selected: set[str] = set()
    for line, row in enumerate(reader, start=2):
        client_code = (row.get("Client GL code") or "").strip()
        client_name = (row.get("Client account name") or "").strip()
        master_code = (row.get("Master GL code") or "").strip()
        if not (client_code or client_name or master_code):
            continue
        if len(entries) + len(problems) >= MAX_MAPPING_ROWS:
            problems.append(f"more than {MAX_MAPPING_ROWS} rows")
            break
        where = f"line {line}"
        if not client_code or not master_code:
            problems.append(f"{where}: Client GL code and Master GL code are both required")
            continue
        if not _CLIENT_CODE.match(client_code):
            problems.append(f"{where}: client GL code {client_code!r} has unsupported characters")
            continue
        if client_code in seen:
            if seen[client_code] != master_code:
                problems.append(f"{where}: client GL code {client_code} is mapped twice")
            continue
        account = index.get(master_code)
        if account is None:
            problems.append(f"{where}: {master_code} is not in chart template {template.version}")
            continue
        if account.ledger_class is None:
            problems.append(f"{where}: {master_code} is a memorandum code and never posts")
            continue
        if master_code not in selected:
            not_selected.add(master_code)
            continue
        seen[client_code] = master_code
        entries.append(
            ClientMappingEntry(
                client_gl_code=client_code,
                client_account_name=client_name[:200] or account.name,
                master_gl_code=master_code,
                master_account_name=account.name,
                ledger_class=account.ledger_class,
            )
        )
    if not_selected:
        problems.append(
            "master codes not in this client's selected chart (add them to the selection "
            f"first): {', '.join(sorted(not_selected))}"
        )
    if not entries and not problems:
        problems.append("client mapping has no rows")
    if problems:
        raise CoaOnboardingError(problems)
    return entries

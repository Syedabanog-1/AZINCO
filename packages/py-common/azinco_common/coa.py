"""Chart-of-accounts template: load, validate and select accounts (BS §6.2, ADR-0017).

Shared by the API (onboarding selection, client mapping) and the Ledger Service.

The template is data, not code: `rule-packs/coa/<template>/<version>/` holds the provided workbook,
`accounts.csv` (what code reads) and `template.json` (metadata, ledger-class mapping, suspense
codes). Loading checks every rule below and refuses the whole template on any error - a partly
valid chart of accounts is never used.

Rules (from the template's own setup guide and BS §6.2):
* codes are 5 digits, unique; the first digit is the class range (1 Assets ... 9 Memorandum);
* the statement section agrees with the class (an asset sits in current / non-current assets, a
  liability in current / non-current liabilities, and so on);
* normal side is Dr or Cr, "Either" only for Clearing, "Memo" only for Memorandum;
* Setup is "Core" or "If applicable";
* Memorandum codes are tracking only - they never become ledger accounts (no trial balance);
* Clearing codes are temporary controls (ledger class `clearing`), reclassified before reporting;
* suspense codes (BS §6.4(5)) must be Clearing codes;
* onboarding rules (v2+) name only existing, non-memorandum codes and known keys;
* a template whose status is `draft` cannot be used for a client until the Reviewer of Record
  approves it (BS §8.7); its approval record must then name the approver and date.

The normal side is the typical balance, not a posting restriction, so it is kept as metadata only.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

LedgerClass = Literal[
    "asset", "liability", "equity", "revenue", "cogs", "opex", "other", "tax", "clearing"
]
LEDGER_CLASSES: frozenset[str] = frozenset(
    ("asset", "liability", "equity", "revenue", "cogs", "opex", "other", "tax", "clearing")
)

COLUMNS = (
    "GL code",
    "Account name",
    "Class",
    "Account group",
    "Statement section",
    "Suggested reporting line",
    "Normal side",
    "Setup",
    "Audit lead",
    "Posting note",
)
RANGE_CLASSES: dict[str, frozenset[str]] = {
    "1": frozenset({"Assets"}),
    "2": frozenset({"Liabilities", "Clearing"}),
    "3": frozenset({"Equity"}),
    "4": frozenset({"Revenue"}),
    "5": frozenset({"Cost of revenue"}),
    "6": frozenset({"Operating expenses"}),
    "7": frozenset({"Other income and expenses"}),
    "8": frozenset({"Income tax"}),
    "9": frozenset({"Memorandum"}),
}
CLASS_SECTIONS: dict[str, frozenset[str]] = {
    "Assets": frozenset({"Current assets", "Non-current assets"}),
    "Liabilities": frozenset({"Current liabilities", "Non-current liabilities"}),
    "Clearing": frozenset({"Temporary control"}),
    "Equity": frozenset({"Equity"}),
    "Revenue": frozenset({"Profit or loss"}),
    "Cost of revenue": frozenset({"Profit or loss"}),
    "Operating expenses": frozenset({"Profit or loss"}),
    "Other income and expenses": frozenset({"Profit or loss"}),
    "Income tax": frozenset({"Profit or loss"}),
    "Memorandum": frozenset({"Off-ledger"}),
}
SETUP_VALUES = frozenset({"Core", "If applicable"})
USABLE_STATUSES = frozenset({"provisional", "active"})
ENTITY_TYPES = frozenset({"company", "sole_proprietor", "partnership"})
BUSINESS_TYPES = frozenset({"shop", "factory", "mall", "corporate", "other"})
_CODE = re.compile(r"^[1-9][0-9]{4}$")


class CoaTemplateError(ValueError):
    """The template breaks a rule; the message lists every problem found."""


@dataclass(frozen=True, slots=True)
class TemplateAccount:
    code: str
    name: str
    template_class: str
    group: str
    statement_section: str
    reporting_line: str
    normal_side: str
    core: bool
    audit_lead: str
    posting_note: str
    ledger_class: LedgerClass | None  # None = memorandum, never a ledger account
    is_suspense: bool


@dataclass(frozen=True, slots=True)
class OnboardingRules:
    """Accounts added at onboarding from the client profile, on top of the Core list (v2+)."""

    entity_type: dict[str, tuple[str, ...]]
    sales_tax_registered: tuple[str, ...]
    business_type: dict[str, tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class ClientProfile:
    entity_type: str  # company | sole_proprietor | partnership
    business_type: str  # shop | factory | mall | corporate | other (BS §4.1)
    sales_tax_registered: bool


@dataclass(frozen=True, slots=True)
class CoaTemplate:
    template_id: str
    version: str
    status: str
    source_sha256: str
    accounts: tuple[TemplateAccount, ...]
    rules: OnboardingRules | None = None

    @property
    def usable_for_clients(self) -> bool:
        return self.status in USABLE_STATUSES

    def for_client(
        self, profile: ClientProfile, include: Iterable[str] = ()
    ) -> list[TemplateAccount]:
        """Core + accounts the onboarding rules require for this profile + chosen extras."""
        if self.rules is None:
            raise CoaTemplateError(f"template {self.version} has no onboarding rules")
        if profile.entity_type not in self.rules.entity_type:
            raise CoaTemplateError(f"unknown entity type {profile.entity_type!r}")
        if profile.business_type not in self.rules.business_type:
            raise CoaTemplateError(f"unknown business type {profile.business_type!r}")
        required = [
            *self.rules.entity_type[profile.entity_type],
            *self.rules.business_type[profile.business_type],
            *(self.rules.sales_tax_registered if profile.sales_tax_registered else ()),
        ]
        return self.select(include=[*required, *include])

    def by_code(self) -> dict[str, TemplateAccount]:
        return {a.code: a for a in self.accounts}

    def select(self, *, core: bool = True, include: Iterable[str] = ()) -> list[TemplateAccount]:
        """Ledger accounts for one client: the Core list (unless `core=False`) plus `include`.

        Raises for unknown codes and for memorandum codes, which never post (setup guide step 7),
        and for a draft template, which the Reviewer of Record has not approved yet.
        """
        if not self.usable_for_clients:
            raise CoaTemplateError(
                f"template {self.version} is {self.status!r}; it needs approval by the "
                "Reviewer of Record before it can be used for a client"
            )
        index = self.by_code()
        wanted = set(include)
        unknown = sorted(c for c in wanted if c not in index)
        if unknown:
            raise CoaTemplateError(f"unknown template codes: {', '.join(unknown)}")
        memo = sorted(c for c in wanted if index[c].ledger_class is None)
        if memo:
            raise CoaTemplateError(f"memorandum codes are not ledger accounts: {', '.join(memo)}")
        return [
            a
            for a in self.accounts
            if a.ledger_class is not None and ((core and a.core) or a.code in wanted)
        ]


def load_template(version_dir: Path) -> CoaTemplate:
    """Load and validate one template version directory."""
    meta = json.loads((version_dir / "template.json").read_text("utf-8"))
    problems: list[str] = []

    source = version_dir / meta["source_file"]
    if not source.is_file():
        problems.append(f"source file missing: {meta['source_file']}")
    elif hashlib.sha256(source.read_bytes()).hexdigest() != meta["source_sha256"]:
        problems.append("source file does not match source_sha256")

    mapping: dict[str, str | None] = meta["ledger_class"]
    for cls, ledger in mapping.items():
        if ledger is not None and ledger not in LEDGER_CLASSES:
            problems.append(f"class {cls!r} maps to unknown ledger class {ledger!r}")
    suspense = set(meta.get("suspense_codes", []))

    with (version_dir / meta["accounts_file"]).open(encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh)
        header = tuple(next(reader, ()))
        if header != COLUMNS:
            raise CoaTemplateError(f"unexpected columns: {header}")
        rows = list(reader)

    accounts: list[TemplateAccount] = []
    seen: set[str] = set()
    for n, row in enumerate(rows, start=2):
        if len(row) != len(COLUMNS):
            problems.append(f"line {n}: expected {len(COLUMNS)} columns")
            continue
        code, name, cls, group, section, line, side, setup, lead, note = row
        where = f"line {n} ({code})"
        if not _CODE.match(code):
            problems.append(f"{where}: code must be 5 digits")
        elif code in seen:
            problems.append(f"{where}: duplicate code")
        seen.add(code)
        if not name:
            problems.append(f"{where}: name is empty")
        if cls not in mapping:
            problems.append(f"{where}: class {cls!r} has no ledger mapping")
        elif code[:1] in RANGE_CLASSES and cls not in RANGE_CLASSES[code[:1]]:
            problems.append(f"{where}: class {cls!r} is outside code range {code[:1]}xxxx")
        if cls in CLASS_SECTIONS and section not in CLASS_SECTIONS[cls]:
            problems.append(f"{where}: statement section {section!r} does not fit class {cls!r}")
        if setup not in SETUP_VALUES:
            problems.append(f"{where}: setup {setup!r} is not Core / If applicable")
        expected_side = {"Clearing": {"Either"}, "Memorandum": {"Memo"}}.get(cls, {"Dr", "Cr"})
        if side not in expected_side:
            problems.append(f"{where}: normal side {side!r} not allowed for {cls!r}")
        if code in suspense and cls != "Clearing":
            problems.append(f"{where}: suspense code must be a Clearing account")
        accounts.append(
            TemplateAccount(
                code=code,
                name=name,
                template_class=cls,
                group=group,
                statement_section=section,
                reporting_line=line,
                normal_side=side,
                core=setup == "Core",
                audit_lead=lead,
                posting_note=note,
                ledger_class=cast("LedgerClass | None", mapping.get(cls)),
                is_suspense=code in suspense,
            )
        )
    rules = _rules(meta.get("onboarding_rules"), {a.code: a for a in accounts}, problems)
    status = meta.get("status")
    if status not in USABLE_STATUSES | {"draft"}:
        problems.append(f"status {status!r} is not draft / provisional / active")
    approval = meta.get("approval")
    approved = approval is not None and approval.get("approved_by") and approval.get("approved_on")
    if approval is not None and status in USABLE_STATUSES and not approved:
        problems.append("an approved template must record approved_by and approved_on")
    missing = sorted(suspense - seen)
    if missing:
        problems.append(f"suspense codes not in the template: {', '.join(missing)}")
    if meta.get("account_count") != len(accounts):
        problems.append(f"account_count is {meta.get('account_count')}, file has {len(accounts)}")
    if problems:
        raise CoaTemplateError("; ".join(problems))
    return CoaTemplate(
        template_id=meta["template_id"],
        version=meta["version"],
        status=meta["status"],
        source_sha256=meta["source_sha256"],
        accounts=tuple(accounts),
        rules=rules,
    )


def _rules(
    raw: dict[str, object] | None,
    index: dict[str, TemplateAccount],
    problems: list[str],
) -> OnboardingRules | None:
    if raw is None:
        return None

    def codes(where: str, value: object) -> tuple[str, ...]:
        if not isinstance(value, list):
            problems.append(f"onboarding rule {where} must be a list of codes")
            return ()
        for code in value:
            if code not in index:
                problems.append(f"onboarding rule {where}: unknown code {code}")
            elif index[code].ledger_class is None:
                problems.append(f"onboarding rule {where}: memorandum code {code}")
        return tuple(str(c) for c in value)

    def table(name: str, allowed: frozenset[str]) -> dict[str, tuple[str, ...]]:
        value = raw.get(name)
        if not isinstance(value, dict):
            problems.append(f"onboarding rule {name} is missing")
            return {}
        if set(value) != allowed:
            problems.append(f"onboarding rule {name} must have exactly: {sorted(allowed)}")
        return {k: codes(f"{name}.{k}", v) for k, v in value.items()}

    return OnboardingRules(
        entity_type=table("entity_type", ENTITY_TYPES),
        sales_tax_registered=codes("sales_tax_registered", raw.get("sales_tax_registered")),
        business_type=table("business_type", BUSINESS_TYPES),
    )


def account_payloads(
    accounts: Sequence[TemplateAccount], entity_id: str, currency: str | None = None
) -> list[dict[str, object]]:
    """Bodies for `POST /v1/ledger/accounts`, one per selected account."""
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

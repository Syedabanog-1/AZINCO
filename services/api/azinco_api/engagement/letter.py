"""Engagement letter template and renderer (Base Standard §9.1, §9.3, §9.4, §9.5, §5.3, §3).

The wording lives in `rule-packs/engagement/letter/<version>/template.json`, a versioned file with
a SHA-256 that policy ENG-01 must name before letters made from it go to real clients. This module:

* validates the template (every §9.1 clause present, every placeholder known, every option of
  every block written);
* validates the commercial terms the Platform Admin chooses (`EngagementTerms`), with money as
  `Decimal`;
* renders the letter as plain text. The text, and its SHA-256, is what the client accepts.

No figure in the letter is produced by a model: every value comes from the terms or the stored
client record, formatted by this code.
"""

from __future__ import annotations

import hashlib
import json
import string
from datetime import date
from decimal import Decimal
from functools import lru_cache
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from azinco_api.onboarding.coa import rule_packs_dir

DeliveryMode = Literal["mode_a", "mode_b", "mode_c", "mode_d"]
PaymentModel = Literal["advance_balance", "pay_on_completion", "retainer"]
FundsHandling = Literal["ledger", "segregated"]
Service = Literal[
    "bookkeeping",
    "bank_reconciliation",
    "management_reports",
    "financial_statements",
    "payroll_records",
    "sales_tax_records",
    "income_tax_records",
]

DELIVERY_MODES: tuple[str, ...] = ("mode_a", "mode_b", "mode_c", "mode_d")
PAYMENT_MODELS: tuple[str, ...] = ("advance_balance", "pay_on_completion", "retainer")
FUNDS_HANDLING: tuple[str, ...] = ("ledger", "segregated")
SERVICES: tuple[str, ...] = (
    "bookkeeping",
    "bank_reconciliation",
    "management_reports",
    "financial_statements",
    "payroll_records",
    "sales_tax_records",
    "income_tax_records",
)
MODE_TITLES = {
    "mode_a": "Mode A - Prepare and File",
    "mode_b": "Mode B - Prepare and Hand Over",
    "mode_c": "Mode C - Partner-Reviewed",
    "mode_d": "Mode D - Bookkeeping Only",
}
PAYMENT_TITLES = {
    "advance_balance": "Advance and balance",
    "pay_on_completion": "Pay on completion",
    "retainer": "Monthly retainer",
}

# Base Standard §9.1 (and §9.4, §9.5) clauses: each must be a section of the template.
REQUIRED_SECTIONS: tuple[str, ...] = (
    "parties",  # period covered
    "scope",
    "deliverables",
    "delivery_mode",
    "ai_disclosure",  # AI disclosure and consent
    "reviewer",
    "client_responsibilities",
    "fees",  # fees, payment model, funds handling
    "refunds_disputes",
    "timelines",  # turnaround, response period (§9.5), revision allowance
    "scope_change",  # §9.4
    "liability",
    "confidentiality",
    "data_processing",
    "governing_law",  # governing law and dispute resolution
    "termination",  # termination, data return and retention
)

# Placeholders a template may use, and the lists it may insert.
PLACEHOLDERS = frozenset(
    {
        "client_name",
        "jurisdiction_name",
        "period_start",
        "period_end",
        "fee_currency",
        "advance_percent",
        "credit_limit",
        "monthly_fee",
        "included_documents",
        "overage_rate",
        "notice_days",
        "invoice_due_days",
        "turnaround_days",
        "response_period_days",
        "revision_rounds",
        "reviewer_name",
        "reviewer_qualification",
        "reviewer_body",
        "governing_law",
        "disputes",
    }
)
LISTS = frozenset({"services", "deliverables"})
BLOCKS = {
    "delivery_mode": DELIVERY_MODES,
    "payment_model": PAYMENT_MODELS,
    "funds_handling": FUNDS_HANDLING,
}

MAX_PERIOD_DAYS = 3 * 366
OFFER_VALID_DAYS = 30


class LetterTemplateError(ValueError):
    """The template file is missing or invalid."""


class LetterError(ValueError):
    """The letter cannot be made for these terms."""


# ----------------------------------------------------------------------------- template
Paragraph = str | dict[str, str]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ReviewerOfRecord(_Strict):
    name: str = Field(min_length=3)
    qualification: str = Field(min_length=3)
    body: str = Field(min_length=3)


class JurisdictionText(_Strict):
    name: str = Field(min_length=2)
    governing_law: str = Field(min_length=5)
    disputes: str = Field(min_length=5)


class ServiceText(_Strict):
    title: str = Field(min_length=3)
    deliverable: str = Field(min_length=3)


class Section(_Strict):
    key: str
    title: str = Field(min_length=3)
    body: list[Paragraph] = Field(min_length=1)


class LetterTemplate(_Strict):
    template_id: str
    version: str = Field(pattern=r"^v[1-9][0-9]{0,2}$")
    status: Literal["draft", "approved"]
    prepared_on: date
    policy_code: Literal["ENG-01"]
    approvals_required: list[str]
    note: str
    reviewer_of_record: ReviewerOfRecord
    jurisdictions: dict[str, JurisdictionText]
    services: dict[str, ServiceText]
    blocks: dict[str, dict[str, list[str]]]
    sections: list[Section]
    sha256: str = ""

    @model_validator(mode="after")
    def _complete(self) -> LetterTemplate:
        keys = [s.key for s in self.sections]
        if len(set(keys)) != len(keys):
            raise ValueError("section keys must be unique")
        missing = [k for k in REQUIRED_SECTIONS if k not in keys]
        if missing:
            raise ValueError(f"the template lacks the Base Standard 9.1 sections {missing}")
        if set(self.services) != set(SERVICES):
            raise ValueError("the template must describe every service")
        for name, options in BLOCKS.items():
            block = self.blocks.get(name)
            if block is None or set(block) != set(options):
                raise ValueError(f"block {name} must have exactly the options {list(options)}")
            if any(not paragraphs for paragraphs in block.values()):
                raise ValueError(f"block {name} has an empty option")
        if set(self.blocks) != set(BLOCKS):
            raise ValueError(f"unknown blocks {sorted(set(self.blocks) - set(BLOCKS))}")
        for cc in self.jurisdictions:
            if len(cc) != 2 or not cc.isupper():
                raise ValueError(f"jurisdiction code {cc!r} must be two capital letters")
        texts: list[str] = []
        for section in self.sections:
            for para in section.body:
                if isinstance(para, str):
                    texts.append(para)
                elif set(para) == {"list"}:
                    if para["list"] not in LISTS:
                        raise ValueError(f"unknown list {para['list']!r}")
                elif set(para) == {"block"}:
                    if para["block"] not in BLOCKS:
                        raise ValueError(f"unknown block {para['block']!r}")
                else:
                    raise ValueError(f"a paragraph must be text, a list or a block: {para}")
        for block in self.blocks.values():
            for paragraphs in block.values():
                texts.extend(paragraphs)
        for t in texts:
            unknown = _fields(t) - PLACEHOLDERS
            if unknown:
                raise ValueError(f"unknown placeholders {sorted(unknown)} in: {t[:60]}")
        return self

    @property
    def reference(self) -> dict[str, str]:
        return {"id": self.template_id, "version": self.version, "sha256": self.sha256}


def _fields(text: str) -> set[str]:
    try:
        parsed = list(string.Formatter().parse(text))
    except ValueError as exc:
        raise ValueError(f"bad braces in: {text[:60]}") from exc
    names: set[str] = set()
    for _, name, spec, conv in parsed:
        if name is None:
            continue
        if not name.isidentifier() or spec or conv:
            raise ValueError(f"placeholders are plain names: {{{name}}}")
        names.add(name)
    return names


def parse_template(raw: bytes) -> LetterTemplate:
    try:
        data: Any = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LetterTemplateError(f"letter template is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise LetterTemplateError("letter template must be a JSON object")
    data["sha256"] = hashlib.sha256(raw).hexdigest()
    try:
        return LetterTemplate.model_validate(data)
    except ValueError as exc:
        raise LetterTemplateError(str(exc)) from exc


@lru_cache(maxsize=8)
def load_template(version: str = "v1") -> LetterTemplate:
    path = rule_packs_dir() / "engagement" / "letter" / version / "template.json"
    if not path.is_file():
        raise LetterTemplateError(f"engagement letter template {version} not found")
    template = parse_template(path.read_bytes())
    if template.version != version:
        raise LetterTemplateError(f"template folder {version} holds version {template.version}")
    return template


# ----------------------------------------------------------------------------- terms
Money = Annotated[Decimal, Field(gt=0, max_digits=16, decimal_places=4)]


class EngagementTerms(BaseModel):
    """What the Platform Admin chooses for one client (Base Standard §9.1, §9.3)."""

    model_config = ConfigDict(extra="forbid")

    services: list[Service] = Field(min_length=1, max_length=len(SERVICES))
    period_start: date
    period_end: date
    delivery_mode: DeliveryMode
    payment_model: PaymentModel
    funds_handling: FundsHandling = "ledger"
    fee_currency: str = Field(pattern=r"^[A-Z]{3}$")
    advance_percent: Decimal | None = Field(
        default=None, gt=0, le=100, max_digits=5, decimal_places=2
    )
    credit_limit: Money | None = None
    monthly_fee: Money | None = None
    included_documents: int | None = Field(default=None, ge=1, le=100_000)
    overage_rate: Money | None = None
    notice_days: int | None = Field(default=None, ge=0, le=180)
    invoice_due_days: int = Field(default=14, ge=1, le=90)
    turnaround_days: int = Field(default=10, ge=1, le=60)
    response_period_days: int = Field(default=7, ge=1, le=60)
    revision_rounds: int = Field(default=1, ge=0, le=10)

    @field_validator("services")
    @classmethod
    def _unique(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("each service once")
        return [s for s in SERVICES if s in value]  # canonical order

    @model_validator(mode="after")
    def _consistent(self) -> EngagementTerms:
        if self.period_end < self.period_start:
            raise ValueError("the period ends before it starts")
        if (self.period_end - self.period_start).days > MAX_PERIOD_DAYS:
            raise ValueError("one engagement covers at most three years")
        needed: dict[str, tuple[str, ...]] = {
            "advance_balance": ("advance_percent",),
            "pay_on_completion": ("advance_percent", "credit_limit"),
            "retainer": ("monthly_fee", "included_documents", "overage_rate", "notice_days"),
        }
        own = needed[self.payment_model]
        missing = [f for f in own if getattr(self, f) is None]
        if missing:
            raise ValueError(f"{self.payment_model} needs {', '.join(missing)}")
        others = {f for fields in needed.values() for f in fields} - set(own)
        extra = sorted(f for f in others if getattr(self, f) is not None)
        if extra:
            raise ValueError(f"{self.payment_model} does not use {', '.join(extra)}")
        return self

    def stored(self) -> dict[str, Any]:
        """The terms as stored (`terms` jsonb): decimals as strings, nothing else."""
        out: dict[str, Any] = {}
        for key, value in self.model_dump(
            exclude={"services", "period_start", "period_end", "delivery_mode", "payment_model"},
            exclude_none=True,
        ).items():
            out[key] = str(value) if isinstance(value, Decimal) else value
        return out


def money(amount: Decimal, currency: str) -> str:
    return f"{currency} {amount.quantize(Decimal('0.01')):,}"


def percent(value: Decimal) -> str:
    text = f"{value.quantize(Decimal('0.01')):f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _date(d: date) -> str:
    return f"{d.day} {d.strftime('%B %Y')}"


def _one_line(value: str) -> str:
    return " ".join(value.split())


# ----------------------------------------------------------------------------- render
def render_letter(
    template: LetterTemplate,
    *,
    client_name: str,
    jurisdiction: str,
    terms: EngagementTerms,
    letter_date: date,
    draft: bool,
) -> str:
    """The letter as plain text (Markdown-style headings and bullets)."""
    j = template.jurisdictions.get(jurisdiction)
    if j is None:
        raise LetterError(f"the letter template has no approved wording for {jurisdiction}")
    ror = template.reviewer_of_record
    cur = terms.fee_currency
    values: dict[str, str] = {
        "client_name": _one_line(client_name),
        "jurisdiction_name": j.name,
        "period_start": _date(terms.period_start),
        "period_end": _date(terms.period_end),
        "fee_currency": cur,
        "invoice_due_days": str(terms.invoice_due_days),
        "turnaround_days": str(terms.turnaround_days),
        "response_period_days": str(terms.response_period_days),
        "revision_rounds": str(terms.revision_rounds),
        "reviewer_name": ror.name,
        "reviewer_qualification": ror.qualification,
        "reviewer_body": ror.body,
        "governing_law": j.governing_law,
        "disputes": j.disputes,
    }
    if terms.advance_percent is not None:
        values["advance_percent"] = percent(terms.advance_percent)
    if terms.credit_limit is not None:
        values["credit_limit"] = money(terms.credit_limit, cur)
    if terms.monthly_fee is not None:
        values["monthly_fee"] = money(terms.monthly_fee, cur)
    if terms.overage_rate is not None:
        values["overage_rate"] = money(terms.overage_rate, cur)
    if terms.included_documents is not None:
        values["included_documents"] = f"{terms.included_documents:,}"
    if terms.notice_days is not None:
        values["notice_days"] = str(terms.notice_days)
    chosen = {
        "delivery_mode": terms.delivery_mode,
        "payment_model": terms.payment_model,
        "funds_handling": terms.funds_handling,
    }
    lists = {
        "services": [template.services[s].title for s in terms.services],
        "deliverables": [template.services[s].deliverable for s in terms.services],
    }

    def fill(text: str) -> str:
        missing = _fields(text) - set(values)
        if missing:
            raise LetterError(f"the terms lack {', '.join(sorted(missing))}")
        return text.format_map(values)

    lines = ["# AZINCO Engagement Letter", ""]
    if draft:
        lines += [
            "> DRAFT - this letter uses wording that counsel has not yet approved (ENG-01). "
            "It is for testing only and is not an offer to a real client.",
            "",
        ]
    lines += [
        f"Client: {values['client_name']}",
        f"Jurisdiction: {j.name} ({jurisdiction})",
        f"Date: {_date(letter_date)}",
        f"Delivery mode: {MODE_TITLES[terms.delivery_mode]}",
        f"Payment model: {PAYMENT_TITLES[terms.payment_model]}",
        f"Template: {template.template_id} {template.version} ({template.sha256[:12]})",
    ]
    for n, section in enumerate(template.sections, start=1):
        lines += ["", f"## {n}. {section.title}"]
        for para in section.body:
            if isinstance(para, str):
                lines += ["", fill(para)]
            elif "list" in para:
                lines += [""] + [f"- {item}" for item in lists[para["list"]]]
            else:
                for text in template.blocks[para["block"]][chosen[para["block"]]]:
                    lines += ["", fill(text)]
    lines += [
        "",
        "---",
        "",
        "By accepting this letter electronically, the authorised signatory confirms that they "
        "have read it, agree to its terms on behalf of the Client, and consent to the processing "
        "of the Client's documents by AI providers approved by AZINCO as described above.",
        "",
    ]
    return "\n".join(lines)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()

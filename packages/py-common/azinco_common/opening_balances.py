"""Opening trial balance -> opening journal plan (Phase 1 step 1.7; BS §6.2, §6.9; ADR-0017).

Pure and deterministic, shared by the API (client upload) and the Ledger Service, so both apply
exactly the same rules. The client's opening trial balance is read line by line, each client
account is mapped to a master chart-of-accounts code (the workbook's "Client Mapping" sheet), and a
plan of journal lines is built. Nothing is posted here: the lines become a **draft** journal
(`source="opening"`) for the Reviewer of Record, who approves it before the Ledger Service posts it
(BS §8.7).

Refused (`OpeningBalanceError`, every problem listed at once):
* an amount that is not a plain decimal (no floats, no negatives, at most 4 decimal places);
* a line with both a debit and a credit;
* a client account with no mapping, a mapping to an unknown or memorandum code, or to a master
  account the entity does not have;
* a trial balance whose debits and credits differ - the difference is never plugged to suspense
  (setup guide step 9: tie the mapped opening trial balance to the source);
* more lines than one journal may hold;
* a chart template that the Reviewer of Record has not approved (status `draft`).

Returned as reviewer warnings (the plan is still built):
* profit-or-loss accounts in an opening balance (correct only for a mid-year migration);
* balances on clearing or suspense accounts (to be cleared before reporting, setup guide step 7);
* a balance on the side opposite to the account's normal side (for example a credit bank balance
  - an overdraft - or a debit supplier balance).
"""

from __future__ import annotations

import csv
import io
import re
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from azinco_common.coa import CoaTemplate

MAX_AMOUNT = Decimal("9999999999999999.9999")  # NUMERIC(20,4), same as the ledger
MAX_LINES = 500  # one journal, same as the ledger

_AMOUNT = re.compile(r"^\d{1,16}(\.\d{1,4})?$")
_PROFIT_OR_LOSS = frozenset({"revenue", "cogs", "opex", "other", "tax"})

TB_COLUMNS = ("Client GL code", "Client account name", "Debit", "Credit")
MAPPING_COLUMNS = ("Client GL code", "Client account name", "Master GL code")


class OpeningBalanceError(ValueError):
    """The trial balance cannot become an opening journal; `problems` lists every reason."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True, slots=True)
class TrialBalanceLine:
    client_code: str
    client_name: str
    debit: Decimal
    credit: Decimal


@dataclass(frozen=True, slots=True)
class OpeningLine:
    """One journal line of the plan; amounts in the entity's functional currency."""

    master_code: str
    account_id: uuid.UUID
    debit: Decimal
    credit: Decimal
    memo: str


@dataclass(frozen=True, slots=True)
class OpeningPlan:
    lines: tuple[OpeningLine, ...]
    total_debit: Decimal
    total_credit: Decimal
    warnings: tuple[str, ...]
    skipped_zero_lines: tuple[str, ...]


def parse_amount(raw: str, where: str, problems: list[str]) -> Decimal:
    """Exact decimal from text. Thousands separators are allowed; signs and floats are not."""
    text = raw.strip().replace(",", "")
    if text == "":
        return Decimal(0)
    if not _AMOUNT.match(text):
        problems.append(f"{where}: amount {raw!r} is not a plain positive number (max 4 decimals)")
        return Decimal(0)
    try:
        value = Decimal(text)
    except InvalidOperation:  # pragma: no cover - the pattern already rejects these
        problems.append(f"{where}: amount {raw!r} is not a number")
        return Decimal(0)
    if value > MAX_AMOUNT:
        problems.append(f"{where}: amount {raw!r} is too large")
        return Decimal(0)
    return value


def parse_trial_balance_csv(content: str) -> list[TrialBalanceLine]:
    """Read trial-balance CSV text with the columns in `TB_COLUMNS` (extra columns are ignored)."""
    problems: list[str] = []
    lines: list[TrialBalanceLine] = []
    reader = csv.DictReader(io.StringIO(content.removeprefix("\ufeff"), newline=""))
    missing = [c for c in TB_COLUMNS if c not in (reader.fieldnames or ())]
    if missing:
        raise OpeningBalanceError([f"trial balance is missing columns: {', '.join(missing)}"])
    for n, row in enumerate(reader, start=2):
        code = (row["Client GL code"] or "").strip()
        if not code and not any((row[c] or "").strip() for c in TB_COLUMNS):
            continue  # blank row
        where = f"trial balance line {n} ({code or 'no code'})"
        if not code:
            problems.append(f"{where}: client GL code is empty")
            continue
        lines.append(
            TrialBalanceLine(
                client_code=code,
                client_name=(row["Client account name"] or "").strip(),
                debit=parse_amount(row["Debit"] or "", where, problems),
                credit=parse_amount(row["Credit"] or "", where, problems),
            )
        )
    if problems:
        raise OpeningBalanceError(problems)
    return lines


def parse_client_mapping_rows(content: str) -> dict[str, str]:
    """Read the client-to-master mapping CSV (export of the workbook's "Client Mapping" sheet)."""
    mapping: dict[str, str] = {}
    problems: list[str] = []
    reader = csv.DictReader(io.StringIO(content.removeprefix("\ufeff"), newline=""))
    missing = [c for c in MAPPING_COLUMNS if c not in (reader.fieldnames or ())]
    if missing:
        raise OpeningBalanceError([f"client mapping is missing columns: {', '.join(missing)}"])
    for n, row in enumerate(reader, start=2):
        client = (row["Client GL code"] or "").strip()
        master = (row["Master GL code"] or "").strip()
        if not client and not master:
            continue
        if not client or not master:
            problems.append(f"client mapping line {n}: both codes are required")
        elif client in mapping and mapping[client] != master:
            problems.append(f"client mapping line {n}: {client} is mapped twice")
        else:
            mapping[client] = master
    if problems:
        raise OpeningBalanceError(problems)
    return mapping


def build_opening_plan(
    *,
    lines: Iterable[TrialBalanceLine],
    mapping: Mapping[str, str],
    template: CoaTemplate,
    account_ids: Mapping[str, uuid.UUID],
) -> OpeningPlan:
    """Map, check and total the trial balance; raise `OpeningBalanceError` listing every problem.

    `account_ids` maps master codes to the entity's ledger account ids (the accounts created from
    the template at entity set-up).
    """
    if not template.usable_for_clients:
        raise OpeningBalanceError(
            [f"chart template {template.version} is {template.status!r}; it needs approval first"]
        )
    index = template.by_code()
    problems: list[str] = []
    warnings: list[str] = []
    skipped: list[str] = []
    planned: list[OpeningLine] = []
    total_dr = total_cr = Decimal(0)
    seen: set[str] = set()

    for tb in lines:
        label = f"{tb.client_code} {tb.client_name}".strip()
        if tb.client_code in seen:
            problems.append(f"{label}: client account appears twice in the trial balance")
            continue
        seen.add(tb.client_code)
        if tb.debit > 0 and tb.credit > 0:
            problems.append(f"{label}: has both a debit and a credit; give the net balance")
            continue
        if tb.debit == 0 and tb.credit == 0:
            skipped.append(tb.client_code)
            continue
        master = mapping.get(tb.client_code)
        if master is None:
            problems.append(f"{label}: no master GL code in the client mapping")
            continue
        account = index.get(master)
        if account is None:
            problems.append(
                f"{label}: mapped to {master}, which is not in template {template.version}"
            )
            continue
        if account.ledger_class is None:
            problems.append(f"{label}: mapped to memorandum code {master}, which never posts")
            continue
        account_id = account_ids.get(master)
        if account_id is None:
            problems.append(f"{label}: the entity has no ledger account {master} {account.name}")
            continue

        side = "Dr" if tb.debit > 0 else "Cr"
        if account.ledger_class in _PROFIT_OR_LOSS:
            warnings.append(
                f"{label} -> {master} {account.name}: profit-or-loss balance in an opening "
                "journal (expected only for a mid-year migration)"
            )
        elif account.ledger_class == "clearing":
            warnings.append(
                f"{label} -> {master} {account.name}: clearing or suspense balance to be "
                "cleared before reporting"
            )
        elif account.normal_side in {"Dr", "Cr"} and side != account.normal_side:
            warnings.append(
                f"{label} -> {master} {account.name}: {side} balance on a "
                f"{account.normal_side} account; confirm with the supporting register"
            )

        total_dr += tb.debit
        total_cr += tb.credit
        planned.append(
            OpeningLine(
                master_code=master,
                account_id=account_id,
                debit=tb.debit,
                credit=tb.credit,
                memo=f"Opening balance: {label}"[:500],
            )
        )

    if not problems and total_dr != total_cr:
        problems.append(
            f"trial balance does not balance: debit {total_dr} <> credit {total_cr} "
            f"(difference {abs(total_dr - total_cr)}); correct the source, it is not posted "
            "to suspense"
        )
    if not problems and len(planned) < 2:
        problems.append("an opening journal needs at least two non-zero lines")
    if len(planned) > MAX_LINES:
        problems.append(f"{len(planned)} lines exceed the {MAX_LINES}-line journal limit")
    if problems:
        raise OpeningBalanceError(problems)
    return OpeningPlan(
        lines=tuple(planned),
        total_debit=total_dr,
        total_credit=total_cr,
        warnings=tuple(warnings),
        skipped_zero_lines=tuple(skipped),
    )


def opening_description(opening_date_iso: str, template_version: str) -> str:
    return f"Opening balances at {opening_date_iso} (chart {template_version})"

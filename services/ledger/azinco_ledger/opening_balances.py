"""Opening trial balance -> draft opening journal (Phase 1 step 1.7; BS §6.2, §6.9; ADR-0017).

Pure and deterministic (no I/O apart from the CSV readers). The client's opening trial balance is
read line by line, each client account is mapped to a master chart-of-accounts code (the workbook's
"Client Mapping" sheet), and a **draft** journal is built for the Ledger Service
(`POST /internal/ledger/drafts`, `source="opening"`). Nothing is posted here: the draft goes to the
Reviewer of Record, who approves it before the Ledger Service posts it (BS §8.7).

Refused (`OpeningBalanceError`, every problem listed at once):
* an amount that is not a plain decimal (no floats, no negatives, at most 4 decimal places);
* a line with both a debit and a credit;
* a client account with no mapping, a mapping to an unknown or memorandum code, or to a master
  account the entity does not have;
* a trial balance whose debits and credits differ - the difference is never plugged to suspense
  (setup guide step 9: tie the mapped opening trial balance to the source);
* more lines than one journal may hold;
* a chart template that the Reviewer of Record has not approved (status `draft`).

Returned as reviewer warnings (the draft is still built):
* profit-or-loss accounts in an opening balance (correct only for a mid-year migration);
* balances on clearing or suspense accounts (to be cleared before reporting, setup guide step 7);
* a balance on the side opposite to the account's normal side (for example a credit bank balance
  - an overdraft - or a debit supplier balance).

Every journal line carries opening evidence: the uploaded trial-balance document and the client
account it came from (BS §6.4: every entry links to its source evidence).
"""

from __future__ import annotations

import csv
import re
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from azinco_ledger.coa import CoaTemplate
from azinco_ledger.domain import MAX_AMOUNT, MAX_LINES, DraftIn, EvidenceType, LineIn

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
class OpeningJournal:
    draft: DraftIn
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


def read_trial_balance(path: Path) -> list[TrialBalanceLine]:
    """Read a trial-balance CSV with the columns in `TB_COLUMNS` (extra columns are ignored)."""
    problems: list[str] = []
    lines: list[TrialBalanceLine] = []
    with path.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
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


def read_client_mapping(path: Path) -> dict[str, str]:
    """Read the client-to-master mapping (export of the workbook's "Client Mapping" sheet)."""
    mapping: dict[str, str] = {}
    problems: list[str] = []
    with path.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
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


def build_opening_journal(
    *,
    lines: Iterable[TrialBalanceLine],
    mapping: Mapping[str, str],
    template: CoaTemplate,
    account_ids: Mapping[str, uuid.UUID],
    entity_id: uuid.UUID,
    functional_currency: str,
    opening_date: date,
    document_id: uuid.UUID,
) -> OpeningJournal:
    """Build the draft opening journal; raise `OpeningBalanceError` listing every problem.

    `account_ids` maps master codes to the entity's ledger account ids (the accounts created from
    the template at onboarding). Amounts stay in the functional currency (fx_rate 1).
    """
    if not template.usable_for_clients:
        raise OpeningBalanceError(
            [f"chart template {template.version} is {template.status!r}; it needs approval first"]
        )
    index = template.by_code()
    problems: list[str] = []
    warnings: list[str] = []
    skipped: list[str] = []
    draft_lines: list[LineIn] = []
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
        draft_lines.append(
            LineIn(
                account_id=account_id,
                debit=tb.debit,
                credit=tb.credit,
                currency=functional_currency,
                evidence_type=EvidenceType.OPENING,
                document_id=document_id,
                memo=f"Opening balance: {label}"[:500],
            )
        )

    if not problems and total_dr != total_cr:
        problems.append(
            f"trial balance does not balance: debit {total_dr} <> credit {total_cr} "
            f"(difference {abs(total_dr - total_cr)}); correct the source, it is not posted "
            "to suspense"
        )
    if not problems and len(draft_lines) < 2:
        problems.append("an opening journal needs at least two non-zero lines")
    if len(draft_lines) > MAX_LINES:
        problems.append(f"{len(draft_lines)} lines exceed the {MAX_LINES}-line journal limit")
    if problems:
        raise OpeningBalanceError(problems)

    draft = DraftIn(
        entity_id=entity_id,
        journal_date=opening_date,
        description=f"Opening balances at {opening_date.isoformat()} (chart {template.version})",
        source="opening",
        lines=draft_lines,
    )
    return OpeningJournal(
        draft=draft,
        total_debit=total_dr,
        total_credit=total_cr,
        warnings=tuple(warnings),
        skipped_zero_lines=tuple(skipped),
    )

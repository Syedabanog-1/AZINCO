"""Opening trial balance -> draft opening journal (Phase 1 step 1.7; BS §6.2, §6.9; ADR-0017).

The rules live in `azinco_common.opening_balances`, shared with the API, so a trial balance the
client uploads is checked by exactly the same code that the Ledger Service would use. This module
turns the shared plan into a ledger `DraftIn` (`source="opening"`). Nothing is posted here: the
draft goes to the Reviewer of Record, who approves it before the Ledger Service posts it (BS §8.7).

Every journal line carries opening evidence: the uploaded trial-balance document and the client
account it came from (BS §6.4: every entry links to its source evidence).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from azinco_common.opening_balances import (
    MAPPING_COLUMNS,
    TB_COLUMNS,
    OpeningBalanceError,
    TrialBalanceLine,
    build_opening_plan,
    opening_description,
    parse_amount,
    parse_client_mapping_rows,
    parse_trial_balance_csv,
)
from azinco_ledger.coa import CoaTemplate
from azinco_ledger.domain import DraftIn, EvidenceType, LineIn


@dataclass(frozen=True, slots=True)
class OpeningJournal:
    draft: DraftIn
    total_debit: Decimal
    total_credit: Decimal
    warnings: tuple[str, ...]
    skipped_zero_lines: tuple[str, ...]


def read_trial_balance(path: Path) -> list[TrialBalanceLine]:
    """Read a trial-balance CSV with the columns in `TB_COLUMNS` (extra columns are ignored)."""
    return parse_trial_balance_csv(path.read_text(encoding="utf-8-sig"))


def read_client_mapping(path: Path) -> dict[str, str]:
    """Read the client-to-master mapping (export of the workbook's "Client Mapping" sheet)."""
    return parse_client_mapping_rows(path.read_text(encoding="utf-8-sig"))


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

    Amounts stay in the functional currency (fx_rate 1).
    """
    plan = build_opening_plan(
        lines=lines, mapping=mapping, template=template, account_ids=account_ids
    )
    draft = DraftIn(
        entity_id=entity_id,
        journal_date=opening_date,
        description=opening_description(opening_date.isoformat(), template.version),
        source="opening",
        lines=[
            LineIn(
                account_id=line.account_id,
                debit=line.debit,
                credit=line.credit,
                currency=functional_currency,
                evidence_type=EvidenceType.OPENING,
                document_id=document_id,
                memo=line.memo,
            )
            for line in plan.lines
        ],
    )
    return OpeningJournal(
        draft=draft,
        total_debit=plan.total_debit,
        total_credit=plan.total_credit,
        warnings=plan.warnings,
        skipped_zero_lines=plan.skipped_zero_lines,
    )


__all__ = [
    "MAPPING_COLUMNS",
    "TB_COLUMNS",
    "OpeningBalanceError",
    "OpeningJournal",
    "TrialBalanceLine",
    "build_opening_journal",
    "parse_amount",
    "read_client_mapping",
    "read_trial_balance",
]

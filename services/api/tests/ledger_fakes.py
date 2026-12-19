"""[MOCK] Ledger Service for API tests that run without the `azinco_ledger` package."""

from __future__ import annotations

import os
import uuid
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from azinco_api.ledger.client import AccountSyncResult, LedgerRejectedError
from tests.db_helpers import connect, set_context


class FakeLedger:
    """Remembers accounts per entity and draft journals, like the real Ledger Service."""

    def __init__(self, *, persist_accounts: bool = False) -> None:
        # persist_accounts: also write the accounts to `ledger.accounts` as the ledger role, so
        # API code that reads them (opening balances) sees a real chart.
        self.persist_accounts = persist_accounts
        self.books: dict[uuid.UUID, dict[str, str]] = {}
        self.calls: list[tuple[uuid.UUID, uuid.UUID, uuid.UUID, int]] = []
        self.journals: dict[uuid.UUID, dict[str, Any]] = {}
        self.fail_next: Exception | None = None

    def _maybe_fail(self) -> None:
        if self.fail_next is not None:
            exc, self.fail_next = self.fail_next, None
            raise exc

    async def sync_accounts(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_id: uuid.UUID,
        entity_id: uuid.UUID,
        accounts: Sequence[dict[str, object]],
    ) -> AccountSyncResult:
        self.calls.append((tenant_id, actor_id, entity_id, len(accounts)))
        self._maybe_fail()
        book = self.books.setdefault(entity_id, {})
        existing = sorted(str(a["code"]) for a in accounts if a["code"] in book)
        created = [str(a["code"]) for a in accounts if a["code"] not in book]
        for a in accounts:
            book.setdefault(str(a["code"]), str(a["account_class"]))
        if self.persist_accounts and created:
            await _write_accounts(tenant_id, actor_id, entity_id, accounts, set(created))
        return AccountSyncResult(created=tuple(created), existing=tuple(existing))

    async def create_draft(
        self, *, tenant_id: uuid.UUID, actor_id: uuid.UUID, draft: dict[str, object]
    ) -> dict[str, Any]:
        self._maybe_fail()
        lines = draft["lines"]
        assert isinstance(lines, list)
        debit = sum((Decimal(str(line["debit"])) for line in lines), Decimal(0))
        credit = sum((Decimal(str(line["credit"])) for line in lines), Decimal(0))
        if debit != credit:  # the real service refuses this too (L1)
            raise LedgerRejectedError(422, "unbalanced", "journal does not balance")
        journal_id = uuid.uuid4()
        self.journals[journal_id] = {"status": "draft", "draft": draft, "tenant_id": tenant_id}
        return {"id": str(journal_id), "status": "draft"}

    async def discard_journal(
        self, *, tenant_id: uuid.UUID, actor_id: uuid.UUID, journal_id: uuid.UUID, reason: str
    ) -> dict[str, Any]:
        self._maybe_fail()
        journal = self.journals[journal_id]
        journal["status"] = "discarded"
        journal["reason"] = reason
        return {"id": str(journal_id), "status": "discarded"}

    async def post_journal(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_id: uuid.UUID,
        journal_id: uuid.UUID,
        approval_id: uuid.UUID,
    ) -> dict[str, Any]:
        self._maybe_fail()
        journal = self.journals[journal_id]
        journal["status"] = "posted"
        journal["approval_id"] = approval_id
        return {"id": str(journal_id), "status": "posted", "journal_no": 1}

    async def create_period(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_id: uuid.UUID,
        entity_id: uuid.UUID,
        start_date: str,
        end_date: str,
    ) -> dict[str, Any]:
        self._maybe_fail()
        return {"id": str(uuid.uuid4())}


async def _write_accounts(
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    entity_id: uuid.UUID,
    accounts: Sequence[dict[str, object]],
    codes: set[str],
) -> None:
    password = os.environ.get("AZINCO_DB_LEDGER_PASSWORD")
    if not password:
        raise RuntimeError("persist_accounts needs AZINCO_DB_LEDGER_PASSWORD")
    conn = await connect("azinco_ledger", password)
    try:
        async with conn.transaction():
            await set_context(conn, tenant_id, actor_id)
            await conn.executemany(
                "INSERT INTO ledger.accounts (tenant_id, entity_id, code, name, class, "
                "is_suspense) VALUES ($1, $2, $3, $4, $5::ledger.account_class, $6)",
                [
                    (
                        tenant_id,
                        entity_id,
                        str(a["code"]),
                        str(a["name"]),
                        str(a["account_class"]),
                        bool(a["is_suspense"]),
                    )
                    for a in accounts
                    if a["code"] in codes
                ],
            )
    finally:
        await conn.close()

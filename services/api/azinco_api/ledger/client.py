"""Typed client for the internal Ledger Service (ADR-0016).

The API never writes ledger tables itself: every write goes through the Ledger Service, which
connects as `azinco_ledger` and applies the database invariants (ADR-0015). Each call carries the
tenant and the signed-in user, so the service's RLS and audit trail see the real actor.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from azinco_api.core.config import Settings


class LedgerUnavailableError(RuntimeError):
    """The Ledger Service is not configured, unreachable, or answered with a server error."""


class LedgerRejectedError(ValueError):
    """The Ledger Service refused the request (4xx); `code` is its stable problem code."""

    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.code = code


@dataclass(frozen=True, slots=True)
class AccountSyncResult:
    created: tuple[str, ...]
    existing: tuple[str, ...]


class LedgerClient(Protocol):
    async def sync_accounts(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_id: uuid.UUID,
        entity_id: uuid.UUID,
        accounts: Sequence[dict[str, object]],
    ) -> AccountSyncResult: ...

    async def create_draft(
        self, *, tenant_id: uuid.UUID, actor_id: uuid.UUID, draft: dict[str, object]
    ) -> dict[str, Any]: ...

    async def discard_journal(
        self, *, tenant_id: uuid.UUID, actor_id: uuid.UUID, journal_id: uuid.UUID, reason: str
    ) -> dict[str, Any]: ...

    async def post_journal(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_id: uuid.UUID,
        journal_id: uuid.UUID,
        approval_id: uuid.UUID,
    ) -> dict[str, Any]: ...

    async def create_period(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_id: uuid.UUID,
        entity_id: uuid.UUID,
        start_date: str,
        end_date: str,
    ) -> dict[str, Any]: ...


class HttpLedgerClient:
    """Calls `POST /internal/ledger/accounts/sync` with the API service token."""

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self._settings = settings
        self._transport = transport

    async def sync_accounts(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_id: uuid.UUID,
        entity_id: uuid.UUID,
        accounts: Sequence[dict[str, object]],
    ) -> AccountSyncResult:
        body = {"entity_id": str(entity_id), "accounts": list(accounts)}
        data = await self._post("/internal/ledger/accounts/sync", tenant_id, actor_id, body)
        return AccountSyncResult(
            created=tuple(str(c) for c in data["created"]),
            existing=tuple(str(c) for c in data["existing"]),
        )

    async def create_draft(
        self, *, tenant_id: uuid.UUID, actor_id: uuid.UUID, draft: dict[str, object]
    ) -> dict[str, Any]:
        """`POST /internal/ledger/drafts`: a draft journal; it is never posted by this call."""
        return await self._post("/internal/ledger/drafts", tenant_id, actor_id, dict(draft))

    async def discard_journal(
        self, *, tenant_id: uuid.UUID, actor_id: uuid.UUID, journal_id: uuid.UUID, reason: str
    ) -> dict[str, Any]:
        """`POST /internal/ledger/discard`: the draft becomes `discarded` (kept for audit)."""
        body = {"journal_id": str(journal_id), "reason": reason}
        return await self._post("/internal/ledger/discard", tenant_id, actor_id, body)

    async def post_journal(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_id: uuid.UUID,
        journal_id: uuid.UUID,
        approval_id: uuid.UUID,
    ) -> dict[str, Any]:
        """`POST /internal/ledger/post`: posts a draft with a reviewer's unused approval."""
        body = {"journal_id": str(journal_id), "approval_id": str(approval_id)}
        return await self._post("/internal/ledger/post", tenant_id, actor_id, body)

    async def create_period(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_id: uuid.UUID,
        entity_id: uuid.UUID,
        start_date: str,
        end_date: str,
    ) -> dict[str, Any]:
        """`POST /internal/ledger/periods`: an open accounting period (no overlaps)."""
        body = {"entity_id": str(entity_id), "start_date": start_date, "end_date": end_date}
        return await self._post("/internal/ledger/periods", tenant_id, actor_id, body)

    async def _post(
        self, path: str, tenant_id: uuid.UUID, actor_id: uuid.UUID, body: dict[str, Any]
    ) -> dict[str, Any]:
        token = self._settings.ledger_api_token
        if token is None:
            raise LedgerUnavailableError("AZINCO_LEDGER_API_TOKEN is not configured")
        headers = {
            "Authorization": f"Bearer {token.get_secret_value()}",
            "X-Tenant-Id": str(tenant_id),
            "X-Actor-Id": str(actor_id),
        }
        try:
            async with httpx.AsyncClient(
                base_url=self._settings.ledger_url,
                timeout=self._settings.ledger_timeout_seconds,
                transport=self._transport,
            ) as http:
                resp = await http.post(path, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise LedgerUnavailableError(
                f"ledger service unreachable ({type(exc).__name__})"
            ) from exc
        if resp.status_code >= 500:
            raise LedgerUnavailableError(f"ledger service error ({resp.status_code})")
        if resp.status_code in (401, 403):  # our token or its scope: a deployment problem
            raise LedgerUnavailableError(
                f"ledger service refused the API token ({resp.status_code})"
            )
        try:
            payload: dict[str, Any] = resp.json()
        except ValueError as exc:
            raise LedgerUnavailableError("ledger service sent a non-JSON answer") from exc
        if resp.status_code >= 400:
            raise LedgerRejectedError(
                resp.status_code,
                str(payload.get("code", "ledger_rejected")),
                str(payload.get("detail", "the ledger service refused the request")),
            )
        return payload

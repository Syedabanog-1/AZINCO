"""Reviewer of Record: review queue, approve-and-post, reject, accounting periods.

BS §7 (Reviewer dashboard), §8.7 (no agent approves; a qualified human signs off), §8.8 (in the
first release every item goes to the Reviewer), §6.4 (every entry links to its evidence).

* Reads (`journal:read`) show each draft with its lines, its evidence and any reviewer warnings.
* Approve-and-post (`review:decide`, MFA-verified session) writes an approval row - the database
  trigger accepts it only from the signed-in, active, MFA-enabled human who holds the reviewer role
  in this tenant, and snapshots their name and role - then the Ledger Service posts the draft with
  that approval, which is consumed once (ADR-0015, ADR-0016).
* Reject (`review:decide`) discards the draft in the ledger with the reviewer's reason; nothing is
  deleted.
* Periods (`period:lock`, step-up MFA) are created through the Ledger Service; a draft is posted
  only into an open period.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from azinco_api.audit.writer import record
from azinco_api.auth.deps import (
    ProblemHTTPException,
    csrf_protect,
    get_session_factory,
    require_tenant_permission,
)
from azinco_api.auth.rbac import Permission
from azinco_api.auth.service import Principal
from azinco_api.db.tenancy import tenant_session
from azinco_api.ledger.client import (
    LedgerClient,
    LedgerRejectedError,
    LedgerUnavailableError,
)
from azinco_api.onboarding.router import get_ledger_client

router = APIRouter(
    prefix="/api/v1/tenants/{tenant_id}/review",
    tags=["review"],
    dependencies=[Depends(csrf_protect)],
)

JournalReader = Annotated[Principal, Depends(require_tenant_permission(Permission.JOURNAL_READ))]
Decider = Annotated[Principal, Depends(require_tenant_permission(Permission.REVIEW_ITEM_DECIDE))]
PeriodManager = Annotated[Principal, Depends(require_tenant_permission(Permission.PERIOD_LOCK))]
Factory = Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)]
Ledger = Annotated[LedgerClient, Depends(get_ledger_client)]

_QUANTUM = Decimal("0.0001")
_INSUFFICIENT_PRIVILEGE = "42501"


class ApproveRequest(BaseModel):
    comment: str | None = Field(default=None, max_length=1000)


class RejectRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class PeriodRequest(BaseModel):
    start_date: date
    end_date: date
    entity_id: uuid.UUID | None = None


def _money(value: Any) -> str:
    return format(Decimal(value).quantize(_QUANTUM), "f")


def _ledger_problem(exc: LedgerRejectedError | LedgerUnavailableError) -> ProblemHTTPException:
    if isinstance(exc, LedgerRejectedError):
        status = 404 if exc.status == 404 else 409 if exc.status == 409 else 422
        return ProblemHTTPException(status, str(exc), exc.code)
    return ProblemHTTPException(
        503, "The ledger service is not available; nothing was changed.", "ledger_unavailable"
    )


async def _head(s: AsyncSession, journal_id: uuid.UUID) -> dict[str, Any]:
    row = (
        (
            await s.execute(
                text(
                    "SELECT id, entity_id, journal_date, description, status::text AS status, "
                    "source::text AS source, created_by, created_at, journal_no, posted_at, "
                    "approval_id FROM ledger.journals WHERE id = :jid"
                ),
                {"jid": journal_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:  # RLS hides other tenants' journals: same answer as "does not exist"
        raise ProblemHTTPException(404, "Not found.", "not_found")
    return dict(row)


def _head_out(h: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(h["id"]),
        "entity_id": str(h["entity_id"]),
        "journal_date": h["journal_date"].isoformat(),
        "description": h["description"],
        "status": h["status"],
        "source": h["source"],
        "created_at": h["created_at"].isoformat(),
        "journal_no": h["journal_no"],
        "posted_at": h["posted_at"].isoformat() if h["posted_at"] else None,
    }


@router.get("/journals")
async def list_journals(
    tenant_id: uuid.UUID,
    principal: JournalReader,
    factory: Factory,
    status: Literal["draft", "posted", "reversed", "discarded"] = "draft",
) -> dict[str, Any]:
    """The review queue: journals in one status (drafts by default), oldest first."""
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        rows = (
            (
                await s.execute(
                    text(
                        """
                        SELECT j.id, j.entity_id, j.journal_date, j.description,
                               j.status::text AS status, j.source::text AS source, j.created_by,
                               j.created_at, j.journal_no, j.posted_at, j.approval_id,
                               count(l.id) AS line_count, coalesce(sum(l.base_debit), 0) AS total
                          FROM ledger.journals j
                          JOIN ledger.journal_lines l ON l.journal_id = j.id
                         WHERE j.status = CAST(:st AS ledger.journal_status)
                         GROUP BY j.id ORDER BY j.created_at
                        """
                    ),
                    {"st": status},
                )
            )
            .mappings()
            .all()
        )
    return {
        "status": status,
        "count": len(rows),
        "journals": [
            {**_head_out(dict(r)), "line_count": r["line_count"], "total": _money(r["total"])}
            for r in rows
        ],
    }


@router.get("/journals/{journal_id}")
async def get_journal(
    tenant_id: uuid.UUID,
    journal_id: uuid.UUID,
    principal: JournalReader,
    factory: Factory,
) -> dict[str, Any]:
    """One journal with its lines, the evidence behind them and the approvals recorded for it."""
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        head = await _head(s, journal_id)
        lines = (
            (
                await s.execute(
                    text(
                        "SELECT l.line_no, a.code, a.name, a.class::text AS account_class, "
                        "l.debit, l.credit, l.currency, l.evidence_type::text AS evidence_type, "
                        "l.document_id, l.memo FROM ledger.journal_lines l "
                        "JOIN ledger.accounts a ON a.id = l.account_id "
                        "WHERE l.journal_id = :jid ORDER BY l.line_no"
                    ),
                    {"jid": journal_id},
                )
            )
            .mappings()
            .all()
        )
        doc_ids = sorted({r["document_id"] for r in lines if r["document_id"] is not None}, key=str)
        uploads = (
            (
                await s.execute(
                    text(
                        "SELECT id, file_name, content_sha256, content, opening_date, "
                        "total_debit, total_credit, currency, template_version, warnings, "
                        "created_at FROM app.opening_balance_uploads WHERE id = ANY(:ids)"
                    ),
                    {"ids": doc_ids},
                )
            )
            .mappings()
            .all()
            if doc_ids
            else []
        )
        approvals = (
            (
                await s.execute(
                    text(
                        "SELECT id, approver_name, approver_role::text AS approver_role, "
                        "licence_status, licence_id, jurisdiction, subject_hash, comment, "
                        "decided_at FROM app.approvals "
                        "WHERE subject_type = 'journal_post' AND subject_id = :jid "
                        "ORDER BY decided_at"
                    ),
                    {"jid": journal_id},
                )
            )
            .mappings()
            .all()
        )
    debit = sum((Decimal(r["debit"]) for r in lines), Decimal(0))
    credit = sum((Decimal(r["credit"]) for r in lines), Decimal(0))
    return {
        "journal": _head_out(head),
        "totals": {"debit": _money(debit), "credit": _money(credit), "balanced": debit == credit},
        "lines": [
            {
                "line_no": r["line_no"],
                "account_code": r["code"],
                "account_name": r["name"],
                "account_class": r["account_class"],
                "debit": _money(r["debit"]),
                "credit": _money(r["credit"]),
                "currency": str(r["currency"]),
                "evidence_type": r["evidence_type"],
                "document_id": str(r["document_id"]) if r["document_id"] else None,
                "memo": r["memo"],
            }
            for r in lines
        ],
        "evidence": [
            {
                "type": "opening_trial_balance",
                "document_id": str(u["id"]),
                "file_name": u["file_name"],
                "content_sha256": u["content_sha256"],
                "content": u["content"],  # the source as received, for side-by-side review
                "opening_date": u["opening_date"].isoformat(),
                "total_debit": _money(u["total_debit"]),
                "total_credit": _money(u["total_credit"]),
                "currency": str(u["currency"]),
                "template_version": u["template_version"],
                "warnings": list(u["warnings"]),
                "uploaded_at": u["created_at"].isoformat(),
            }
            for u in uploads
        ],
        "approvals": [
            {
                "id": str(a["id"]),
                "approver_name": a["approver_name"],
                "approver_role": a["approver_role"],
                "licence_status": a["licence_status"],
                "licence_id": str(a["licence_id"]) if a["licence_id"] else None,
                "jurisdiction": str(a["jurisdiction"]) if a["jurisdiction"] else None,
                "subject_hash": a["subject_hash"],
                "comment": a["comment"],
                "decided_at": a["decided_at"].isoformat(),
            }
            for a in approvals
        ],
    }


@router.post("/journals/{journal_id}/approve")
async def approve_and_post(
    tenant_id: uuid.UUID,
    journal_id: uuid.UUID,
    payload: ApproveRequest,
    principal: Decider,
    factory: Factory,
    ledger: Ledger,
) -> dict[str, Any]:
    """Record the reviewer's approval, then have the Ledger Service post the draft with it."""
    if not principal.mfa_verified:
        raise ProblemHTTPException(
            403, "Posting needs a verified MFA session.", "mfa_step_up_required"
        )
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            head = await _head(s, journal_id)
            if head["status"] != "draft":
                raise ProblemHTTPException(
                    409, f"Only drafts can be approved (status {head['status']}).", "not_a_draft"
                )
            period = (
                await s.execute(
                    text(
                        "SELECT 1 FROM ledger.periods WHERE entity_id = :eid "
                        "AND status IN ('open', 'reopened') "
                        "AND :d BETWEEN start_date AND end_date"
                    ),
                    {"eid": head["entity_id"], "d": head["journal_date"]},
                )
            ).first()
            if period is None:
                raise ProblemHTTPException(
                    409,
                    f"No open accounting period covers {head['journal_date'].isoformat()}. "
                    "Create the period first.",
                    "period_required",
                )
            # Role, name, licence, jurisdiction and item hash are filled in by the database
            # trigger from the signed-in user and the journal itself, never from this request.
            approval = (
                (
                    await s.execute(
                        text(
                            "INSERT INTO app.approvals (tenant_id, subject_type, subject_id, "
                            "approver_id, approver_role, approver_name, comment) VALUES "
                            "(:tid, 'journal_post', :jid, :uid, 'reviewer', '-', :comment) "
                            "RETURNING id, licence_status, licence_id, jurisdiction, subject_hash"
                        ),
                        {
                            "tid": tenant_id,
                            "jid": journal_id,
                            "uid": principal.user_id,
                            "comment": payload.comment,
                        },
                    )
                )
                .mappings()
                .one()
            )
            if approval["licence_status"] != "verified":
                # Raising here rolls the approval back: nothing is recorded or posted.
                raise ProblemHTTPException(
                    403,
                    "Approving needs your verified, unexpired professional licence for "
                    f"{approval['jurisdiction']} (yours is {approval['licence_status']}).",
                    "licence_not_verified",
                )
            approval_id: uuid.UUID = approval["id"]
            await record(
                s,
                "review.journal_approved",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="journal",
                resource_id=journal_id,
                details={
                    "approval_id": str(approval_id),
                    "source": head["source"],
                    "licence_id": str(approval["licence_id"]),
                    "jurisdiction": approval["jurisdiction"],
                    "subject_hash": approval["subject_hash"],
                },
            )
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) == _INSUFFICIENT_PRIVILEGE:
            raise ProblemHTTPException(
                403,
                "Only an active reviewer of this organisation with MFA enabled can approve.",
                "approver_not_eligible",
            ) from exc
        raise
    try:
        posted = await ledger.post_journal(
            tenant_id=tenant_id,
            actor_id=principal.user_id,
            journal_id=journal_id,
            approval_id=approval_id,
        )
    except (LedgerRejectedError, LedgerUnavailableError) as exc:
        raise _ledger_problem(exc) from exc
    return {
        "journal_id": str(journal_id),
        "status": str(posted.get("status", "posted")),
        "journal_no": posted.get("journal_no"),
        "approval_id": str(approval_id),
        "approved_by": principal.display_name,
        "licence_status": "verified",
        "jurisdiction": approval["jurisdiction"],
        "subject_hash": approval["subject_hash"],
    }


@router.post("/journals/{journal_id}/reject")
async def reject(
    tenant_id: uuid.UUID,
    journal_id: uuid.UUID,
    payload: RejectRequest,
    principal: Decider,
    factory: Factory,
    ledger: Ledger,
) -> dict[str, Any]:
    """Send a draft back: it is discarded in the ledger with the reviewer's reason (kept)."""
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        head = await _head(s, journal_id)
    if head["status"] != "draft":
        raise ProblemHTTPException(
            409, f"Only drafts can be rejected (status {head['status']}).", "not_a_draft"
        )
    reason = f"Rejected by reviewer: {payload.reason.strip()}"
    try:
        result = await ledger.discard_journal(
            tenant_id=tenant_id, actor_id=principal.user_id, journal_id=journal_id, reason=reason
        )
    except (LedgerRejectedError, LedgerUnavailableError) as exc:
        raise _ledger_problem(exc) from exc
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        await record(
            s,
            "review.journal_rejected",
            actor_id=principal.user_id,
            tenant_id=tenant_id,
            resource_type="journal",
            resource_id=journal_id,
            details={"reason": payload.reason.strip()},
        )
    return {"journal_id": str(journal_id), "status": str(result.get("status", "discarded"))}


@router.get("/periods")
async def list_periods(
    tenant_id: uuid.UUID, principal: JournalReader, factory: Factory
) -> dict[str, Any]:
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        rows = (
            (
                await s.execute(
                    text(
                        "SELECT id, entity_id, start_date, end_date, status::text AS status "
                        "FROM ledger.periods ORDER BY start_date"
                    )
                )
            )
            .mappings()
            .all()
        )
    return {
        "periods": [
            {
                "id": str(r["id"]),
                "entity_id": str(r["entity_id"]),
                "start_date": r["start_date"].isoformat(),
                "end_date": r["end_date"].isoformat(),
                "status": r["status"],
            }
            for r in rows
        ]
    }


@router.post("/periods", status_code=201)
async def create_period(
    tenant_id: uuid.UUID,
    payload: PeriodRequest,
    principal: PeriodManager,
    factory: Factory,
    ledger: Ledger,
) -> dict[str, Any]:
    """Open an accounting period for the entity (the organisation's only entity by default)."""
    if payload.end_date < payload.start_date:
        raise ProblemHTTPException(422, "The period ends before it starts.", "invalid_period")
    if (payload.end_date - payload.start_date).days > 370:
        raise ProblemHTTPException(
            422, "A period may cover at most one financial year.", "invalid_period"
        )
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        entity_ids = [
            row[0]
            for row in (
                await s.execute(text("SELECT id FROM app.entities ORDER BY created_at"))
            ).all()
        ]
    if payload.entity_id is not None and payload.entity_id not in entity_ids:
        raise ProblemHTTPException(404, "Not found.", "not_found")
    if payload.entity_id is None and len(entity_ids) != 1:
        raise ProblemHTTPException(422, "Name the entity for this period.", "entity_required")
    entity_id = payload.entity_id or entity_ids[0]
    try:
        created = await ledger.create_period(
            tenant_id=tenant_id,
            actor_id=principal.user_id,
            entity_id=entity_id,
            start_date=payload.start_date.isoformat(),
            end_date=payload.end_date.isoformat(),
        )
    except (LedgerRejectedError, LedgerUnavailableError) as exc:
        raise _ledger_problem(exc) from exc
    return {
        "id": str(created["id"]),
        "entity_id": str(entity_id),
        "start_date": payload.start_date.isoformat(),
        "end_date": payload.end_date.isoformat(),
        "status": "open",
    }

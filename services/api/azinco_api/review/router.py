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

import contextlib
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
                               count(l.id) AS line_count, coalesce(sum(l.base_debit), 0) AS total,
                               (SELECT count(*) FROM app.review_queries q
                                 WHERE q.journal_id = j.id AND q.status = 'open') AS open_queries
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
            {
                **_head_out(dict(r)),
                "line_count": r["line_count"],
                "total": _money(r["total"]),
                "open_queries": r["open_queries"],
            }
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
        queries = await _queries(s, journal_id=journal_id)
        revision = (
            (
                await s.execute(
                    text(
                        "SELECT replaces_journal_id, reason, edited_by, created_at "
                        "FROM app.journal_revisions WHERE journal_id = :jid"
                    ),
                    {"jid": journal_id},
                )
            )
            .mappings()
            .first()
        )
        replaced_by = (
            await s.execute(
                text("SELECT journal_id FROM app.journal_revisions WHERE replaces_journal_id = :j"),
                {"j": journal_id},
            )
        ).scalar_one_or_none()
    debit = sum((Decimal(r["debit"]) for r in lines), Decimal(0))
    credit = sum((Decimal(r["credit"]) for r in lines), Decimal(0))
    return {
        "journal": _head_out(head),
        "revision": {
            "replaces_journal_id": str(revision["replaces_journal_id"]) if revision else None,
            "reason": revision["reason"] if revision else None,
            "edited_at": revision["created_at"].isoformat() if revision else None,
            "replaced_by_journal_id": str(replaced_by) if replaced_by else None,
        },
        "queries": queries,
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
            open_queries = (
                await s.execute(
                    text(
                        "SELECT count(*) FROM app.review_queries "
                        "WHERE journal_id = :jid AND status = 'open'"
                    ),
                    {"jid": journal_id},
                )
            ).scalar_one()
            if open_queries:
                raise ProblemHTTPException(
                    409,
                    f"{open_queries} question(s) or escalation(s) on this journal are still open.",
                    "open_queries",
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


# ----------------------------------------------------------------------------- queries
class QueryRequest(BaseModel):
    message: str = Field(min_length=3, max_length=2000)


class ResolveRequest(BaseModel):
    response: str = Field(min_length=3, max_length=2000)


_QUERY_SQL = (
    "SELECT q.id, q.journal_id, q.kind, q.status, q.message, q.raised_by, q.raised_at, "
    "q.response, q.responded_by, q.responded_at FROM app.review_queries q"
)


def _query_out(r: Any) -> dict[str, Any]:
    return {
        "id": str(r["id"]),
        "journal_id": str(r["journal_id"]),
        "kind": r["kind"],
        "status": r["status"],
        "message": r["message"],
        "raised_by": str(r["raised_by"]),
        "raised_at": r["raised_at"].isoformat(),
        "response": r["response"],
        "responded_by": str(r["responded_by"]) if r["responded_by"] else None,
        "responded_at": r["responded_at"].isoformat() if r["responded_at"] else None,
    }


async def _queries(
    s: AsyncSession, *, journal_id: uuid.UUID | None = None, status: str | None = None
) -> list[dict[str, Any]]:
    where: list[str] = []
    params: dict[str, object] = {}
    if journal_id is not None:
        where.append("q.journal_id = :jid")
        params["jid"] = journal_id
    if status is not None:
        where.append("q.status = :st")
        params["st"] = status
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    rows = (
        (await s.execute(text(_QUERY_SQL + clause + " ORDER BY q.raised_at"), params))
        .mappings()
        .all()
    )
    return [_query_out(r) for r in rows]


async def _raise_query(
    factory: async_sessionmaker[AsyncSession],
    principal: Principal,
    tenant_id: uuid.UUID,
    journal_id: uuid.UUID,
    kind: Literal["client_question", "escalation"],
    message: str,
) -> dict[str, Any]:
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        head = await _head(s, journal_id)
        if head["status"] != "draft":
            raise ProblemHTTPException(
                409, f"Only drafts can be queried (status {head['status']}).", "not_a_draft"
            )
        row = (
            (
                await s.execute(
                    text(
                        "INSERT INTO app.review_queries (tenant_id, journal_id, kind, message, "
                        "raised_by) VALUES (:tid, :jid, :kind, :msg, :uid) RETURNING id, "
                        "journal_id, kind, status, message, raised_by, raised_at, response, "
                        "responded_by, responded_at"
                    ),
                    {
                        "tid": tenant_id,
                        "jid": journal_id,
                        "kind": kind,
                        "msg": message.strip(),
                        "uid": principal.user_id,
                    },
                )
            )
            .mappings()
            .one()
        )
        await record(
            s,
            f"review.{kind}_raised",
            actor_id=principal.user_id,
            tenant_id=tenant_id,
            resource_type="review_query",
            resource_id=row["id"],
            details={"journal_id": str(journal_id)},
        )
    return _query_out(row)


@router.post("/journals/{journal_id}/ask-client", status_code=201)
async def ask_client(
    tenant_id: uuid.UUID,
    journal_id: uuid.UUID,
    payload: QueryRequest,
    principal: Decider,
    factory: Factory,
) -> dict[str, Any]:
    """Ask the client a question; the journal cannot be approved until it is answered."""
    return await _raise_query(
        factory, principal, tenant_id, journal_id, "client_question", payload.message
    )


@router.post("/journals/{journal_id}/escalate", status_code=201)
async def escalate(
    tenant_id: uuid.UUID,
    journal_id: uuid.UUID,
    payload: QueryRequest,
    principal: Decider,
    factory: Factory,
) -> dict[str, Any]:
    """Escalate to another reviewer; only someone else may resolve it (database CHECK)."""
    return await _raise_query(
        factory, principal, tenant_id, journal_id, "escalation", payload.message
    )


@router.get("/queries")
async def list_queries(
    tenant_id: uuid.UUID,
    principal: JournalReader,
    factory: Factory,
    status: Literal["open", "answered", "resolved"] = "open",
) -> dict[str, Any]:
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        items = await _queries(s, status=status)
    return {"status": status, "count": len(items), "queries": items}


@router.post("/queries/{query_id}/resolve")
async def resolve_query(
    tenant_id: uuid.UUID,
    query_id: uuid.UUID,
    payload: ResolveRequest,
    principal: Decider,
    factory: Factory,
) -> dict[str, Any]:
    """Close a query with the reviewer's response.

    An escalation is resolved by a different reviewer than the one who raised it. A client question
    is normally closed after the client answers; a reviewer may also withdraw it with a response.
    """
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        current = (
            (await s.execute(text(_QUERY_SQL + " WHERE q.id = :id FOR UPDATE"), {"id": query_id}))
            .mappings()
            .first()
        )
        if current is None:
            raise ProblemHTTPException(404, "Not found.", "not_found")
        if current["status"] == "resolved":
            raise ProblemHTTPException(409, "The query is already resolved.", "query_resolved")
        if current["kind"] == "escalation" and current["raised_by"] == principal.user_id:
            raise ProblemHTTPException(
                403, "Another reviewer must resolve your escalation.", "own_escalation"
            )
        # A client's answer is kept; the reviewer's closing note is added to it.
        response = payload.response.strip()
        if current["response"]:
            response = f"{current['response']}\n--- Reviewer: {response}"
        row = (
            (
                await s.execute(
                    text(
                        "UPDATE app.review_queries SET status = 'resolved', response = :r, "
                        "responded_by = :uid, responded_at = now() WHERE id = :id RETURNING id, "
                        "journal_id, kind, status, message, raised_by, raised_at, response, "
                        "responded_by, responded_at"
                    ),
                    {"r": response, "uid": principal.user_id, "id": query_id},
                )
            )
            .mappings()
            .one()
        )
        await record(
            s,
            "review.query_resolved",
            actor_id=principal.user_id,
            tenant_id=tenant_id,
            resource_type="review_query",
            resource_id=query_id,
            details={"kind": row["kind"], "journal_id": str(row["journal_id"])},
        )
    return _query_out(row)


# ----------------------------------------------------------------------------- edit
_AMOUNT = r"^\d{1,16}(\.\d{1,4})?$"


class EditLine(BaseModel):
    account_code: str = Field(min_length=1, max_length=20)
    debit: str = Field(default="0", pattern=_AMOUNT)
    credit: str = Field(default="0", pattern=_AMOUNT)
    memo: str | None = Field(default=None, max_length=500)
    from_line: int | None = Field(default=None, ge=1)


class EditRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)
    lines: list[EditLine] = Field(min_length=2, max_length=500)


@router.post("/journals/{journal_id}/edit", status_code=201)
async def edit_journal(
    tenant_id: uuid.UUID,
    journal_id: uuid.UUID,
    payload: EditRequest,
    principal: Decider,
    factory: Factory,
    ledger: Ledger,
) -> dict[str, Any]:
    """Replace a draft with the reviewer's corrected lines (HITL-04; never touches posted entries).

    Checked in code before anything is written: one side per line, known active accounts, debits
    equal credits. A line taken from the old draft (`from_line`) keeps its evidence; a new line is
    `manual_with_approval` evidence and is covered by the approval that later posts the journal.
    The old draft is discarded with the reason; open queries move to the new draft.
    """
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        head = await _head(s, journal_id)
        if head["status"] != "draft":
            raise ProblemHTTPException(
                409, f"Only drafts can be edited (status {head['status']}).", "not_a_draft"
            )
        if head["source"] not in {"agent", "manual", "opening"}:
            raise ProblemHTTPException(409, "Reversal drafts cannot be edited.", "not_editable")
        currency = (
            await s.execute(
                text("SELECT functional_currency FROM app.entities WHERE id = :eid"),
                {"eid": head["entity_id"]},
            )
        ).scalar_one()
        accounts = {
            str(code): account_id
            for code, account_id in (
                await s.execute(
                    text("SELECT code, id FROM ledger.accounts WHERE entity_id = :eid AND active"),
                    {"eid": head["entity_id"]},
                )
            ).all()
        }
        old_lines = {
            r["line_no"]: r
            for r in (
                await s.execute(
                    text(
                        "SELECT line_no, evidence_type::text AS evidence_type, document_id, "
                        "extraction_field_id, rule_version_id, tax_code FROM ledger.journal_lines "
                        "WHERE journal_id = :jid"
                    ),
                    {"jid": journal_id},
                )
            )
            .mappings()
            .all()
        }

    problems: list[str] = []
    new_lines: list[dict[str, object]] = []
    total_dr = total_cr = Decimal(0)
    for n, line in enumerate(payload.lines, start=1):
        where = f"line {n} ({line.account_code})"
        debit, credit = Decimal(line.debit), Decimal(line.credit)
        if (debit > 0) == (credit > 0):
            problems.append(f"{where}: give exactly one of debit or credit")
            continue
        account_id = accounts.get(line.account_code.strip())
        if account_id is None:
            problems.append(f"{where}: the entity has no active account {line.account_code}")
            continue
        evidence: dict[str, object] = {"evidence_type": "manual_with_approval"}
        if line.from_line is not None:
            source = old_lines.get(line.from_line)
            if source is None:
                problems.append(f"{where}: line {line.from_line} is not in the draft")
                continue
            evidence = {
                "evidence_type": source["evidence_type"],
                "document_id": str(source["document_id"]) if source["document_id"] else None,
                "extraction_field_id": (
                    str(source["extraction_field_id"]) if source["extraction_field_id"] else None
                ),
                "rule_version_id": (
                    str(source["rule_version_id"]) if source["rule_version_id"] else None
                ),
                "tax_code": source["tax_code"],
            }
        total_dr += debit
        total_cr += credit
        new_lines.append(
            {
                "account_id": str(account_id),
                "debit": _money(debit),
                "credit": _money(credit),
                "currency": str(currency),
                "memo": (line.memo or "").strip()[:500] or None,
                **{k: v for k, v in evidence.items() if v is not None},
            }
        )
    if not problems and total_dr != total_cr:
        problems.append(
            f"debits {_money(total_dr)} and credits {_money(total_cr)} differ by "
            f"{_money(abs(total_dr - total_cr))}"
        )
    if problems:
        raise ProblemHTTPException(
            422,
            f"The edit has {len(problems)} problem(s); nothing was changed.",
            "invalid_edit",
            errors=[{"message": p} for p in problems],
        )

    description = str(head["description"])
    if not description.endswith("(revised by reviewer)"):
        description = f"{description} (revised by reviewer)"[:500]
    draft: dict[str, object] = {
        "entity_id": str(head["entity_id"]),
        "journal_date": head["journal_date"].isoformat(),
        "description": description,
        "source": head["source"],
        "lines": new_lines,
    }
    reason = payload.reason.strip()
    try:
        created = await ledger.create_draft(
            tenant_id=tenant_id, actor_id=principal.user_id, draft=draft
        )
    except (LedgerRejectedError, LedgerUnavailableError) as exc:
        raise _ledger_problem(exc) from exc
    new_id = uuid.UUID(str(created["id"]))
    try:
        await ledger.discard_journal(
            tenant_id=tenant_id,
            actor_id=principal.user_id,
            journal_id=journal_id,
            reason=f"Replaced by reviewer edit {new_id}: {reason}"[:500],
        )
    except (LedgerRejectedError, LedgerUnavailableError) as exc:
        # Never leave two live drafts for the same item: withdraw the new one.
        with contextlib.suppress(LedgerRejectedError, LedgerUnavailableError):
            await ledger.discard_journal(
                tenant_id=tenant_id,
                actor_id=principal.user_id,
                journal_id=new_id,
                reason="Edit abandoned: the original draft could not be replaced",
            )
        raise _ledger_problem(exc) from exc

    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        await s.execute(
            text(
                "INSERT INTO app.journal_revisions (tenant_id, journal_id, replaces_journal_id, "
                "reason, edited_by) VALUES (:tid, :new, :old, :reason, :uid)"
            ),
            {
                "tid": tenant_id,
                "new": new_id,
                "old": journal_id,
                "reason": reason,
                "uid": principal.user_id,
            },
        )
        moved = len(
            (
                await s.execute(
                    text(
                        "UPDATE app.review_queries SET journal_id = :new "
                        "WHERE journal_id = :old AND status <> 'resolved' RETURNING id"
                    ),
                    {"new": new_id, "old": journal_id},
                )
            ).all()
        )
        await s.execute(
            text(
                "UPDATE app.opening_balance_uploads SET journal_id = :new WHERE journal_id = :old"
            ),
            {"new": new_id, "old": journal_id},
        )
        await record(
            s,
            "review.journal_edited",
            actor_id=principal.user_id,
            tenant_id=tenant_id,
            resource_type="journal",
            resource_id=new_id,
            details={
                "replaces_journal_id": str(journal_id),
                "reason": reason,
                "lines": len(new_lines),
                "total": _money(total_dr),
                "queries_moved": moved,
            },
        )
    return {
        "journal_id": str(new_id),
        "replaces_journal_id": str(journal_id),
        "status": "draft",
        "total_debit": _money(total_dr),
        "total_credit": _money(total_cr),
        "line_count": len(new_lines),
    }


@router.get("/accounts")
async def list_accounts(
    tenant_id: uuid.UUID, principal: JournalReader, factory: Factory
) -> dict[str, Any]:
    """Active ledger accounts of the organisation's entities, for choosing lines when editing."""
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        rows = (
            (
                await s.execute(
                    text(
                        "SELECT a.entity_id, a.code, a.name, a.class::text AS account_class, "
                        "a.is_suspense FROM ledger.accounts a WHERE a.active ORDER BY a.code"
                    )
                )
            )
            .mappings()
            .all()
        )
    return {
        "accounts": [
            {
                "entity_id": str(r["entity_id"]),
                "code": r["code"],
                "name": r["name"],
                "account_class": r["account_class"],
                "is_suspense": r["is_suspense"],
            }
            for r in rows
        ]
    }

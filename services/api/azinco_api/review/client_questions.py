"""The client's side of "ask client" (BS §7.5, HITL-03).

The client sees only questions addressed to them (never escalations between reviewers) and answers
each once. An answer does not approve anything: the reviewer reads it and then resolves the
question, approves, edits or rejects the journal.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text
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

router = APIRouter(
    prefix="/api/v1/tenants/{tenant_id}/questions",
    tags=["client-questions"],
    dependencies=[Depends(csrf_protect)],
)

Reader = Annotated[Principal, Depends(require_tenant_permission(Permission.TENANT_READ))]
Manager = Annotated[Principal, Depends(require_tenant_permission(Permission.TENANT_MANAGE))]
Factory = Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)]


class AnswerRequest(BaseModel):
    answer: str = Field(min_length=2, max_length=2000)


def _out(r: Any) -> dict[str, Any]:
    return {
        "id": str(r["id"]),
        "about": r["description"],
        "journal_date": r["journal_date"].isoformat() if r["journal_date"] else None,
        "status": r["status"],
        "question": r["message"],
        "asked_at": r["raised_at"].isoformat(),
        "answer": r["response"],
        "answered_at": r["responded_at"].isoformat() if r["responded_at"] else None,
    }


_SQL = (
    "SELECT q.id, q.status, q.message, q.raised_at, q.response, q.responded_at, "
    "j.description, j.journal_date FROM app.review_queries q "
    "LEFT JOIN ledger.journals j ON j.id = q.journal_id WHERE q.kind = 'client_question'"
)


@router.get("")
async def list_questions(
    tenant_id: uuid.UUID,
    principal: Reader,
    factory: Factory,
    status: Literal["open", "answered", "resolved"] = "open",
) -> dict[str, Any]:
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        rows = (
            (
                await s.execute(
                    text(_SQL + " AND q.status = :st ORDER BY q.raised_at"), {"st": status}
                )
            )
            .mappings()
            .all()
        )
    return {"status": status, "count": len(rows), "questions": [_out(r) for r in rows]}


@router.post("/{question_id}/answer")
async def answer_question(
    tenant_id: uuid.UUID,
    question_id: uuid.UUID,
    payload: AnswerRequest,
    principal: Manager,
    factory: Factory,
) -> dict[str, Any]:
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        current = (
            (await s.execute(text(_SQL + " AND q.id = :id FOR UPDATE OF q"), {"id": question_id}))
            .mappings()
            .first()
        )
        if current is None:
            raise ProblemHTTPException(404, "Not found.", "not_found")
        if current["status"] != "open":
            raise ProblemHTTPException(
                409, "This question has already been answered.", "question_closed"
            )
        await s.execute(
            text(
                "UPDATE app.review_queries SET status = 'answered', response = :a, "
                "responded_by = :uid, responded_at = now() WHERE id = :id"
            ),
            {"a": payload.answer.strip(), "uid": principal.user_id, "id": question_id},
        )
        await record(
            s,
            "review.client_question_answered",
            actor_id=principal.user_id,
            tenant_id=tenant_id,
            resource_type="review_query",
            resource_id=question_id,
        )
        row = (
            (await s.execute(text(_SQL + " AND q.id = :id"), {"id": question_id})).mappings().one()
        )
    return _out(row)

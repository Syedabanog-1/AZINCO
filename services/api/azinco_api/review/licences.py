"""Reviewer licence register (BS §8.7; Blueprint §2.12; migration 0011).

* A reviewer enters each professional licence (body, number, jurisdiction, validity). It starts as
  `pending` and cannot approve anything while pending.
* A platform administrator or compliance officer verifies or revokes it after checking it with the
  professional body. Nobody verifies their own licence (database CHECK). Every decision is audited.
* At approval time the database snapshots the approver's verified, unexpired licence for the
  entity's jurisdiction onto the approval; the API refuses to post without one.

AZINCO records the licence and who checked it; it does not itself confirm a licence with the
professional body. That check is done by the verifying officer outside the platform.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from azinco_api.audit.writer import record
from azinco_api.auth.deps import (
    ProblemHTTPException,
    csrf_protect,
    get_session_factory,
    require_mfa_satisfied,
    require_platform_permission,
)
from azinco_api.auth.rbac import Permission
from azinco_api.auth.service import Principal
from azinco_api.db.models import TenantRole
from azinco_api.db.tenancy import tenant_session

router = APIRouter(tags=["reviewer-licences"], dependencies=[Depends(csrf_protect)])

Factory = Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)]
Officer = Annotated[
    Principal, Depends(require_platform_permission(Permission.PLATFORM_REVIEWER_LICENCES_MANAGE))
]
SignedIn = Annotated[Principal, Depends(require_mfa_satisfied)]

REVIEWER_ROLES = frozenset({TenantRole.REVIEWER, TenantRole.SECOND_REVIEWER})


class LicenceIn(BaseModel):
    professional_body: str = Field(min_length=2, max_length=120)
    licence_number: str = Field(min_length=1, max_length=80)
    jurisdiction: str = Field(pattern=r"^[A-Z]{2}$")
    valid_from: date
    valid_until: date | None = None


class DecisionIn(BaseModel):
    note: str = Field(min_length=3, max_length=500)


def _out(r: Any) -> dict[str, Any]:
    today = datetime.now(UTC).date()
    expired = r["valid_until"] is not None and r["valid_until"] < today
    return {
        "id": str(r["id"]),
        "user_id": str(r["user_id"]),
        "professional_body": r["professional_body"],
        "licence_number": r["licence_number"],
        "jurisdiction": str(r["jurisdiction"]),
        "valid_from": r["valid_from"].isoformat(),
        "valid_until": r["valid_until"].isoformat() if r["valid_until"] else None,
        "status": r["status"],
        "usable_for_approval": r["status"] == "verified"
        and not expired
        and r["valid_from"] <= today,
        "verified_by": str(r["verified_by"]) if r["verified_by"] else None,
        "verified_at": r["verified_at"].isoformat() if r["verified_at"] else None,
        "decision_note": r["decision_note"],
        "created_at": r["created_at"].isoformat(),
    }


@router.post("/api/v1/me/reviewer-licences", status_code=201)
async def add_my_licence(
    payload: LicenceIn, principal: SignedIn, factory: Factory
) -> dict[str, Any]:
    """A reviewer records one of their licences; it waits for verification (`pending`)."""
    if not any(m.role in REVIEWER_ROLES for m in principal.memberships):
        raise ProblemHTTPException(
            403, "Only reviewers record professional licences.", "reviewer_role_required"
        )
    if payload.valid_until is not None and payload.valid_until < payload.valid_from:
        raise ProblemHTTPException(422, "The licence ends before it starts.", "invalid_validity")
    try:
        async with tenant_session(factory, None, principal.user_id) as s:
            row = (
                (
                    await s.execute(
                        text(
                            "INSERT INTO app.reviewer_licences (user_id, holder_name, "
                            "professional_body, licence_number, jurisdiction, valid_from, "
                            "valid_until) VALUES (:uid, :holder, :body, :num, :jur, :vf, :vu) "
                            "RETURNING "
                            "id, user_id, professional_body, licence_number, jurisdiction, "
                            "valid_from, valid_until, "
                            "status, verified_by, verified_at, decision_note, created_at"
                        ),
                        {
                            "uid": principal.user_id,
                            "holder": principal.display_name,  # from the session, not the request
                            "body": payload.professional_body.strip(),
                            "num": payload.licence_number.strip(),
                            "jur": payload.jurisdiction,
                            "vf": payload.valid_from,
                            "vu": payload.valid_until,
                        },
                    )
                )
                .mappings()
                .one()
            )
            await record(
                s,
                "reviewer_licence.recorded",
                actor_id=principal.user_id,
                resource_type="reviewer_licence",
                resource_id=row["id"],
                details={"jurisdiction": payload.jurisdiction, "body": row["professional_body"]},
            )
    except IntegrityError as exc:
        raise ProblemHTTPException(
            409, "This licence is already recorded.", "licence_exists"
        ) from exc
    return _out(row)


@router.get("/api/v1/me/reviewer-licences")
async def my_licences(principal: SignedIn, factory: Factory) -> dict[str, Any]:
    async with tenant_session(factory, None, principal.user_id) as s:
        rows = (
            (
                await s.execute(
                    text(
                        "SELECT "
                        "id, user_id, professional_body, licence_number, jurisdiction, "
                        "valid_from, valid_until, "
                        "status, verified_by, verified_at, decision_note, created_at"
                        " FROM app.reviewer_licences WHERE user_id = :uid ORDER BY created_at"
                    ),
                    {"uid": principal.user_id},
                )
            )
            .mappings()
            .all()
        )
    return {"licences": [_out(r) for r in rows]}


@router.get("/api/v1/platform/reviewer-licences")
async def list_licences(
    principal: Officer,
    factory: Factory,
    status: Literal["pending", "verified", "revoked"] = "pending",
) -> dict[str, Any]:
    """Licences awaiting a decision (or in another status), oldest first, with the holder."""
    async with tenant_session(factory, None, principal.user_id) as s:
        rows = (
            (
                await s.execute(
                    text(
                        "SELECT id, user_id, holder_name, professional_body, licence_number, "
                        "jurisdiction, valid_from, valid_until, status, verified_by, "
                        "verified_at, decision_note, created_at FROM app.reviewer_licences "
                        "WHERE status = :st ORDER BY created_at"
                    ),
                    {"st": status},
                )
            )
            .mappings()
            .all()
        )
    return {
        "status": status,
        "licences": [{**_out(r), "holder_name": r["holder_name"]} for r in rows],
    }


async def _decide(
    factory: async_sessionmaker[AsyncSession],
    principal: Principal,
    licence_id: uuid.UUID,
    new_status: Literal["verified", "revoked"],
    note: str,
) -> dict[str, Any]:
    try:
        async with tenant_session(factory, None, principal.user_id) as s:
            current = (
                (
                    await s.execute(
                        text(
                            "SELECT user_id, status FROM app.reviewer_licences WHERE id = :id "
                            "FOR UPDATE"
                        ),
                        {"id": licence_id},
                    )
                )
                .mappings()
                .first()
            )
            if current is None:
                raise ProblemHTTPException(404, "Not found.", "not_found")
            if current["user_id"] == principal.user_id:
                raise ProblemHTTPException(
                    403, "Nobody decides on their own licence.", "own_licence"
                )
            allowed = {"verified": {"pending"}, "revoked": {"pending", "verified"}}[new_status]
            if current["status"] not in allowed:
                raise ProblemHTTPException(
                    409,
                    f"A {current['status']} licence cannot become {new_status}.",
                    "invalid_licence_transition",
                )
            row = (
                (
                    await s.execute(
                        text(
                            "UPDATE app.reviewer_licences SET status = :st, verified_by = :uid, "
                            "verified_at = now(), decision_note = :note WHERE id = :id "
                            "RETURNING "
                            "id, user_id, professional_body, licence_number, jurisdiction, "
                            "valid_from, valid_until, "
                            "status, verified_by, verified_at, decision_note, created_at"
                        ),
                        {
                            "st": new_status,
                            "uid": principal.user_id,
                            "note": note,
                            "id": licence_id,
                        },
                    )
                )
                .mappings()
                .one()
            )
            await record(
                s,
                f"reviewer_licence.{new_status}",
                actor_id=principal.user_id,
                resource_type="reviewer_licence",
                resource_id=licence_id,
                details={"holder_id": str(row["user_id"]), "note": note},
            )
    except IntegrityError as exc:  # the CHECK constraints are the last line of defence
        raise ProblemHTTPException(409, "The decision was refused.", "licence_rejected") from exc
    return _out(row)


@router.post("/api/v1/platform/reviewer-licences/{licence_id}/verify")
async def verify_licence(
    licence_id: uuid.UUID, payload: DecisionIn, principal: Officer, factory: Factory
) -> dict[str, Any]:
    """Record that the licence was checked with the professional body (note says how)."""
    return await _decide(factory, principal, licence_id, "verified", payload.note.strip())


@router.post("/api/v1/platform/reviewer-licences/{licence_id}/revoke")
async def revoke_licence(
    licence_id: uuid.UUID, payload: DecisionIn, principal: Officer, factory: Factory
) -> dict[str, Any]:
    """Withdraw a licence (lapsed, suspended, or recorded in error); later approvals are refused."""
    return await _decide(factory, principal, licence_id, "revoked", payload.note.strip())

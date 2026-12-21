"""Policy registry API for platform officers (Step 1.3a; migration 0014).

Platform administrators and compliance officers keep the register of professional policies
(KYC documents, risk scoring, sanctions sources, thresholds, delivery modes ...):

* create a new DRAFT version of a policy (content is immutable once created);
* submit it into its approval stages (security reviewer, Counsel, Founder; Founder last);
* record each approver's decision **with the signed document as evidence** (reference and
  SHA-256). The platform records approvals given by named people; it never approves anything
  itself, and the database refuses a stage change without the matching evidence;
* activate an approved version (the previous active version is superseded in the same step);
* list outstanding decisions and the production-readiness gate.

Every change is written to the audit log.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime
from typing import Annotated, Any, Literal, NoReturn

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from azinco_api.audit.writer import record
from azinco_api.auth.deps import (
    ProblemHTTPException,
    csrf_protect,
    get_session_factory,
    require_platform_permission,
)
from azinco_api.auth.rbac import Permission
from azinco_api.auth.service import Principal
from azinco_api.db.tenancy import tenant_session
from azinco_api.policy.gate import production_readiness

router = APIRouter(tags=["policy-registry"], dependencies=[Depends(csrf_protect)])

Factory = Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)]
Officer = Annotated[
    Principal, Depends(require_platform_permission(Permission.PLATFORM_POLICIES_MANAGE))
]

ApprovalKind = Literal["security_reviewer", "counsel", "founder"]
STAGE_FOR: dict[str, str] = {
    "security_reviewer": "pending_security_review",
    "counsel": "pending_counsel_approval",
    "founder": "pending_founder_approval",
}
KIND_FOR = {v: k for k, v in STAGE_FOR.items()}
ORDER: tuple[str, ...] = ("security_reviewer", "counsel", "founder")
OPEN_STATUSES = ("draft", *STAGE_FOR.values(), "approved")


def next_stage(current: str, required: list[str]) -> str:
    """Mirror of `app.policy_next_stage`: the next required stage in order, else 'approved'."""
    start = 0 if current == "draft" else ORDER.index(KIND_FOR[current]) + 1
    for kind in ORDER[start:]:
        if kind in required:
            return STAGE_FOR[kind]
    return "approved"


class VersionIn(BaseModel):
    content: dict[str, Any]
    source_ref: str = Field(min_length=3, max_length=300)
    change_note: str = Field(min_length=3, max_length=1000)
    required_approvals: list[ApprovalKind] = Field(min_length=1)

    @field_validator("required_approvals")
    @classmethod
    def _founder_last_and_unique(cls, v: list[str]) -> list[str]:
        if "founder" not in v:
            raise ValueError("every policy needs the Founder's approval")
        return [k for k in ORDER if k in v]


class ApprovalIn(BaseModel):
    approval_kind: ApprovalKind
    decision: Literal["approved", "changes_requested", "rejected"]
    approver_name: str = Field(min_length=2, max_length=160)
    approver_organisation: str | None = Field(default=None, max_length=200)
    evidence_ref: str = Field(min_length=3, max_length=300)
    evidence_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    signed_on: date
    note: str | None = Field(default=None, max_length=2000)

    @field_validator("signed_on")
    @classmethod
    def _not_in_future(cls, v: date) -> date:
        if v > datetime.now(UTC).date():
            raise ValueError("the document cannot be signed in the future")
        return v


def _version_out(r: Any) -> dict[str, Any]:
    status = r["status"]
    required = list(r["required_approvals"])
    waiting_for = KIND_FOR.get(status)
    return {
        "id": str(r["id"]),
        "version": r["version"],
        "status": status,
        "waiting_for": waiting_for,
        "content": r["content"],
        "source_ref": r["source_ref"],
        "change_note": r["change_note"],
        "required_approvals": required,
        "effective_from": r["effective_from"].isoformat() if r["effective_from"] else None,
        "created_by": str(r["created_by"]) if r["created_by"] else None,
        "created_at": r["created_at"].isoformat(),
        "submitted_at": r["submitted_at"].isoformat() if r["submitted_at"] else None,
        "activated_at": r["activated_at"].isoformat() if r["activated_at"] else None,
        "superseded_at": r["superseded_at"].isoformat() if r["superseded_at"] else None,
    }


def _approval_out(r: Any) -> dict[str, Any]:
    return {
        "id": str(r["id"]),
        "approval_kind": r["approval_kind"],
        "decision": r["decision"],
        "approver_name": r["approver_name"],
        "approver_organisation": r["approver_organisation"],
        "evidence_ref": r["evidence_ref"],
        "evidence_sha256": r["evidence_sha256"],
        "signed_on": r["signed_on"].isoformat(),
        "note": r["note"],
        "recorded_by": str(r["recorded_by"]),
        "recorded_at": r["recorded_at"].isoformat(),
    }


async def _version_for_update(s: AsyncSession, version_id: uuid.UUID) -> Any:
    row = (
        (
            await s.execute(
                text(
                    "SELECT v.id, v.version, v.status, v.content, v.source_ref, v.change_note, "
                    "v.required_approvals, v.effective_from, v.created_by, v.created_at, "
                    "v.submitted_at, "
                    "v.activated_at, v.superseded_at, p.code FROM app.policy_versions v "
                    "JOIN app.policies p ON p.id = v.policy_id WHERE v.id = :id FOR UPDATE OF v"
                ),
                {"id": version_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise ProblemHTTPException(404, "Not found.", "not_found")
    return row


async def _set_status(s: AsyncSession, version_id: uuid.UUID, status: str) -> Any:
    return (
        (
            await s.execute(
                text(
                    "UPDATE app.policy_versions v SET status = :st WHERE v.id = :id "
                    "RETURNING v.id, v.version, v.status, v.content, v.source_ref, "
                    "v.change_note, "
                    "v.required_approvals, v.effective_from, v.created_by, v.created_at, "
                    "v.submitted_at, "
                    "v.activated_at, v.superseded_at"
                ),
                {"st": status, "id": version_id},
            )
        )
        .mappings()
        .one()
    )


# SQLSTATEs of the database guards: check, unique and insufficient-privilege violations.
GUARD_SQLSTATES = frozenset({"23514", "23505", "42501"})


def _raise_refused(exc: DBAPIError) -> NoReturn:
    """A database guard's refusal becomes a 409; anything else is a real error and propagates."""
    sqlstate = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
    if sqlstate not in GUARD_SQLSTATES:
        raise exc
    detail = str(exc.orig).splitlines()[-1][-200:]
    raise ProblemHTTPException(
        409, f"The change was refused: {detail}", "policy_rule_refused"
    ) from exc


@router.get("/api/v1/platform/policies")
async def list_policies(principal: Officer, factory: Factory) -> dict[str, Any]:
    """The register: each policy with its latest version and its active version, if any."""
    async with tenant_session(factory, None, principal.user_id) as s:
        rows = (
            (
                await s.execute(
                    text(
                        "SELECT p.code, p.area, p.title, lv.version AS latest_version, "
                        "lv.status AS latest_status, av.version AS active_version, "
                        "av.effective_from AS active_from "
                        "FROM app.policies p "
                        "JOIN LATERAL (SELECT version, status FROM app.policy_versions "
                        "  WHERE policy_id = p.id ORDER BY version DESC LIMIT 1) lv ON true "
                        "LEFT JOIN app.policy_versions av "
                        "  ON av.policy_id = p.id AND av.status = 'active' "
                        "ORDER BY p.area, p.code"
                    )
                )
            )
            .mappings()
            .all()
        )
    return {
        "policies": [
            {
                "code": r["code"],
                "area": r["area"],
                "title": r["title"],
                "latest_version": r["latest_version"],
                "latest_status": r["latest_status"],
                "waiting_for": KIND_FOR.get(r["latest_status"]),
                "active_version": r["active_version"],
                "active_from": r["active_from"].isoformat() if r["active_from"] else None,
            }
            for r in rows
        ]
    }


@router.get("/api/v1/platform/policies/outstanding")
async def outstanding_decisions(principal: Officer, factory: Factory) -> dict[str, Any]:
    """Decision register: every policy with no active version, grouped by who must act next."""
    groups: dict[str, list[dict[str, Any]]] = {
        "technical_team": [],
        "security_reviewer": [],
        "counsel": [],
        "founder": [],
    }
    async with tenant_session(factory, None, principal.user_id) as s:
        rows = (
            (
                await s.execute(
                    text(
                        "SELECT p.code, p.title, lv.version, lv.status FROM app.policies p "
                        "JOIN LATERAL (SELECT version, status FROM app.policy_versions "
                        "  WHERE policy_id = p.id ORDER BY version DESC LIMIT 1) lv ON true "
                        "WHERE NOT EXISTS (SELECT 1 FROM app.policy_versions a "
                        "  WHERE a.policy_id = p.id AND a.status = 'active') "
                        "ORDER BY p.code"
                    )
                )
            )
            .mappings()
            .all()
        )
    for r in rows:
        status = r["status"]
        item = {"code": r["code"], "title": r["title"], "version": r["version"], "status": status}
        if status in KIND_FOR:
            groups[KIND_FOR[status]].append({**item, "next_step": "record signed decision"})
        elif status == "approved":
            groups["technical_team"].append({**item, "next_step": "activate"})
        elif status == "returned":
            groups["technical_team"].append({**item, "next_step": "prepare a new version"})
        else:
            groups["technical_team"].append({**item, "next_step": "submit for approval"})
    return {"total": len(rows), "by_owner": groups}


@router.get("/api/v1/platform/policies/readiness")
async def readiness(principal: Officer, factory: Factory) -> dict[str, Any]:
    """Production gate: live onboarding stays closed until every required policy is active."""
    async with tenant_session(factory, None, principal.user_id) as s:
        return await production_readiness(s)


@router.get("/api/v1/platform/policies/{code}")
async def policy_detail(code: str, principal: Officer, factory: Factory) -> dict[str, Any]:
    async with tenant_session(factory, None, principal.user_id) as s:
        pol = (
            (
                await s.execute(
                    text("SELECT id, code, area, title FROM app.policies WHERE code = :c"),
                    {"c": code},
                )
            )
            .mappings()
            .first()
        )
        if pol is None:
            raise ProblemHTTPException(404, "Not found.", "not_found")
        versions = (
            (
                await s.execute(
                    text(
                        "SELECT v.id, v.version, v.status, v.content, v.source_ref, v.change_note, "
                        "v.required_approvals, v.effective_from, v.created_by, v.created_at, "
                        "v.submitted_at, "
                        "v.activated_at, v.superseded_at FROM app.policy_versions v "
                        "WHERE v.policy_id = :p ORDER BY v.version DESC"
                    ),
                    {"p": pol["id"]},
                )
            )
            .mappings()
            .all()
        )
        approvals = (
            (
                await s.execute(
                    text(
                        "SELECT a.*, v.version FROM app.policy_approvals a "
                        "JOIN app.policy_versions v ON v.id = a.policy_version_id "
                        "WHERE v.policy_id = :p ORDER BY a.recorded_at"
                    ),
                    {"p": pol["id"]},
                )
            )
            .mappings()
            .all()
        )
    return {
        "code": pol["code"],
        "area": pol["area"],
        "title": pol["title"],
        "versions": [
            {
                **_version_out(v),
                "approvals": [_approval_out(a) for a in approvals if a["version"] == v["version"]],
            }
            for v in versions
        ],
    }


@router.post("/api/v1/platform/policies/{code}/versions", status_code=201)
async def create_version(
    code: str, payload: VersionIn, principal: Officer, factory: Factory
) -> dict[str, Any]:
    """A new DRAFT version. Only one version may be open (draft, pending or approved) at a time."""
    try:
        async with tenant_session(factory, None, principal.user_id) as s:
            pol = (
                (
                    await s.execute(
                        text(
                            "SELECT id, pg_advisory_xact_lock(hashtext('policy:' || code)) "
                            "FROM app.policies WHERE code = :c"
                        ),
                        {"c": code},
                    )
                )
                .mappings()
                .first()
            )
            if pol is None:
                raise ProblemHTTPException(404, "Not found.", "not_found")
            open_version = await s.scalar(
                text(
                    "SELECT version FROM app.policy_versions WHERE policy_id = :p "
                    "AND status = ANY(:open) LIMIT 1"
                ),
                {"p": pol["id"], "open": list(OPEN_STATUSES)},
            )
            if open_version is not None:
                raise ProblemHTTPException(
                    409,
                    f"Version {open_version} is still open; finish or return it first.",
                    "policy_version_open",
                )
            row = (
                (
                    await s.execute(
                        text(
                            "INSERT INTO app.policy_versions AS v (policy_id, version, content, "
                            "source_ref, change_note, required_approvals, created_by) "
                            "SELECT :p, coalesce(max(version), 0) + 1, CAST(:content AS jsonb), "
                            ":src, :note, CAST(:req AS text[]), :uid "
                            "FROM app.policy_versions WHERE policy_id = :p "
                            "RETURNING v.id, v.version, v.status, v.content, v.source_ref, "
                            "v.change_note, "
                            "v.required_approvals, v.effective_from, v.created_by, v.created_at, "
                            "v.submitted_at, "
                            "v.activated_at, v.superseded_at"
                        ),
                        {
                            "p": pol["id"],
                            "content": _json(payload.content),
                            "src": payload.source_ref.strip(),
                            "note": payload.change_note.strip(),
                            "req": list(payload.required_approvals),
                            "uid": principal.user_id,
                        },
                    )
                )
                .mappings()
                .one()
            )
            await record(
                s,
                "policy.version_created",
                actor_id=principal.user_id,
                resource_type="policy_version",
                resource_id=row["id"],
                details={"code": code, "version": row["version"]},
            )
    except DBAPIError as exc:
        _raise_refused(exc)
    return {"code": code, **_version_out(row)}


@router.post("/api/v1/platform/policy-versions/{version_id}/submit")
async def submit_version(
    version_id: uuid.UUID, principal: Officer, factory: Factory
) -> dict[str, Any]:
    """Send a draft to its first approval stage; its content can no longer change."""
    try:
        async with tenant_session(factory, None, principal.user_id) as s:
            current = await _version_for_update(s, version_id)
            if current["status"] != "draft":
                raise ProblemHTTPException(
                    409,
                    f"Only a draft can be submitted (this one is {current['status']}).",
                    "invalid_policy_transition",
                )
            row = await _set_status(
                s, version_id, next_stage("draft", list(current["required_approvals"]))
            )
            await record(
                s,
                "policy.version_submitted",
                actor_id=principal.user_id,
                resource_type="policy_version",
                resource_id=version_id,
                details={"code": current["code"], "stage": row["status"]},
            )
    except DBAPIError as exc:
        _raise_refused(exc)
    return {"code": current["code"], **_version_out(row)}


@router.post("/api/v1/platform/policy-versions/{version_id}/approvals", status_code=201)
async def record_approval(
    version_id: uuid.UUID, payload: ApprovalIn, principal: Officer, factory: Factory
) -> dict[str, Any]:
    """Record a named approver's signed decision, then move the version on (or return it)."""
    if payload.decision != "approved" and not (payload.note and len(payload.note.strip()) >= 3):
        raise ProblemHTTPException(
            422, "Say what the approver asked to change.", "decision_note_required"
        )
    try:
        async with tenant_session(factory, None, principal.user_id) as s:
            current = await _version_for_update(s, version_id)
            if current["status"] != STAGE_FOR[payload.approval_kind]:
                raise ProblemHTTPException(
                    409,
                    f"The version is {current['status']}; it is not waiting for the "
                    f"{payload.approval_kind.replace('_', ' ')}.",
                    "not_waiting_for_this_approval",
                )
            approval = (
                (
                    await s.execute(
                        text(
                            "INSERT INTO app.policy_approvals (policy_version_id, approval_kind, "
                            "decision, approver_name, approver_organisation, evidence_ref, "
                            "evidence_sha256, signed_on, note) VALUES (:v, :k, :d, :n, :o, :r, "
                            ":h, :on, :note) RETURNING *"
                        ),
                        {
                            "v": version_id,
                            "k": payload.approval_kind,
                            "d": payload.decision,
                            "n": payload.approver_name.strip(),
                            "o": payload.approver_organisation,
                            "r": payload.evidence_ref.strip(),
                            "h": payload.evidence_sha256,
                            "on": payload.signed_on,
                            "note": payload.note,
                        },
                    )
                )
                .mappings()
                .one()
            )
            new_status = (
                next_stage(current["status"], list(current["required_approvals"]))
                if payload.decision == "approved"
                else "returned"
            )
            row = await _set_status(s, version_id, new_status)
            await record(
                s,
                "policy.approval_recorded",
                actor_id=principal.user_id,
                resource_type="policy_version",
                resource_id=version_id,
                details={
                    "code": current["code"],
                    "kind": payload.approval_kind,
                    "decision": payload.decision,
                    "approver": payload.approver_name.strip(),
                    "evidence_sha256": payload.evidence_sha256,
                    "new_status": new_status,
                },
            )
    except DBAPIError as exc:
        _raise_refused(exc)
    return {"code": current["code"], **_version_out(row), "approval": _approval_out(approval)}


@router.post("/api/v1/platform/policy-versions/{version_id}/activate")
async def activate_version(
    version_id: uuid.UUID, principal: Officer, factory: Factory
) -> dict[str, Any]:
    """Make an approved version the active one from today; the previous one is superseded."""
    today = datetime.now(UTC).date()
    try:
        async with tenant_session(factory, None, principal.user_id) as s:
            current = await _version_for_update(s, version_id)
            if current["status"] != "approved":
                raise ProblemHTTPException(
                    409,
                    f"Only an approved version can be activated (this one is {current['status']}).",
                    "invalid_policy_transition",
                )
            previous = await s.scalar(
                text(
                    "UPDATE app.policy_versions SET status = 'superseded' "
                    "WHERE policy_id = (SELECT policy_id FROM app.policy_versions WHERE id = :id) "
                    "AND status = 'active' RETURNING version"
                ),
                {"id": version_id},
            )
            row = (
                (
                    await s.execute(
                        text(
                            "UPDATE app.policy_versions v SET status = 'active', "
                            "effective_from = :d WHERE v.id = :id "
                            "RETURNING v.id, v.version, v.status, v.content, v.source_ref, "
                            "v.change_note, "
                            "v.required_approvals, v.effective_from, v.created_by, v.created_at, "
                            "v.submitted_at, "
                            "v.activated_at, v.superseded_at"
                        ),
                        {"d": today, "id": version_id},
                    )
                )
                .mappings()
                .one()
            )
            await record(
                s,
                "policy.version_activated",
                actor_id=principal.user_id,
                resource_type="policy_version",
                resource_id=version_id,
                details={
                    "code": current["code"],
                    "version": row["version"],
                    "superseded_version": previous,
                    "effective_from": today.isoformat(),
                },
            )
    except (DBAPIError, IntegrityError) as exc:
        _raise_refused(exc)
    return {"code": current["code"], **_version_out(row), "superseded_version": previous}


def _json(value: dict[str, Any]) -> str:
    return json.dumps(value, sort_keys=True, default=str)

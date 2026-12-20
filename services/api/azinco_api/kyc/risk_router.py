"""Client risk assessment API (Phase 1 Step 1.3c, migration 0016, ADR-0022).

* `GET  /api/v1/tenants/{tenant_id}/risk` (`kyc:verify` or `review:second_approve`, verified
  MFA): the confirmed and the prepared assessment, the values the KYC checklist and the sanctions
  screening give today, the factors and options of the pack, and whether the pack rests on
  approved policy. Reviewers only: a risk rating can reveal a sanctions or PEP concern, and
  showing it to the client could amount to tipping off.
* `POST .../risk/assessments` (`kyc:verify`, verified MFA): a reviewer answers the factors and
  raises any mandatory escalation by hand; the current sanctions screening (Step 1.3d) adds
  `possible_sanctions_match` / `confirmed_sanctions_prohibition` itself, and the PEP
  determinations (Step 1.3e) add `foreign_pep` / `domestic_or_io_pep`; these cannot be left
  out; the engine computes the score, bands and escalations.
  A newer prepared assessment replaces an older one.
* `POST .../risk/assessments/{id}/confirm` (`kyc:verify` or `review:second_approve`, verified MFA):
  confirms it. A high final band needs a second reviewer who did not prepare it; an incomplete
  assessment, or one based on a replaced checklist, cannot be confirmed (database-enforced).

The figures are computed by code from the pack and stored with the pack's SHA-256; nobody types
a score. Every change is audited.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict
from typing import Annotated, Any, NoReturn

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
    require_mfa_satisfied,
    require_tenant_permission,
)
from azinco_api.auth.rbac import Permission, tenant_permissions
from azinco_api.auth.service import Principal
from azinco_api.db.tenancy import tenant_session
from azinco_api.kyc.acceptance import pep_flags
from azinco_api.kyc.basis import risk_production_basis
from azinco_api.kyc.risk import (
    RiskInputError,
    RiskPack,
    RiskPackError,
    assess,
    derive_from_checklist,
    load_risk_pack,
)
from azinco_api.sanctions.router import screening_flags

router = APIRouter(
    prefix="/api/v1/tenants/{tenant_id}/risk",
    tags=["risk"],
    dependencies=[Depends(csrf_protect)],
)

Factory = Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)]
Assessor = Annotated[Principal, Depends(require_tenant_permission(Permission.KYC_VERIFY))]
SignedIn = Annotated[Principal, Depends(require_mfa_satisfied)]

PACK_VERSION = "v1"
GUARD_SQLSTATES = frozenset({"23514", "23505", "23503", "42501"})


class AssessmentIn(BaseModel):
    answers: dict[str, str | None] = Field(default_factory=dict, max_length=20)
    flags: list[str] = Field(default_factory=list, max_length=20)
    rationale: str = Field(min_length=10, max_length=2000)


def _raise_refused(exc: DBAPIError) -> NoReturn:
    sqlstate = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
    if sqlstate not in GUARD_SQLSTATES:
        raise exc
    detail = str(exc.orig).splitlines()[-1][-200:]
    status = 403 if sqlstate == "42501" else 409
    raise ProblemHTTPException(
        status, f"The change was refused: {detail}", "risk_rule_refused"
    ) from exc


def _pack() -> RiskPack:
    try:
        return load_risk_pack(PACK_VERSION)
    except RiskPackError as exc:
        raise ProblemHTTPException(503, str(exc), "risk_pack_unavailable") from exc


def _pack_out(pack: RiskPack) -> dict[str, Any]:
    return {
        **pack.reference,
        "status": pack.status,
        "factors": [
            {
                "code": f.code,
                "title": f.title,
                "weight": f.weight,
                "derived": f.derived,
                "options": [
                    {"code": o.code, "title": o.title, "points": o.points} for o in f.options
                ],
            }
            for f in pack.factors
        ],
        "bands": {b: list(r) for b, r in pack.bands.items()},
        "periodic_review_months": dict(pack.periodic_review_months),
        "manual_escalations": [
            {"code": e.code, "title": e.title, "prohibits": e.prohibits}
            for e in pack.escalations
            if e.source == "input"
        ],
    }


async def _derived(s: AsyncSession, tenant_id: uuid.UUID) -> dict[str, Any]:
    """What the KYC checklist shows today: derived factors and checklist escalations."""
    checklist = (
        (
            await s.execute(
                text("SELECT id, escalations FROM app.kyc_checklists WHERE status = 'open'")
            )
        )
        .mappings()
        .first()
    )
    outstanding = await s.scalar(text("SELECT app.kyc_outstanding_required(:t)"), {"t": tenant_id})
    organisation_owner = bool(
        await s.scalar(
            text(
                "SELECT EXISTS (SELECT 1 FROM app.kyc_parties WHERE removed_at IS NULL "
                "AND party_kind = 'organisation')"
            )
        )
    )
    identity_outstanding = bool(
        checklist is not None
        and await s.scalar(
            text(
                "SELECT EXISTS (SELECT 1 FROM app.kyc_checklist_items WHERE checklist_id = :c "
                "AND recency = 'identity' AND requirement_state = 'required' "
                "AND status NOT IN ('verified', 'alternative_accepted'))"
            ),
            {"c": checklist["id"]},
        )
    )
    escalation_codes = [e["code"] for e in (checklist["escalations"] if checklist else [])]
    values, raised = derive_from_checklist(
        has_checklist=checklist is not None,
        outstanding_required=outstanding,
        checklist_escalations=escalation_codes,
        organisation_owner=organisation_owner,
        identity_outstanding=identity_outstanding,
    )
    return {
        "checklist_id": None if checklist is None else checklist["id"],
        "values": values,
        "escalations": raised,
        "outstanding_required": outstanding,
        "screening_flags": await screening_flags(s),
        "pep_flags": await pep_flags(s),
    }


COLUMNS = (
    "id, checklist_id, pack_id, pack_version, pack_sha256, answers, flags, factor_scores, total, "
    "score_band, escalations, final_band, incomplete, prohibited, review_months, "
    "needs_second_reviewer, production_ready, rationale, status, prepared_by, prepared_at, "
    "confirmed_by, confirmed_at, next_review_due"
)


def _out(row: Any, current_checklist: uuid.UUID | None) -> dict[str, Any]:
    def iso(v: Any) -> str | None:
        return None if v is None else v.isoformat()

    return {
        "id": str(row["id"]),
        "status": row["status"],
        "pack": {
            "id": row["pack_id"],
            "version": row["pack_version"],
            "sha256": row["pack_sha256"],
        },
        "answers": row["answers"],
        "flags": list(row["flags"]),
        "factors": row["factor_scores"],
        "total": row["total"],
        "score_band": row["score_band"],
        "escalations": list(row["escalations"]),
        "final_band": row["final_band"],
        "incomplete": row["incomplete"],
        "prohibited": row["prohibited"],
        "review_months": row["review_months"],
        "needs_second_reviewer": row["needs_second_reviewer"],
        "production_ready_at_preparation": row["production_ready"],
        "rationale": row["rationale"],
        "prepared_by": str(row["prepared_by"]),
        "prepared_at": iso(row["prepared_at"]),
        "confirmed_by": None if row["confirmed_by"] is None else str(row["confirmed_by"]),
        "confirmed_at": iso(row["confirmed_at"]),
        "next_review_due": iso(row["next_review_due"]),
        # The checklist changed since this assessment was made: assess again.
        "stale": row["checklist_id"] != current_checklist,
    }


async def _state(s: AsyncSession, pack: RiskPack, tenant_id: uuid.UUID) -> dict[str, Any]:
    derived = await _derived(s, tenant_id)
    rows = (
        (
            await s.execute(
                text(
                    f"SELECT {COLUMNS} FROM app.risk_assessments "  # noqa: S608
                    "WHERE status IN ('prepared', 'confirmed')"
                )
            )
        )
        .mappings()
        .all()
    )
    by_status = {r["status"]: _out(r, derived["checklist_id"]) for r in rows}
    return {
        "confirmed": by_status.get("confirmed"),
        "prepared": by_status.get("prepared"),
        "from_checklist": {
            "checklist_id": None
            if derived["checklist_id"] is None
            else str(derived["checklist_id"]),
            "values": derived["values"],
            "escalations": derived["escalations"],
            "outstanding_required": derived["outstanding_required"],
        },
        "from_screening": {"escalations": derived["screening_flags"]},
        "from_pep": {"escalations": derived["pep_flags"]},
        "pack": _pack_out(pack),
        "policy_basis": await risk_production_basis(s, pack),
    }


def _require_reviewer(principal: Principal, tenant_id: uuid.UUID) -> None:
    perms = tenant_permissions(principal.roles_in(tenant_id))
    if Permission.KYC_VERIFY not in perms and Permission.SECOND_REVIEW_APPROVE not in perms:
        raise ProblemHTTPException(404, "Not found.", "not_found")
    if not principal.mfa_verified:
        raise ProblemHTTPException(
            403, "This action needs a verified MFA session.", "mfa_step_up_required"
        )


@router.get("")
async def get_risk(tenant_id: uuid.UUID, principal: SignedIn, factory: Factory) -> dict[str, Any]:
    _require_reviewer(principal, tenant_id)
    pack = _pack()
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        return await _state(s, pack, tenant_id)


@router.post("/assessments", status_code=201)
async def prepare_assessment(
    tenant_id: uuid.UUID, payload: AssessmentIn, principal: Assessor, factory: Factory
) -> dict[str, Any]:
    pack = _pack()
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            derived = await _derived(s, tenant_id)
            try:
                flags = sorted(
                    set(payload.flags) | set(derived["screening_flags"]) | set(derived["pep_flags"])
                )
                result = assess(
                    pack,
                    payload.answers,
                    derived["values"],
                    flags,
                    derived["escalations"],
                )
            except RiskInputError as exc:
                raise ProblemHTTPException(
                    422,
                    "The assessment cannot be scored.",
                    "risk_input_invalid",
                    errors=[{"message": p} for p in exc.problems],
                ) from exc
            basis = await risk_production_basis(s, pack)
            await s.execute(
                text(
                    "UPDATE app.risk_assessments SET status = 'superseded' "
                    "WHERE status = 'prepared'"
                )
            )
            row = (
                (
                    await s.execute(
                        text(
                            "INSERT INTO app.risk_assessments (tenant_id, checklist_id, pack_id, "  # noqa: S608
                            "pack_version, pack_sha256, answers, flags, factor_scores, total, "
                            "score_band, escalations, final_band, incomplete, prohibited, "
                            "review_months, needs_second_reviewer, production_ready, rationale) "
                            "VALUES (:t, :c, :pid, :pv, :ps, CAST(:answers AS jsonb), :flags, "
                            "CAST(:scores AS jsonb), :total, :sb, :esc, :fb, :inc, :pro, :rm, "
                            ":nsr, :ready, :why) "
                            f"RETURNING {COLUMNS}"
                        ),
                        {
                            "t": tenant_id,
                            "c": derived["checklist_id"],
                            "pid": pack.pack_id,
                            "pv": pack.version,
                            "ps": pack.sha256,
                            "answers": json.dumps(
                                {k: v for k, v in payload.answers.items() if v is not None},
                                sort_keys=True,
                            ),
                            "flags": flags,
                            "scores": json.dumps([asdict(f) for f in result.factors]),
                            "total": result.total,
                            "sb": result.score_band,
                            "esc": list(result.escalations),
                            "fb": result.final_band,
                            "inc": result.incomplete,
                            "pro": result.prohibited,
                            "rm": result.review_months,
                            "nsr": result.needs_second_reviewer,
                            "ready": basis["production_ready"],
                            "why": payload.rationale.strip(),
                        },
                    )
                )
                .mappings()
                .one()
            )
            await record(
                s,
                "risk.assessment_prepared",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="risk_assessment",
                resource_id=row["id"],
                details={
                    "pack": pack.reference,
                    "total": result.total,
                    "score_band": result.score_band,
                    "final_band": result.final_band,
                    "escalations": list(result.escalations),
                    "incomplete": result.incomplete,
                    "prohibited": result.prohibited,
                },
            )
            return _out(row, derived["checklist_id"])
    except DBAPIError as exc:
        _raise_refused(exc)


@router.post("/assessments/{assessment_id}/confirm")
async def confirm_assessment(
    tenant_id: uuid.UUID, assessment_id: uuid.UUID, principal: SignedIn, factory: Factory
) -> dict[str, Any]:
    _require_reviewer(principal, tenant_id)
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            current = (
                (
                    await s.execute(
                        text("SELECT status, final_band FROM app.risk_assessments WHERE id = :a"),
                        {"a": assessment_id},
                    )
                )
                .mappings()
                .first()
            )
            if current is None:
                raise ProblemHTTPException(404, "Assessment not found.", "not_found")
            if current["status"] != "prepared":
                raise ProblemHTTPException(
                    409, f"This assessment is {current['status']}.", "risk_not_prepared"
                )
            previous = await s.scalar(
                text(
                    "UPDATE app.risk_assessments SET status = 'superseded' "
                    "WHERE status = 'confirmed' RETURNING id"
                )
            )
            row = (
                (
                    await s.execute(
                        text(
                            "UPDATE app.risk_assessments SET status = 'confirmed' "  # noqa: S608
                            f"WHERE id = :a RETURNING {COLUMNS}"
                        ),
                        {"a": assessment_id},
                    )
                )
                .mappings()
                .one()
            )
            derived = await _derived(s, tenant_id)
            await record(
                s,
                "risk.assessment_confirmed",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="risk_assessment",
                resource_id=assessment_id,
                details={
                    "final_band": row["final_band"],
                    "next_review_due": row["next_review_due"].isoformat(),
                    "superseded": None if previous is None else str(previous),
                },
            )
            return _out(row, derived["checklist_id"])
    except DBAPIError as exc:
        _raise_refused(exc)

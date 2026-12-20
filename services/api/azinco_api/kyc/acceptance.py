"""PEP declarations and determinations; client acceptance (Phase 1 Step 1.3e, ADR-0024).

PEP (KYC Policy v1.1 s6, PEP-01):
* `GET  /api/v1/tenants/{tenant_id}/kyc/pep` (`tenant:read`): the persons behind the client and
  their current declarations. Reviewers' determinations are not shown here.
* `PUT  .../kyc/pep/{party_id}/declaration` (`tenant:manage`): the client declares whether the
  person is a politically exposed person (or a family member or close associate of one).
* `PUT  .../kyc/pep/{party_id}/determination` (`kyc:verify`, verified MFA): the reviewer records
  the PEP status after checking public sources, with the sources noted. A "no" from the client
  is never treated as clearance on its own.

Acceptance (Base Standard §9.6, §8.7):
* `GET  .../acceptance/status` (`tenant:read`): the client sees only pending, accepted or not
  accepted (never the reasons, which can reveal a sanctions or PEP concern).
* `GET  .../acceptance` (reviewer or second reviewer, verified MFA): every prerequisite, whether
  each is met, the PEP records and the current decision.
* `POST .../acceptance/decisions` (reviewer or second reviewer, verified MFA): accept or reject,
  with the conflict-of-interest check and the reason. The API checks every prerequisite and the
  database checks them again (`app.acceptance_guard()`), with the decider's licence status
  recorded from the licence register.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Annotated, Any, Literal, NoReturn

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from azinco_api.audit.writer import record
from azinco_api.auth.deps import (
    ProblemHTTPException,
    csrf_protect,
    get_session_factory,
    get_settings_dep,
    require_mfa_satisfied,
    require_tenant_permission,
)
from azinco_api.auth.rbac import Permission, tenant_permissions
from azinco_api.auth.service import Principal
from azinco_api.core.config import Environment, Settings
from azinco_api.db.tenancy import tenant_session
from azinco_api.kyc.basis import production_basis, risk_production_basis
from azinco_api.kyc.pack import load_pack
from azinco_api.kyc.risk import load_risk_pack
from azinco_api.policy.gate import production_readiness
from azinco_api.sanctions.router import sanctions_production_basis
from azinco_api.sanctions.screening import load_screening_pack

router = APIRouter(
    prefix="/api/v1/tenants/{tenant_id}",
    tags=["acceptance"],
    dependencies=[Depends(csrf_protect)],
)

Factory = Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)]
Reader = Annotated[Principal, Depends(require_tenant_permission(Permission.TENANT_READ))]
Manager = Annotated[Principal, Depends(require_tenant_permission(Permission.TENANT_MANAGE))]
Verifier = Annotated[Principal, Depends(require_tenant_permission(Permission.KYC_VERIFY))]
SignedIn = Annotated[Principal, Depends(require_mfa_satisfied)]
AppSettings = Annotated[Settings, Depends(get_settings_dep)]

GUARD_SQLSTATES = frozenset({"23514", "23505", "23503", "42501"})
Category = Literal[
    "none",
    "foreign",
    "domestic",
    "international_organisation",
    "associate_foreign",
    "associate_domestic",
]
FOREIGN = frozenset({"foreign", "associate_foreign"})


def pep_flag(category: str) -> str | None:
    """The mandatory risk escalation (RISK-03) a PEP category calls for."""
    if category == "none":
        return None
    return "foreign_pep" if category in FOREIGN else "domestic_or_io_pep"


class PepIn(BaseModel):
    category: Category
    position: str | None = Field(default=None, min_length=2, max_length=200)
    country: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")

    @model_validator(mode="after")
    def _position_for_pep(self) -> PepIn:
        if self.category != "none" and not self.position:
            raise ValueError("give the public position held (or held by the related PEP)")
        return self


class DeterminationIn(PepIn):
    note: str = Field(min_length=10, max_length=2000)


class DecisionIn(BaseModel):
    decision: Literal["accepted", "rejected"]
    conflict_check: Literal["no_conflict", "conflict_managed"]
    conflict_note: str | None = Field(default=None, max_length=2000)
    reason: str = Field(min_length=10, max_length=2000)

    @model_validator(mode="after")
    def _conflict_note(self) -> DecisionIn:
        if (
            self.conflict_check == "conflict_managed"
            and len((self.conflict_note or "").strip()) < 10
        ):
            raise ValueError("describe how the conflict is managed")
        return self


def _raise_refused(exc: DBAPIError) -> NoReturn:
    sqlstate = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
    if sqlstate not in GUARD_SQLSTATES:
        raise exc
    detail = str(exc.orig).splitlines()[-1][-240:]
    status = 403 if sqlstate == "42501" else 409
    raise ProblemHTTPException(
        status, f"The change was refused: {detail}", "acceptance_rule_refused"
    ) from exc


def _require_reviewer(principal: Principal, tenant_id: uuid.UUID) -> None:
    perms = tenant_permissions(principal.roles_in(tenant_id))
    if Permission.KYC_VERIFY not in perms and Permission.SECOND_REVIEW_APPROVE not in perms:
        raise ProblemHTTPException(404, "Not found.", "not_found")
    if not principal.mfa_verified:
        raise ProblemHTTPException(
            403, "This action needs a verified MFA session.", "mfa_step_up_required"
        )


# ----------------------------------------------------------------------------- PEP
async def _persons(s: AsyncSession) -> list[Any]:
    rows = await s.execute(
        text(
            "SELECT p.id, p.full_name, p.roles, "
            "d.category AS d_category, d.position AS d_position, d.country AS d_country, "
            "d.recorded_at AS d_at, r.category AS r_category, r.position AS r_position, "
            "r.country AS r_country, r.note AS r_note, r.recorded_by AS r_by, "
            "r.recorded_at AS r_at "
            "FROM app.kyc_parties p "
            "LEFT JOIN app.pep_records d ON d.party_id = p.id "
            "  AND d.record_kind = 'declaration' AND d.status = 'current' "
            "LEFT JOIN app.pep_records r ON r.party_id = p.id "
            "  AND r.record_kind = 'determination' AND r.status = 'current' "
            "WHERE p.removed_at IS NULL AND p.party_kind = 'person' ORDER BY p.created_at, p.id"
        )
    )
    return list(rows.mappings().all())


def _declaration_out(r: Any) -> dict[str, Any] | None:
    if r["d_category"] is None:
        return None
    return {
        "category": r["d_category"],
        "position": r["d_position"],
        "country": r["d_country"],
        "declared_at": r["d_at"].isoformat(),
    }


def _determination_out(r: Any) -> dict[str, Any] | None:
    if r["r_category"] is None:
        return None
    return {
        "category": r["r_category"],
        "position": r["r_position"],
        "country": r["r_country"],
        "sources_note": r["r_note"],
        "determined_by": str(r["r_by"]),
        "determined_at": r["r_at"].isoformat(),
        "risk_escalation": pep_flag(r["r_category"]),
    }


async def pep_flags(s: AsyncSession) -> list[str]:
    """Risk escalations from the current PEP determinations (used by the risk assessment)."""
    found = {
        flag
        for r in await _persons(s)
        if r["r_category"] is not None and (flag := pep_flag(r["r_category"])) is not None
    }
    return sorted(found)


@router.get("/kyc/pep")
async def list_pep(tenant_id: uuid.UUID, principal: Reader, factory: Factory) -> dict[str, Any]:
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        return {
            "persons": [
                {
                    "party_id": str(r["id"]),
                    "full_name": r["full_name"],
                    "roles": list(r["roles"]),
                    "declaration": _declaration_out(r),
                }
                for r in await _persons(s)
            ]
        }


async def _insert_pep(
    s: AsyncSession,
    tenant_id: uuid.UUID,
    party_id: uuid.UUID,
    kind: str,
    payload: PepIn,
    note: str | None,
) -> uuid.UUID:
    rec_id = await s.scalar(
        text(
            "INSERT INTO app.pep_records (tenant_id, party_id, record_kind, category, position, "
            "country, note) VALUES (:t, :p, :k, :c, :pos, :cc, :n) RETURNING id"
        ),
        {
            "t": tenant_id,
            "p": party_id,
            "k": kind,
            "c": payload.category,
            "pos": " ".join(payload.position.split()) if payload.position else None,
            "cc": payload.country,
            "n": note,
        },
    )
    if rec_id is None:  # RETURNING always yields a row on success
        raise ProblemHTTPException(500, "The record was not stored.", "internal")
    return uuid.UUID(str(rec_id))


@router.put("/kyc/pep/{party_id}/declaration")
async def declare_pep(
    tenant_id: uuid.UUID,
    party_id: uuid.UUID,
    payload: PepIn,
    principal: Manager,
    factory: Factory,
) -> dict[str, Any]:
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            rec_id = await _insert_pep(s, tenant_id, party_id, "declaration", payload, None)
            await record(
                s,
                "kyc.pep_declared",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="kyc_party",
                resource_id=party_id,
                details={"record_id": str(rec_id), "category": payload.category},
            )
    except DBAPIError as exc:
        _raise_refused(exc)
    return {"party_id": str(party_id), "record_id": str(rec_id), "category": payload.category}


@router.put("/kyc/pep/{party_id}/determination")
async def determine_pep(
    tenant_id: uuid.UUID,
    party_id: uuid.UUID,
    payload: DeterminationIn,
    principal: Verifier,
    factory: Factory,
) -> dict[str, Any]:
    note = " ".join(payload.note.split())
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            rec_id = await _insert_pep(s, tenant_id, party_id, "determination", payload, note)
            await record(
                s,
                "kyc.pep_determined",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="kyc_party",
                resource_id=party_id,
                details={"record_id": str(rec_id), "category": payload.category},
            )
    except DBAPIError as exc:
        _raise_refused(exc)
    return {
        "party_id": str(party_id),
        "record_id": str(rec_id),
        "category": payload.category,
        "risk_escalation": pep_flag(payload.category),
    }


# ----------------------------------------------------------------------------- acceptance
async def _prerequisites(
    s: AsyncSession, tenant_id: uuid.UUID, principal: Principal
) -> dict[str, Any]:
    """Every acceptance prerequisite, computed by code (the database checks them again)."""
    checks: list[dict[str, Any]] = []

    def add(code: str, ok: bool, detail: str) -> None:
        checks.append({"code": code, "met": ok, "detail": detail})

    checklist = (
        (
            await s.execute(
                text("SELECT id, generated_at FROM app.kyc_checklists WHERE status = 'open'")
            )
        )
        .mappings()
        .first()
    )
    outstanding = await s.scalar(text("SELECT app.kyc_outstanding_required(:t)"), {"t": tenant_id})

    async def changed_since(moment: Any) -> bool:
        return bool(
            await s.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM app.kyc_parties WHERE created_at > :m "
                    "OR updated_at > :m OR removed_at > :m)"
                ),
                {"m": moment},
            )
        )

    if checklist is None:
        add("kyc_checklist", False, "No KYC checklist has been generated.")
    elif await changed_since(checklist["generated_at"]):
        add("kyc_checklist", False, "The parties changed; generate the checklist again.")
    elif outstanding:
        add("kyc_checklist", False, f"{outstanding} required document(s) still outstanding.")
    else:
        add("kyc_checklist", True, "Every required document is verified or has an alternative.")

    persons = await _persons(s)
    missing = [
        r["full_name"] for r in persons if r["d_category"] is None or r["r_category"] is None
    ]
    add(
        "pep",
        not missing,
        "Every person has a PEP declaration and determination."
        if not missing
        else f"PEP declaration or determination missing for: {', '.join(missing)}.",
    )
    needed_flags = {
        flag
        for r in persons
        if r["r_category"] is not None and (flag := pep_flag(r["r_category"])) is not None
    }

    run = (
        (
            await s.execute(
                text(
                    "SELECT id, screened_at, imports, pack_sha256 FROM "
                    "app.sanctions_screening_runs WHERE status = 'current'"
                )
            )
        )
        .mappings()
        .first()
    )
    if run is None:
        add("sanctions", False, "No sanctions screening has been run.")
    else:
        unresolved = await s.scalar(
            text(
                "SELECT count(*) FROM app.sanctions_screening_results WHERE run_id = :r "
                "AND status IN ('open', 'confirmed_match')"
            ),
            {"r": run["id"]},
        )
        active = {
            str(i)
            for i in (
                await s.execute(
                    text("SELECT id FROM app.sanctions_list_imports WHERE status = 'active'")
                )
            ).scalars()
        }
        used = {i["import_id"] for i in run["imports"]}
        if unresolved:
            add("sanctions", False, f"{unresolved} possible or confirmed match(es) unresolved.")
        elif not active <= used or await changed_since(run["screened_at"]):
            add("sanctions", False, "Parties or lists changed; screen again.")
        else:
            add("sanctions", True, "Current screening has no open or confirmed match.")

    risk = (
        (
            await s.execute(
                text(
                    "SELECT id, checklist_id, final_band, prohibited, prepared_by, flags "
                    "FROM app.risk_assessments WHERE status = 'confirmed'"
                )
            )
        )
        .mappings()
        .first()
    )
    if risk is None:
        add("risk", False, "No confirmed risk assessment.")
    elif checklist is None or risk["checklist_id"] != checklist["id"]:
        add("risk", False, "The risk assessment rests on an older checklist; assess again.")
    elif risk["prohibited"]:
        add("risk", False, "The risk assessment marks the client as prohibited.")
    elif not needed_flags <= set(risk["flags"]):
        add(
            "risk",
            False,
            "PEP determinations call for "
            f"{', '.join(sorted(needed_flags - set(risk['flags'])))}; assess the risk again.",
        )
    else:
        add("risk", True, f"Confirmed, final band {risk['final_band']}.")

    jurisdiction = await s.scalar(text("SELECT home_jurisdiction FROM app.tenants"))
    licence = await s.scalar(
        text(
            "SELECT EXISTS (SELECT 1 FROM app.reviewer_licences WHERE user_id = :u "
            "AND jurisdiction = :j AND status = 'verified' AND valid_from <= current_date "
            "AND (valid_until IS NULL OR valid_until >= current_date))"
        ),
        {"u": principal.user_id, "j": jurisdiction},
    )
    add(
        "licence",
        bool(licence),
        f"Your verified licence for {jurisdiction} is on the register."
        if licence
        else f"Accepting needs your verified, unexpired licence for {jurisdiction}.",
    )
    high = risk is not None and risk["final_band"] == "high"
    if high and risk is not None:
        roles = {str(r) for r in principal.roles_in(tenant_id)}
        second_ok = "second_reviewer" in roles and principal.user_id != risk["prepared_by"]
        add(
            "four_eyes",
            second_ok,
            "High risk: accepted by a second reviewer who did not prepare the assessment."
            if second_ok
            else "High risk: a second reviewer, not the preparer of the assessment, accepts.",
        )
    return {
        "checks": checks,
        "ready_to_accept": all(c["met"] for c in checks),
        "needs_second_reviewer": high,
        "checklist_id": None if checklist is None else checklist["id"],
        "risk": risk,
        "run_id": None if run is None else run["id"],
        "persons": persons,
        "gaps": [
            "Delivery-mode availability per jurisdiction is checked when the engagement is "
            "created (Step 1.4)."
        ],
    }


async def _basis_ready(s: AsyncSession) -> dict[str, Any]:
    readiness = await production_readiness(s)
    packs = {
        "kyc_documents": (await production_basis(s, load_pack()))["production_ready"],
        "risk": (await risk_production_basis(s, load_risk_pack()))["production_ready"],
        "sanctions": (await sanctions_production_basis(s, load_screening_pack()))[
            "production_ready"
        ],
    }
    return {
        "production_ready": readiness["ready"] and all(packs.values()),
        "policies_ready": readiness["ready"],
        "packs": packs,
    }


DECISION_COLUMNS = (
    "id, decision, final_band, conflict_check, conflict_note, reason, pep_summary, "
    "basis_sha256, production_ready, jurisdiction, licence_status, decided_by, decided_by_name, "
    "decided_at, checklist_id, risk_assessment_id, screening_run_id"
)


def _decision_out(row: Any) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "decision": row["decision"],
        "final_band": row["final_band"],
        "conflict_check": row["conflict_check"],
        "conflict_note": row["conflict_note"],
        "reason": row["reason"],
        "pep_summary": row["pep_summary"],
        "basis_sha256": row["basis_sha256"],
        "production_ready": row["production_ready"],
        "jurisdiction": row["jurisdiction"],
        "licence_status": row["licence_status"],
        "decided_by": str(row["decided_by"]),
        "decided_by_name": row["decided_by_name"],
        "decided_at": row["decided_at"].isoformat(),
        "checklist_id": None if row["checklist_id"] is None else str(row["checklist_id"]),
        "risk_assessment_id": None
        if row["risk_assessment_id"] is None
        else str(row["risk_assessment_id"]),
        "screening_run_id": None
        if row["screening_run_id"] is None
        else str(row["screening_run_id"]),
    }


async def _current_decision(s: AsyncSession) -> Any:
    return (
        (
            await s.execute(
                text(
                    f"SELECT {DECISION_COLUMNS} FROM app.client_acceptance_decisions "  # noqa: S608
                    "WHERE status = 'current'"
                )
            )
        )
        .mappings()
        .first()
    )


@router.get("/acceptance/status")
async def acceptance_status(
    tenant_id: uuid.UUID, principal: Reader, factory: Factory
) -> dict[str, Any]:
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        row = await _current_decision(s)
    if row is None:
        return {"status": "pending", "decided_at": None}
    return {
        "status": "accepted" if row["decision"] == "accepted" else "not_accepted",
        "decided_at": row["decided_at"].isoformat(),
    }


@router.get("/acceptance")
async def acceptance_detail(
    tenant_id: uuid.UUID, principal: SignedIn, factory: Factory
) -> dict[str, Any]:
    _require_reviewer(principal, tenant_id)
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        pre = await _prerequisites(s, tenant_id, principal)
        current = await _current_decision(s)
        return {
            "current_decision": None if current is None else _decision_out(current),
            "checks": pre["checks"],
            "ready_to_accept": pre["ready_to_accept"],
            "needs_second_reviewer": pre["needs_second_reviewer"],
            "gaps": pre["gaps"],
            "persons": [
                {
                    "party_id": str(r["id"]),
                    "full_name": r["full_name"],
                    "declaration": _declaration_out(r),
                    "determination": _determination_out(r),
                }
                for r in pre["persons"]
            ],
            "basis": await _basis_ready(s),
        }


@router.post("/acceptance/decisions", status_code=201)
async def decide_acceptance(
    tenant_id: uuid.UUID,
    payload: DecisionIn,
    principal: SignedIn,
    factory: Factory,
    settings: AppSettings,
) -> dict[str, Any]:
    _require_reviewer(principal, tenant_id)
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            pre = await _prerequisites(s, tenant_id, principal)
            basis_ready = await _basis_ready(s)
            if payload.decision == "accepted":
                if not pre["ready_to_accept"]:
                    raise ProblemHTTPException(
                        409,
                        "The client cannot be accepted yet.",
                        "acceptance_prerequisites_unmet",
                        errors=[
                            {"code": c["code"], "message": c["detail"]}
                            for c in pre["checks"]
                            if not c["met"]
                        ],
                    )
                if settings.env == Environment.PROD and not basis_ready["production_ready"]:
                    raise ProblemHTTPException(
                        409,
                        "Real clients are accepted only on approved, active policies.",
                        "acceptance_policies_not_active",
                    )
            pep_summary = [
                {
                    "party_id": str(r["id"]),
                    "declared": r["d_category"],
                    "determined": r["r_category"],
                }
                for r in pre["persons"]
            ]
            risk = pre["risk"]
            basis = {
                "decision": payload.decision,
                "checklist_id": str(pre["checklist_id"]) if pre["checklist_id"] else None,
                "risk_assessment_id": str(risk["id"]) if risk else None,
                "screening_run_id": str(pre["run_id"]) if pre["run_id"] else None,
                "checks": pre["checks"],
                "pep": pep_summary,
                "conflict_check": payload.conflict_check,
            }
            digest = hashlib.sha256(
                json.dumps(basis, sort_keys=True, default=str).encode()
            ).hexdigest()
            accepted = payload.decision == "accepted"
            row = (
                (
                    await s.execute(
                        text(
                            "INSERT INTO app.client_acceptance_decisions (tenant_id, decision, "  # noqa: S608
                            "checklist_id, risk_assessment_id, screening_run_id, conflict_check, "
                            "conflict_note, reason, pep_summary, basis_sha256, production_ready) "
                            "VALUES (:t, :d, :c, :r, :run, :cc, :cn, :why, CAST(:pep AS jsonb), "
                            f":h, :ready) RETURNING {DECISION_COLUMNS}"
                        ),
                        {
                            "t": tenant_id,
                            "d": payload.decision,
                            "c": pre["checklist_id"] if accepted else None,
                            "r": risk["id"] if accepted and risk else None,
                            "run": pre["run_id"] if accepted else None,
                            "cc": payload.conflict_check,
                            "cn": (payload.conflict_note or "").strip() or None,
                            "why": payload.reason.strip(),
                            "pep": json.dumps(pep_summary),
                            "h": digest,
                            "ready": basis_ready["production_ready"],
                        },
                    )
                )
                .mappings()
                .one()
            )
            await record(
                s,
                f"client.{payload.decision}",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="client_acceptance_decision",
                resource_id=row["id"],
                details={
                    "final_band": row["final_band"],
                    "licence_status": row["licence_status"],
                    "basis_sha256": digest,
                    "production_ready": basis_ready["production_ready"],
                },
            )
            return _decision_out(row)
    except DBAPIError as exc:
        _raise_refused(exc)

"""KYC parties and document checklist API (Phase 1 Step 1.3b, migration 0015, ADR-0021).

Client side (`tenant:manage`, `document:upload`):
* declare the parties behind the client (proprietor, partners, members, directors,
  shareholders, authorised signatories) with ownership and control;
* generate the document checklist from the KYC document pack for the client's jurisdiction
  and client type; regenerating supersedes the previous checklist and keeps progress on
  requirements that still apply;
* attach a clean, virus-scanned KYC document to a checklist item.

Reviewer side (`kyc:verify`, verified MFA session): verify or reject a submitted document, or
accept an alternative for an outstanding requirement, always with the reason recorded. The
database refuses a decision by anyone who is not a reviewer of the client, or by the person
who submitted the document (Base Standard §8.7, §9.6).

Every checklist states whether it rests on approved policy (`production_ready`); while the
pack's policies are drafts it is for development and testing only. Every change is audited.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, NoReturn

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field, field_validator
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
from azinco_api.kyc.basis import production_basis
from azinco_api.kyc.checklist import (
    ChecklistInputError,
    Party,
    build_checklist,
    client_type_for_entity,
)
from azinco_api.kyc.pack import ClientType, DeclaredRole, KycPack, KycPackError, load_pack

router = APIRouter(
    prefix="/api/v1/tenants/{tenant_id}/kyc",
    tags=["kyc"],
    dependencies=[Depends(csrf_protect)],
)

Factory = Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)]
Reader = Annotated[Principal, Depends(require_tenant_permission(Permission.TENANT_READ))]
Manager = Annotated[Principal, Depends(require_tenant_permission(Permission.TENANT_MANAGE))]
Uploader = Annotated[Principal, Depends(require_tenant_permission(Permission.DOCUMENT_UPLOAD))]
Verifier = Annotated[Principal, Depends(require_tenant_permission(Permission.KYC_VERIFY))]

PACK_VERSION = "v1"
GUARD_SQLSTATES = frozenset({"23514", "23505", "23503", "42501"})
FactValue = bool | Literal["pending"]


# ----------------------------------------------------------------------------- schemas
class PartyIn(BaseModel):
    party_kind: Literal["person", "organisation"] = "person"
    full_name: str = Field(min_length=2, max_length=200)
    roles: list[DeclaredRole] = Field(min_length=1, max_length=7)
    ownership_percent: Decimal | None = Field(default=None, ge=0, le=100, decimal_places=4)
    has_control: bool = False
    nationality: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")

    @field_validator("roles")
    @classmethod
    def _unique(cls, v: list[str]) -> list[str]:
        if len(v) != len(set(v)):
            raise ValueError("a role is listed twice")
        return sorted(v)

    @field_validator("full_name")
    @classmethod
    def _strip(cls, v: str) -> str:
        return " ".join(v.split())


class FactsIn(BaseModel):
    income_tax_registered: FactValue | None = None
    sales_tax_registered: FactValue | None = None
    firm_registered: bool | None = None


class GenerateIn(BaseModel):
    client_type: ClientType | None = None
    facts: FactsIn = Field(default_factory=FactsIn)


class AttachIn(BaseModel):
    document_id: uuid.UUID


class DecisionIn(BaseModel):
    decision: Literal["verify", "reject", "accept_alternative"]
    note: str | None = Field(default=None, max_length=1000)
    issued_on: date | None = None
    expires_on: date | None = None


# ----------------------------------------------------------------------------- helpers
def _raise_refused(exc: DBAPIError) -> NoReturn:
    """A database guard's refusal becomes a 409; anything else is a real error."""
    sqlstate = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
    if sqlstate not in GUARD_SQLSTATES:
        raise exc
    detail = str(exc.orig).splitlines()[-1][-200:]
    raise ProblemHTTPException(
        409, f"The change was refused: {detail}", "kyc_rule_refused"
    ) from exc


def _pack() -> KycPack:
    try:
        return load_pack(PACK_VERSION)
    except KycPackError as exc:  # a broken pack must stop the feature, never guess
        raise ProblemHTTPException(503, str(exc), "kyc_pack_unavailable") from exc


def _party_out(row: Any) -> dict[str, Any]:
    pct = row["ownership_percent"]
    return {
        "id": str(row["id"]),
        "party_kind": row["party_kind"],
        "full_name": row["full_name"],
        "roles": list(row["roles"]),
        "ownership_percent": None if pct is None else format(pct.normalize(), "f"),
        "has_control": row["has_control"],
        "nationality": row["nationality"],
        "updated_at": row["updated_at"].isoformat(),
    }


async def _parties(s: AsyncSession) -> list[Any]:
    rows = await s.execute(
        text(
            "SELECT id, party_kind, full_name, roles, ownership_percent, has_control, "
            "nationality, updated_at FROM app.kyc_parties WHERE removed_at IS NULL "
            "ORDER BY created_at, id"
        )
    )
    return list(rows.mappings().all())


def _check_dates(pack: KycPack, recency: str | None, payload: DecisionIn) -> None:
    """Recency rules of the pack (KYC-05), checked before a document is verified."""
    today = datetime.now(UTC).date()
    rec = pack.recency
    if payload.issued_on is not None and payload.issued_on > today:
        raise ProblemHTTPException(422, "The issue date is in the future.", "kyc_date_invalid")
    if recency == "identity":
        if payload.expires_on is None:
            raise ProblemHTTPException(
                422, "Record the identity document's expiry date.", "kyc_expiry_required"
            )
        if rec.identity_must_be_unexpired and payload.expires_on <= today:
            raise ProblemHTTPException(
                422, "The identity document has expired.", "kyc_document_expired"
            )
    elif recency in ("registry_extract", "proof_of_address"):
        if payload.issued_on is None:
            raise ProblemHTTPException(
                422, "Record the date the document was issued.", "kyc_issue_date_required"
            )
        limit = (
            rec.registry_extract_max_age_days
            if recency == "registry_extract"
            else rec.proof_of_address_max_age_days
        )
        if (today - payload.issued_on).days > limit:
            raise ProblemHTTPException(
                422,
                f"The document is older than {limit} days; ask the client for a recent one.",
                "kyc_document_too_old",
            )


ITEM_COLUMNS = (
    "i.id, i.requirement_code, i.title, i.party_id, p.full_name AS party_name, "
    "i.requirement_state, i.basis, i.recency, i.accepted_forms, i.source, i.position, i.status, "
    "i.document_id, i.submitted_by, i.submitted_at, i.decided_by, i.decided_at, "
    "i.decision_note, i.issued_on, i.expires_on"
)


def _item_out(row: Any) -> dict[str, Any]:
    def iso(v: Any) -> str | None:
        return None if v is None else v.isoformat()

    return {
        "id": str(row["id"]),
        "code": row["requirement_code"],
        "title": row["title"],
        "party": None
        if row["party_id"] is None
        else {"id": str(row["party_id"]), "full_name": row["party_name"]},
        "requirement_state": row["requirement_state"],
        "basis": row["basis"],
        "recency": row["recency"],
        "accepted_forms": list(row["accepted_forms"]),
        "source": row["source"],
        "status": row["status"],
        "document_id": None if row["document_id"] is None else str(row["document_id"]),
        "submitted_at": iso(row["submitted_at"]),
        "decided_at": iso(row["decided_at"]),
        "decision_note": row["decision_note"],
        "issued_on": iso(row["issued_on"]),
        "expires_on": iso(row["expires_on"]),
    }


async def _checklist_out(s: AsyncSession, pack: KycPack, tenant_id: uuid.UUID) -> dict[str, Any]:
    c = (
        (
            await s.execute(
                text(
                    "SELECT id, jurisdiction, client_type, pack_id, pack_version, pack_sha256, "
                    "facts, beneficial_owners, bo_rule, escalations, production_ready, "
                    "generated_at FROM app.kyc_checklists WHERE status = 'open'"
                )
            )
        )
        .mappings()
        .first()
    )
    basis = await production_basis(s, pack)
    if c is None:
        return {"checklist": None, "policy_basis": basis}
    items = (
        (
            await s.execute(
                text(
                    f"SELECT {ITEM_COLUMNS} FROM app.kyc_checklist_items i "  # noqa: S608
                    "LEFT JOIN app.kyc_parties p ON p.id = i.party_id "
                    "WHERE i.checklist_id = :c ORDER BY i.position"
                ),
                {"c": c["id"]},
            )
        )
        .mappings()
        .all()
    )
    stale = await s.scalar(
        text(
            "SELECT EXISTS (SELECT 1 FROM app.kyc_parties WHERE updated_at > :g "
            "OR removed_at > :g OR created_at > :g)"
        ),
        {"g": c["generated_at"]},
    )
    outstanding = await s.scalar(text("SELECT app.kyc_outstanding_required(:t)"), {"t": tenant_id})
    counts: dict[str, int] = {}
    for it in items:
        counts[it["status"]] = counts.get(it["status"], 0) + 1
    current_pack = c["pack_sha256"] == pack.sha256
    return {
        "checklist": {
            "id": str(c["id"]),
            "jurisdiction": c["jurisdiction"],
            "client_type": c["client_type"],
            "pack": {"id": c["pack_id"], "version": c["pack_version"], "sha256": c["pack_sha256"]},
            "facts": c["facts"],
            "beneficial_owners": [str(x) for x in c["beneficial_owners"]],
            "beneficial_ownership_rule": c["bo_rule"],
            "escalations": c["escalations"],
            "generated_at": c["generated_at"].isoformat(),
            # Parties changed, or the pack file changed, since generation: generate again.
            "stale": bool(stale) or not current_pack,
            # Recorded at generation; the live answer is `policy_basis.production_ready`.
            "production_ready_at_generation": c["production_ready"],
            "summary": {
                "items": len(items),
                "by_status": counts,
                "outstanding_required": outstanding,
                "registration_pending": sum(
                    1
                    for it in items
                    if it["requirement_state"] == "registration_pending"
                    and it["status"] not in ("verified", "alternative_accepted")
                ),
                "complete": outstanding == 0 and not c["escalations"],
            },
            "items": [_item_out(it) for it in items],
        },
        "policy_basis": basis,
    }


async def _tenant_context(s: AsyncSession) -> tuple[str, Any]:
    jurisdiction = await s.scalar(text("SELECT home_jurisdiction FROM app.tenants"))
    profile = (
        (await s.execute(text("SELECT entity_type, sales_tax_registered FROM app.tenant_profiles")))
        .mappings()
        .first()
    )
    if jurisdiction is None:
        raise ProblemHTTPException(404, "Not found.", "not_found")
    return str(jurisdiction), profile


# ----------------------------------------------------------------------------- parties
@router.get("/parties")
async def list_parties(tenant_id: uuid.UUID, principal: Reader, factory: Factory) -> dict[str, Any]:
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        return {"parties": [_party_out(r) for r in await _parties(s)]}


@router.post("/parties", status_code=201)
async def add_party(
    tenant_id: uuid.UUID, payload: PartyIn, principal: Manager, factory: Factory
) -> dict[str, Any]:
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            row = (
                (
                    await s.execute(
                        text(
                            "INSERT INTO app.kyc_parties (tenant_id, party_kind, full_name, roles, "
                            "ownership_percent, has_control, nationality, created_by) VALUES "
                            "(:t, :k, :n, CAST(:r AS text[]), :o, :c, :nat, :u) RETURNING id, "
                            "party_kind, full_name, roles, ownership_percent, has_control, "
                            "nationality, updated_at"
                        ),
                        {
                            "t": tenant_id,
                            "k": payload.party_kind,
                            "n": payload.full_name,
                            "r": list(payload.roles),
                            "o": payload.ownership_percent,
                            "c": payload.has_control,
                            "nat": payload.nationality,
                            "u": principal.user_id,
                        },
                    )
                )
                .mappings()
                .one()
            )
            await record(
                s,
                "kyc.party_added",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="kyc_party",
                resource_id=row["id"],
                details={"roles": payload.roles, "party_kind": payload.party_kind},
            )
    except DBAPIError as exc:
        _raise_refused(exc)
    return _party_out(row)


@router.put("/parties/{party_id}")
async def update_party(
    tenant_id: uuid.UUID,
    party_id: uuid.UUID,
    payload: PartyIn,
    principal: Manager,
    factory: Factory,
) -> dict[str, Any]:
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            kind = await s.scalar(
                text("SELECT party_kind FROM app.kyc_parties WHERE id = :p AND removed_at IS NULL"),
                {"p": party_id},
            )
            if kind is None:
                raise ProblemHTTPException(404, "Party not found.", "not_found")
            if kind != payload.party_kind:
                raise ProblemHTTPException(
                    422,
                    "A person cannot become an organisation; remove the party and add it again.",
                    "kyc_party_kind_fixed",
                )
            row = (
                (
                    await s.execute(
                        text(
                            "UPDATE app.kyc_parties SET full_name = :n, "
                            "roles = CAST(:r AS text[]), "
                            "ownership_percent = :o, has_control = :c, nationality = :nat, "
                            "updated_at = clock_timestamp() WHERE id = :p RETURNING id, "
                            "party_kind, full_name, roles, ownership_percent, has_control, "
                            "nationality, updated_at"
                        ),
                        {
                            "p": party_id,
                            "n": payload.full_name,
                            "r": list(payload.roles),
                            "o": payload.ownership_percent,
                            "c": payload.has_control,
                            "nat": payload.nationality,
                        },
                    )
                )
                .mappings()
                .one()
            )
            await record(
                s,
                "kyc.party_updated",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="kyc_party",
                resource_id=party_id,
                details={"roles": payload.roles},
            )
    except DBAPIError as exc:
        _raise_refused(exc)
    return _party_out(row)


@router.delete("/parties/{party_id}", status_code=204)
async def remove_party(
    tenant_id: uuid.UUID, party_id: uuid.UUID, principal: Manager, factory: Factory
) -> Response:
    """Mark a party as removed (kept for the record); the checklist becomes stale."""
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        found = await s.scalar(
            text(
                "UPDATE app.kyc_parties SET removed_at = clock_timestamp(), "
                "updated_at = clock_timestamp() WHERE id = :p AND removed_at IS NULL RETURNING id"
            ),
            {"p": party_id},
        )
        if found is None:
            raise ProblemHTTPException(404, "Party not found.", "not_found")
        await record(
            s,
            "kyc.party_removed",
            actor_id=principal.user_id,
            tenant_id=tenant_id,
            resource_type="kyc_party",
            resource_id=party_id,
        )
    return Response(status_code=204)


# ----------------------------------------------------------------------------- checklist
@router.get("/checklist")
async def get_checklist(
    tenant_id: uuid.UUID, principal: Reader, factory: Factory
) -> dict[str, Any]:
    pack = _pack()
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        return await _checklist_out(s, pack, tenant_id)


@router.post("/checklist", status_code=201)
async def generate_checklist(
    tenant_id: uuid.UUID, payload: GenerateIn, principal: Manager, factory: Factory
) -> dict[str, Any]:
    """Generate the checklist; an open one is superseded and its progress carried over."""
    pack = _pack()
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            jurisdiction, profile = await _tenant_context(s)
            if jurisdiction not in pack.jurisdictions:
                raise ProblemHTTPException(
                    422,
                    f"There is no KYC document list for jurisdiction {jurisdiction} yet.",
                    "kyc_jurisdiction_unsupported",
                )
            client_type = payload.client_type or client_type_for_entity(
                profile["entity_type"] if profile else None
            )
            if client_type is None:
                raise ProblemHTTPException(
                    422,
                    "Say which client type applies (individual, sole_proprietor, partnership, "
                    "llp or private_company).",
                    "kyc_client_type_required",
                )
            facts: dict[str, FactValue] = {
                k: v for k, v in payload.facts.model_dump().items() if v is not None
            }
            if "sales_tax_registered" not in facts and profile is not None:
                facts["sales_tax_registered"] = bool(profile["sales_tax_registered"])
            rows = await _parties(s)
            parties = [
                Party(
                    id=r["id"],
                    kind=r["party_kind"],
                    full_name=r["full_name"],
                    roles=frozenset(r["roles"]),
                    ownership_percent=r["ownership_percent"],
                    has_control=r["has_control"],
                )
                for r in rows
            ]
            try:
                plan = build_checklist(pack, jurisdiction, client_type, facts, parties)
            except ChecklistInputError as exc:
                raise ProblemHTTPException(
                    422,
                    "The checklist cannot be generated yet.",
                    f"kyc_{exc.code}",
                    errors=[{"message": p} for p in exc.problems],
                ) from exc
            basis = await production_basis(s, pack)

            previous = await s.scalar(
                text(
                    "UPDATE app.kyc_checklists SET status = 'superseded' WHERE status = 'open' "
                    "RETURNING id"
                )
            )
            carried: dict[tuple[str, uuid.UUID | None], Any] = {}
            if previous is not None:
                old = await s.execute(
                    text(
                        "SELECT id, requirement_code, party_id, status, document_id, "
                        "submitted_by, submitted_at, decided_by, decided_at, decision_note, "
                        "issued_on, expires_on FROM app.kyc_checklist_items "
                        "WHERE checklist_id = :c AND status NOT IN ('missing', 'not_required')"
                    ),
                    {"c": previous},
                )
                carried = {(r["requirement_code"], r["party_id"]): r for r in old.mappings()}

            checklist_id = await s.scalar(
                text(
                    "INSERT INTO app.kyc_checklists (tenant_id, jurisdiction, client_type, "
                    "pack_id, pack_version, pack_sha256, facts, beneficial_owners, bo_rule, "
                    "escalations, production_ready) VALUES (:t, :j, :ct, :pid, :pv, :ps, "
                    "CAST(:facts AS jsonb), CAST(:bo AS uuid[]), CAST(:rule AS jsonb), "
                    "CAST(:esc AS jsonb), :ready) RETURNING id"
                ),
                {
                    "t": tenant_id,
                    "j": jurisdiction,
                    "ct": client_type,
                    "pid": pack.pack_id,
                    "pv": pack.version,
                    "ps": pack.sha256,
                    "facts": json.dumps(facts, sort_keys=True),
                    "bo": list(plan.beneficial_owners),
                    "rule": json.dumps(plan.bo_rule, sort_keys=True),
                    "esc": json.dumps(
                        [
                            {
                                "code": e.code,
                                "party_id": None if e.party_id is None else str(e.party_id),
                                "detail": e.detail,
                            }
                            for e in plan.escalations
                        ]
                    ),
                    "ready": basis["production_ready"],
                },
            )
            carried_count = 0
            for pos, item in enumerate(plan.items, start=1):
                prior = (
                    carried.get((item.code, item.party_id))
                    if item.state != "not_applicable"
                    else None
                )
                status = "not_required" if item.state == "not_applicable" else "missing"
                params: dict[str, Any] = {
                    "t": tenant_id,
                    "c": checklist_id,
                    "code": item.code,
                    "title": item.title,
                    "party": item.party_id,
                    "state": item.state,
                    "basis": item.basis,
                    "recency": item.recency,
                    "forms": list(item.accepted_forms),
                    "source": item.source,
                    "pos": pos,
                    "status": status,
                    "doc": None,
                    "sby": None,
                    "sat": None,
                    "dby": None,
                    "dat": None,
                    "note": None,
                    "iss": None,
                    "exp": None,
                    "from": None,
                }
                if prior is not None:
                    carried_count += 1
                    params.update(
                        status=prior["status"],
                        doc=prior["document_id"],
                        sby=prior["submitted_by"],
                        sat=prior["submitted_at"],
                        dby=prior["decided_by"],
                        dat=prior["decided_at"],
                        note=prior["decision_note"],
                        iss=prior["issued_on"],
                        exp=prior["expires_on"],
                        **{"from": prior["id"]},
                    )
                await s.execute(
                    text(
                        "INSERT INTO app.kyc_checklist_items (tenant_id, checklist_id, "
                        "requirement_code, title, party_id, requirement_state, basis, recency, "
                        "accepted_forms, source, position, status, document_id, submitted_by, "
                        "submitted_at, decided_by, decided_at, decision_note, issued_on, "
                        "expires_on, carried_from) VALUES (:t, :c, :code, :title, :party, "
                        ":state, :basis, :recency, :forms, :source, :pos, :status, :doc, :sby, "
                        ":sat, :dby, :dat, :note, :iss, :exp, :from)"
                    ),
                    params,
                )
            await record(
                s,
                "kyc.checklist_generated",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="kyc_checklist",
                resource_id=checklist_id,
                details={
                    "pack": pack.reference,
                    "client_type": client_type,
                    "jurisdiction": jurisdiction,
                    "items": len(plan.items),
                    "carried_over": carried_count,
                    "superseded": None if previous is None else str(previous),
                    "escalations": [e.code for e in plan.escalations],
                    "production_ready": basis["production_ready"],
                },
            )
            return await _checklist_out(s, pack, tenant_id)
    except DBAPIError as exc:
        _raise_refused(exc)


async def _open_item(s: AsyncSession, item_id: uuid.UUID) -> Any:
    row = (
        (
            await s.execute(
                text(
                    "SELECT i.id, i.status, i.recency, i.requirement_state, i.requirement_code, "
                    "c.status AS checklist_status FROM app.kyc_checklist_items i "
                    "JOIN app.kyc_checklists c ON c.id = i.checklist_id WHERE i.id = :i"
                ),
                {"i": item_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise ProblemHTTPException(404, "Checklist item not found.", "not_found")
    if row["checklist_status"] != "open":
        raise ProblemHTTPException(
            409,
            "This checklist has been replaced; use the current one.",
            "kyc_checklist_superseded",
        )
    return row


async def _one_item(s: AsyncSession, item_id: uuid.UUID) -> dict[str, Any]:
    row = (
        (
            await s.execute(
                text(
                    f"SELECT {ITEM_COLUMNS} FROM app.kyc_checklist_items i "  # noqa: S608
                    "LEFT JOIN app.kyc_parties p ON p.id = i.party_id WHERE i.id = :i"
                ),
                {"i": item_id},
            )
        )
        .mappings()
        .one()
    )
    return _item_out(row)


@router.post("/checklist/items/{item_id}/document")
async def attach_document(
    tenant_id: uuid.UUID,
    item_id: uuid.UUID,
    payload: AttachIn,
    principal: Uploader,
    factory: Factory,
) -> dict[str, Any]:
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            item = await _open_item(s, item_id)
            if item["status"] in ("verified", "alternative_accepted", "not_required"):
                raise ProblemHTTPException(
                    409, f"This item is {item['status']}; no document is needed.", "kyc_item_closed"
                )
            doc = (
                (
                    await s.execute(
                        text("SELECT status, purpose FROM app.documents WHERE id = :d"),
                        {"d": payload.document_id},
                    )
                )
                .mappings()
                .first()
            )
            if doc is None:
                raise ProblemHTTPException(404, "Document not found.", "not_found")
            if doc["status"] != "clean" or doc["purpose"] != "kyc":
                raise ProblemHTTPException(
                    422,
                    "Attach a KYC document that has passed the virus scan.",
                    "kyc_document_not_usable",
                )
            await s.execute(
                text(
                    "UPDATE app.kyc_checklist_items SET status = 'submitted', document_id = :d "
                    "WHERE id = :i"
                ),
                {"d": payload.document_id, "i": item_id},
            )
            await record(
                s,
                "kyc.document_submitted",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="kyc_checklist_item",
                resource_id=item_id,
                details={"code": item["requirement_code"], "document_id": str(payload.document_id)},
            )
            return await _one_item(s, item_id)
    except DBAPIError as exc:
        _raise_refused(exc)


@router.post("/checklist/items/{item_id}/decision")
async def decide_item(
    tenant_id: uuid.UUID,
    item_id: uuid.UUID,
    payload: DecisionIn,
    principal: Verifier,
    factory: Factory,
) -> dict[str, Any]:
    """A reviewer verifies or rejects a submitted document, or accepts an alternative."""
    pack = _pack()
    note = (payload.note or "").strip() or None
    if payload.decision != "verify" and (note is None or len(note) < 3):
        raise ProblemHTTPException(422, "Give the reason for this decision.", "kyc_reason_required")
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            item = await _open_item(s, item_id)
            if payload.decision == "verify":
                _check_dates(pack, item["recency"], payload)
                new_status = "verified"
            elif payload.decision == "reject":
                new_status = "rejected"
            else:
                new_status = "alternative_accepted"
            await s.execute(
                text(
                    "UPDATE app.kyc_checklist_items SET status = :st, decision_note = :n, "
                    "issued_on = :iss, expires_on = :exp WHERE id = :i"
                ),
                {
                    "st": new_status,
                    "n": note,
                    "iss": payload.issued_on if new_status == "verified" else None,
                    "exp": payload.expires_on if new_status == "verified" else None,
                    "i": item_id,
                },
            )
            await record(
                s,
                f"kyc.document_{new_status}",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="kyc_checklist_item",
                resource_id=item_id,
                details={"code": item["requirement_code"], "note": note},
            )
            return await _one_item(s, item_id)
    except DBAPIError as exc:
        _raise_refused(exc)

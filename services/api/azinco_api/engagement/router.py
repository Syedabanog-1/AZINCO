"""Engagements and the engagement letter (Phase 1 Step 1.4, migration 0019, ADR-0025).

Platform administrators (`platform:engagements_manage`, verified MFA session):

* `GET  /api/v1/platform/clients`: every client with its acceptance and engagement status.
* `GET  /api/v1/platform/clients/{tenant_id}/engagements`: what can be offered (services,
  delivery modes approved for the jurisdiction, payment models, funds handling), the basis
  (approved policies), and the client's engagements.
* `POST .../engagements/preview`: the letter for the given terms, nothing stored.
* `POST .../engagements`: issue the letter. A previous open offer is superseded.
* `POST .../engagements/{id}/withdraw` (an open offer) and `/terminate` (an accepted one).

The client (`/api/v1/tenants/{tenant_id}/engagement`):

* `GET` (`tenant:read`): the open offer and the engagement in force, with their letters.
* `POST /{engagement_id}/accept` (`engagement:sign`, owners): accept the letter whose SHA-256
  the client saw, with name, title and both consents. The organisation becomes active.

The API checks everything first and explains it; the database checks the hard rules again
(`app.engagement_guard()`, `app.engagement_signature_guard()`).
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, NoReturn

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from azinco_api.audit.writer import record
from azinco_api.auth.deps import (
    ProblemHTTPException,
    csrf_protect,
    get_session_factory,
    get_settings_dep,
    require_platform_permission,
    require_tenant_permission,
)
from azinco_api.auth.rbac import Permission
from azinco_api.auth.service import Principal
from azinco_api.core.config import Environment, Settings
from azinco_api.db.tenancy import tenant_session
from azinco_api.engagement.letter import (
    DELIVERY_MODES,
    MODE_TITLES,
    OFFER_VALID_DAYS,
    PAYMENT_TITLES,
    SERVICES,
    EngagementTerms,
    LetterError,
    LetterTemplate,
    LetterTemplateError,
    load_template,
    render_letter,
    sha256_text,
)
from azinco_api.policy.gate import active_policy

admin_router = APIRouter(
    prefix="/api/v1/platform/clients",
    tags=["engagements"],
    dependencies=[Depends(csrf_protect)],
)
client_router = APIRouter(
    prefix="/api/v1/tenants/{tenant_id}/engagement",
    tags=["engagements"],
    dependencies=[Depends(csrf_protect)],
)

Factory = Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)]
AppSettings = Annotated[Settings, Depends(get_settings_dep)]
Admin = Annotated[
    Principal, Depends(require_platform_permission(Permission.PLATFORM_ENGAGEMENTS_MANAGE))
]
Reader = Annotated[Principal, Depends(require_tenant_permission(Permission.TENANT_READ))]
Signer = Annotated[Principal, Depends(require_tenant_permission(Permission.ENGAGEMENT_SIGN))]

TEMPLATE_VERSION = "v1"
GUARD_SQLSTATES = frozenset({"23514", "23505", "23503", "42501"})


class Reason(BaseModel):
    reason: str = Field(min_length=10, max_length=2000)


class AcceptIn(BaseModel):
    signer_name: str = Field(min_length=2, max_length=100)
    signer_title: str = Field(min_length=2, max_length=100)
    letter_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    agree_terms: bool
    consent_ai: bool


def _raise_refused(exc: DBAPIError) -> NoReturn:
    sqlstate = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
    if sqlstate not in GUARD_SQLSTATES:
        raise exc
    detail = str(exc.orig).splitlines()[-1][-240:]
    status = 403 if sqlstate == "42501" else 409
    raise ProblemHTTPException(
        status, f"The change was refused: {detail}", "engagement_rule_refused"
    ) from exc


def _hash(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode()).hexdigest()


def _template() -> LetterTemplate:
    try:
        return load_template(TEMPLATE_VERSION)
    except LetterTemplateError as exc:
        raise ProblemHTTPException(503, str(exc), "letter_template_unavailable") from exc


# ----------------------------------------------------------------------------- basis
async def _policy_content(s: AsyncSession, code: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """The ACTIVE version of `code`; else, for a platform officer, the latest draft (testing)."""
    active = await active_policy(s, code)
    if active is not None:
        return active.content, {"code": code, "version": active.version, "status": "active"}
    row = (
        (
            await s.execute(
                text(
                    "SELECT v.version, v.status, v.content FROM app.policy_versions v "
                    "JOIN app.policies p ON p.id = v.policy_id WHERE p.code = :c "
                    "ORDER BY v.version DESC LIMIT 1"
                ),
                {"c": code},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        return {}, {"code": code, "version": None, "status": "missing"}
    return dict(row["content"]), {"code": code, "version": row["version"], "status": row["status"]}


async def _availability(
    s: AsyncSession, template: LetterTemplate, jurisdiction: str, decision: Any
) -> dict[str, Any]:
    """Delivery modes for the jurisdiction (DEL-02, filing switch) and the approval basis."""
    j = (
        (
            await s.execute(
                text(
                    "SELECT code, name, filing_enabled, option_b_enabled FROM app.jurisdictions "
                    "WHERE code = :c"
                ),
                {"c": jurisdiction},
            )
        )
        .mappings()
        .first()
    )
    del02, del02_ref = await _policy_content(s, "DEL-02")
    launch = del02.get("launch", {}) if isinstance(del02.get("launch"), dict) else {}
    approved = {f"mode_{str(m).lower()}" for m in launch.get(jurisdiction, [])}
    modes = []
    for code in DELIVERY_MODES:
        reason = None
        if j is None:
            reason = f"Jurisdiction {jurisdiction} is not set up on the platform."
        elif code == "mode_a" and not j["filing_enabled"]:
            reason = "Filing is disabled until licensing and legal authority are recorded."
        elif code not in approved:
            reason = f"Not in the approved launch modes for {jurisdiction} (DEL-02)."
        modes.append(
            {
                "code": code,
                "title": MODE_TITLES[code],
                "available": reason is None,
                "reason": reason,
            }
        )
    eng01 = await active_policy(s, "ENG-01")
    named = (eng01.content.get("letter_template") if eng01 else None) or {}
    template_ok = eng01 is not None and named == template.reference
    checks = [
        {
            "policy": "ENG-01",
            "met": template_ok,
            "detail": "active, and names this letter template's SHA-256",
        },
        {
            "policy": "DEL-02",
            "met": del02_ref["status"] == "active",
            "detail": "active: delivery modes per jurisdiction approved by counsel",
        },
        {
            "policy": "acceptance",
            "met": bool(decision is not None and decision["production_ready"]),
            "detail": "the client was accepted on approved, active policies",
        },
    ]
    return {
        "jurisdiction": None
        if j is None
        else {
            "code": j["code"],
            "name": j["name"],
            "filing_enabled": j["filing_enabled"],
            "option_b_enabled": j["option_b_enabled"],
            "letter_wording": jurisdiction in template.jurisdictions,
        },
        "delivery_modes": modes,
        "delivery_policy": del02_ref,
        "template": {**template.reference, "status": template.status, "approved": template_ok},
        "checks": checks,
        "production_ready": all(c["met"] for c in checks),
    }


def _term_problems(terms: EngagementTerms, avail: dict[str, Any]) -> list[dict[str, str]]:
    problems: list[dict[str, str]] = []
    mode = next(m for m in avail["delivery_modes"] if m["code"] == terms.delivery_mode)
    if not mode["available"]:
        problems.append({"field": "delivery_mode", "message": str(mode["reason"])})
    j = avail["jurisdiction"]
    if j is None or not j["letter_wording"]:
        problems.append(
            {
                "field": "jurisdiction",
                "message": "The letter template has no wording for this jurisdiction.",
            }
        )
    if terms.funds_handling == "segregated" and not (j and j["option_b_enabled"]):
        problems.append(
            {
                "field": "funds_handling",
                "message": "Segregated client funds (Option B) are disabled for this jurisdiction.",
            }
        )
    return problems


# ----------------------------------------------------------------------------- shared reads
ENGAGEMENT_COLUMNS = (
    "e.id, e.status, e.jurisdiction, e.services, e.period_start, e.period_end, "
    "e.delivery_mode, e.payment_model, e.funds_handling, e.fee_currency, e.terms, "
    "e.template_id, e.template_version, e.template_sha256, e.letter_sha256, e.production_ready, "
    "e.basis, e.issued_by_name, e.issued_at, e.offer_expires_at, e.accepted_at, e.ended_at, "
    "e.end_reason, e.acceptance_decision_id, g.signer_name, g.signer_title, g.signed_at, "
    "g.signature_sha256"
)


def _engagement_out(row: Any, *, staff: bool, letter: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": str(row["id"]),
        "status": row["status"],
        "jurisdiction": row["jurisdiction"],
        "services": list(row["services"]),
        "period_start": row["period_start"].isoformat(),
        "period_end": row["period_end"].isoformat(),
        "delivery_mode": row["delivery_mode"],
        "delivery_mode_title": MODE_TITLES[row["delivery_mode"]],
        "payment_model": row["payment_model"],
        "payment_model_title": PAYMENT_TITLES[row["payment_model"]],
        "funds_handling": row["funds_handling"],
        "fee_currency": row["fee_currency"],
        "terms": row["terms"],
        "template": {
            "id": row["template_id"],
            "version": row["template_version"],
            "sha256": row["template_sha256"],
        },
        "letter_sha256": row["letter_sha256"],
        "issued_at": row["issued_at"].isoformat(),
        "offer_expires_at": row["offer_expires_at"].isoformat(),
        "accepted_at": None if row["accepted_at"] is None else row["accepted_at"].isoformat(),
        "ended_at": None if row["ended_at"] is None else row["ended_at"].isoformat(),
        "signature": None
        if row["signer_name"] is None
        else {
            "signer_name": row["signer_name"],
            "signer_title": row["signer_title"],
            "signed_at": row["signed_at"].isoformat(),
            "signature_sha256": row["signature_sha256"],
        },
    }
    if staff:
        out |= {
            "production_ready": row["production_ready"],
            "basis": row["basis"],
            "issued_by_name": row["issued_by_name"],
            "end_reason": row["end_reason"],
            "acceptance_decision_id": str(row["acceptance_decision_id"]),
        }
    if letter is not None:
        out["letter_text"] = letter
    return out


async def _engagements(s: AsyncSession, where: str = "", **params: Any) -> list[Any]:
    sql = (
        f"SELECT {ENGAGEMENT_COLUMNS} FROM app.engagements e "  # noqa: S608
        "LEFT JOIN app.engagement_signatures g ON g.id = e.signature_id "
        f"{where} ORDER BY e.issued_at DESC"
    )
    return list((await s.execute(text(sql), params)).mappings().all())


async def _letter_text(s: AsyncSession, engagement_id: uuid.UUID) -> str:
    return str(
        (
            await s.execute(
                text("SELECT letter_text FROM app.engagements WHERE id = :i"),
                {"i": engagement_id},
            )
        ).scalar_one()
    )


async def _client(s: AsyncSession, tenant_id: uuid.UUID) -> Any:
    row = (
        (
            await s.execute(
                text(
                    "SELECT t.id, t.name, t.status::text AS status, t.home_jurisdiction, "
                    "t.base_currency, p.business_type, p.entity_type "
                    "FROM app.tenants t LEFT JOIN app.tenant_profiles p ON p.tenant_id = t.id "
                    "WHERE t.id = :t"
                ),
                {"t": tenant_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise ProblemHTTPException(404, "Not found.", "not_found")
    return row


async def _decision(s: AsyncSession) -> Any:
    return (
        (
            await s.execute(
                text(
                    "SELECT id, decision, decided_at, decided_by_name, final_band, "
                    "production_ready FROM app.client_acceptance_decisions "
                    "WHERE status = 'current'"
                )
            )
        )
        .mappings()
        .first()
    )


# ----------------------------------------------------------------------------- admin
_DEFAULT_TERMS = {
    "invoice_due_days": 14,
    "turnaround_days": 10,
    "response_period_days": 7,
    "revision_rounds": 1,
}


@admin_router.get("")
async def list_clients(principal: Admin, factory: Factory) -> dict[str, Any]:
    async with tenant_session(factory, None, principal.user_id) as s:
        rows = (
            (await s.execute(text("SELECT * FROM app.platform_client_overview()"))).mappings().all()
        )
    return {
        "clients": [
            {
                "tenant_id": str(r["tenant_id"]),
                "name": r["name"],
                "jurisdiction": r["jurisdiction"],
                "status": r["tenant_status"],
                "created_at": r["created_at"].isoformat(),
                "acceptance": r["acceptance"],
                "engagement": r["engagement"],
            }
            for r in rows
        ]
    }


@admin_router.get("/{tenant_id}/engagements")
async def engagement_workspace(
    tenant_id: uuid.UUID, principal: Admin, factory: Factory
) -> dict[str, Any]:
    template = _template()
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        client = await _client(s, tenant_id)
        decision = await _decision(s)
        avail = await _availability(s, template, str(client["home_jurisdiction"]), decision)
        rows = await _engagements(s)
        current = {}
        for r in rows:
            if r["status"] in ("issued", "accepted") and r["status"] not in current:
                current[r["status"]] = _engagement_out(
                    r, staff=True, letter=await _letter_text(s, r["id"])
                )
    return {
        "client": {
            "tenant_id": str(client["id"]),
            "name": client["name"],
            "status": client["status"],
            "jurisdiction": client["home_jurisdiction"],
            "base_currency": client["base_currency"],
            "business_type": client["business_type"],
            "entity_type": client["entity_type"],
        },
        "acceptance": None
        if decision is None
        else {
            "decision": decision["decision"],
            "decided_at": decision["decided_at"].isoformat(),
            "decided_by_name": decision["decided_by_name"],
            "final_band": decision["final_band"],
            "production_ready": decision["production_ready"],
        },
        "can_issue": decision is not None and decision["decision"] == "accepted",
        "options": {
            "services": [{"code": c, "title": template.services[c].title} for c in SERVICES],
            "payment_models": [{"code": k, "title": v} for k, v in PAYMENT_TITLES.items()],
            "funds_handling": [
                {"code": "ledger", "title": "Internal ledger status (Option A)", "available": True},
                {
                    "code": "segregated",
                    "title": "Segregated client-funds account (Option B)",
                    "available": bool(
                        avail["jurisdiction"] and avail["jurisdiction"]["option_b_enabled"]
                    ),
                },
            ],
            "defaults": {"fee_currency": client["base_currency"], **_DEFAULT_TERMS},
            "offer_valid_days": OFFER_VALID_DAYS,
        },
        "availability": avail,
        "offer": current.get("issued"),
        "in_force": current.get("accepted"),
        "history": [_engagement_out(r, staff=True) for r in rows],
    }


async def _prepare(
    s: AsyncSession, tenant_id: uuid.UUID, terms: EngagementTerms
) -> tuple[Any, Any, dict[str, Any], str, bool]:
    template = _template()
    client = await _client(s, tenant_id)
    decision = await _decision(s)
    if decision is None or decision["decision"] != "accepted":
        raise ProblemHTTPException(
            409,
            "An engagement letter is issued only to an accepted client (Base Standard 9.6).",
            "client_not_accepted",
        )
    jurisdiction = str(client["home_jurisdiction"])
    avail = await _availability(s, template, jurisdiction, decision)
    problems = _term_problems(terms, avail)
    if problems:
        raise ProblemHTTPException(
            422, "These terms cannot be offered.", "engagement_terms_refused", errors=problems
        )
    draft = not avail["template"]["approved"]
    try:
        letter = render_letter(
            template,
            client_name=str(client["name"]),
            jurisdiction=jurisdiction,
            terms=terms,
            letter_date=datetime.now(UTC).date(),
            draft=draft,
        )
    except LetterError as exc:
        raise ProblemHTTPException(422, str(exc), "engagement_terms_refused") from exc
    return client, decision, avail, letter, draft


@admin_router.post("/{tenant_id}/engagements/preview")
async def preview_engagement(
    tenant_id: uuid.UUID, payload: EngagementTerms, principal: Admin, factory: Factory
) -> dict[str, Any]:
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        _, _, avail, letter, draft = await _prepare(s, tenant_id, payload)
    return {
        "letter_text": letter,
        "letter_sha256": sha256_text(letter),
        "draft": draft,
        "production_ready": avail["production_ready"],
    }


@admin_router.post("/{tenant_id}/engagements", status_code=201)
async def issue_engagement(
    tenant_id: uuid.UUID,
    payload: EngagementTerms,
    principal: Admin,
    factory: Factory,
    settings: AppSettings,
) -> dict[str, Any]:
    template = _template()
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            client, decision, avail, letter, _ = await _prepare(s, tenant_id, payload)
            if settings.env == Environment.PROD and not avail["production_ready"]:
                raise ProblemHTTPException(
                    409,
                    "Real clients receive engagement letters only on approved, active policies.",
                    "engagement_policies_not_active",
                    errors=[
                        {"code": c["policy"], "message": c["detail"]}
                        for c in avail["checks"]
                        if not c["met"]
                    ],
                )
            basis = {
                "checks": avail["checks"],
                "delivery_policy": avail["delivery_policy"],
                "jurisdiction": avail["jurisdiction"],
            }
            row_id = (
                await s.execute(
                    text(
                        "INSERT INTO app.engagements (tenant_id, jurisdiction, "
                        "acceptance_decision_id, services, period_start, period_end, "
                        "delivery_mode, payment_model, funds_handling, fee_currency, terms, "
                        "template_id, template_version, template_sha256, letter_text, "
                        "letter_sha256, production_ready, basis) VALUES (:t, :j, :d, "
                        "CAST(:sv AS text[]), :ps, :pe, :dm, :pm, :fh, :cur, "
                        "CAST(:terms AS jsonb), :tid, :tv, :ts, :lt, :lh, :ready, "
                        "CAST(:basis AS jsonb)) RETURNING id"
                    ),
                    {
                        "t": tenant_id,
                        "j": client["home_jurisdiction"],
                        "d": decision["id"],
                        "sv": payload.services,
                        "ps": payload.period_start,
                        "pe": payload.period_end,
                        "dm": payload.delivery_mode,
                        "pm": payload.payment_model,
                        "fh": payload.funds_handling,
                        "cur": payload.fee_currency,
                        "terms": json.dumps(payload.stored(), sort_keys=True),
                        "tid": template.template_id,
                        "tv": template.version,
                        "ts": template.sha256,
                        "lt": letter,
                        "lh": sha256_text(letter),
                        "ready": avail["production_ready"],
                        "basis": json.dumps(basis, sort_keys=True, default=str),
                    },
                )
            ).scalar_one()
            await record(
                s,
                "engagement.issued",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="engagement",
                resource_id=row_id,
                details={
                    "delivery_mode": payload.delivery_mode,
                    "payment_model": payload.payment_model,
                    "funds_handling": payload.funds_handling,
                    "letter_sha256": sha256_text(letter),
                    "template_sha256": template.sha256,
                    "production_ready": avail["production_ready"],
                },
            )
            row = (await _engagements(s, "WHERE e.id = :i", i=row_id))[0]
            return _engagement_out(row, staff=True, letter=letter)
    except DBAPIError as exc:
        _raise_refused(exc)


async def _end(
    tenant_id: uuid.UUID,
    engagement_id: uuid.UUID,
    payload: Reason,
    principal: Principal,
    factory: async_sessionmaker[AsyncSession],
    *,
    from_status: str,
    to_status: str,
) -> dict[str, Any]:
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            found = (
                await s.execute(
                    text("SELECT status FROM app.engagements WHERE id = :i FOR UPDATE"),
                    {"i": engagement_id},
                )
            ).scalar()
            if found is None:
                raise ProblemHTTPException(404, "Not found.", "not_found")
            if found != from_status:
                raise ProblemHTTPException(
                    409, f"Only an engagement that is {from_status} can be {to_status}.", "state"
                )
            await s.execute(
                text("UPDATE app.engagements SET status = :st, end_reason = :r WHERE id = :i"),
                {"st": to_status, "r": payload.reason.strip(), "i": engagement_id},
            )
            await record(
                s,
                f"engagement.{to_status}",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="engagement",
                resource_id=engagement_id,
                details={"reason": payload.reason.strip()},
            )
            row = (await _engagements(s, "WHERE e.id = :i", i=engagement_id))[0]
            return _engagement_out(row, staff=True)
    except DBAPIError as exc:
        _raise_refused(exc)


@admin_router.post("/{tenant_id}/engagements/{engagement_id}/withdraw")
async def withdraw_engagement(
    tenant_id: uuid.UUID,
    engagement_id: uuid.UUID,
    payload: Reason,
    principal: Admin,
    factory: Factory,
) -> dict[str, Any]:
    return await _end(
        tenant_id,
        engagement_id,
        payload,
        principal,
        factory,
        from_status="issued",
        to_status="withdrawn",
    )


@admin_router.post("/{tenant_id}/engagements/{engagement_id}/terminate")
async def terminate_engagement(
    tenant_id: uuid.UUID,
    engagement_id: uuid.UUID,
    payload: Reason,
    principal: Admin,
    factory: Factory,
) -> dict[str, Any]:
    return await _end(
        tenant_id,
        engagement_id,
        payload,
        principal,
        factory,
        from_status="accepted",
        to_status="terminated",
    )


# ----------------------------------------------------------------------------- client
@client_router.get("")
async def client_engagement(
    tenant_id: uuid.UUID, principal: Reader, factory: Factory
) -> dict[str, Any]:
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        rows = await _engagements(s, "WHERE e.status IN ('issued', 'accepted')")
        out: dict[str, Any] = {"offer": None, "in_force": None}
        now = datetime.now(UTC)
        for r in rows:
            key = "offer" if r["status"] == "issued" else "in_force"
            item = _engagement_out(r, staff=False, letter=await _letter_text(s, r["id"]))
            if key == "offer":
                item["expired"] = r["offer_expires_at"] <= now
            out[key] = item
        decision = await _decision(s)
    out["acceptance"] = (
        "pending"
        if decision is None
        else ("accepted" if decision["decision"] == "accepted" else "not_accepted")
    )
    return out


@client_router.post("/{engagement_id}/accept")
async def accept_engagement(
    tenant_id: uuid.UUID,
    engagement_id: uuid.UUID,
    payload: AcceptIn,
    request: Request,
    principal: Signer,
    factory: Factory,
) -> dict[str, Any]:
    if not (payload.agree_terms and payload.consent_ai):
        raise ProblemHTTPException(
            400,
            "Confirm that you agree to the terms and consent to AI processing.",
            "consent_required",
        )
    ip = request.client.host if request.client else "unknown"
    agent = request.headers.get("user-agent", "unknown")
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            offer = (
                (
                    await s.execute(
                        text(
                            "SELECT status, letter_sha256, offer_expires_at FROM app.engagements "
                            "WHERE id = :i"
                        ),
                        {"i": engagement_id},
                    )
                )
                .mappings()
                .first()
            )
            if offer is None:
                raise ProblemHTTPException(404, "Not found.", "not_found")
            was_onboarding = (
                await s.execute(
                    text("SELECT status::text FROM app.tenants WHERE id = :t"), {"t": tenant_id}
                )
            ).scalar() == "onboarding"
            if offer["status"] != "issued":
                raise ProblemHTTPException(
                    409, "This letter is not open for acceptance.", "engagement_not_open"
                )
            if offer["offer_expires_at"] <= datetime.now(UTC):
                raise ProblemHTTPException(
                    409, "This letter has expired; ask AZINCO for a new one.", "engagement_expired"
                )
            if offer["letter_sha256"] != payload.letter_sha256:
                raise ProblemHTTPException(
                    409,
                    "The letter changed since you opened it. Read the current letter again.",
                    "letter_changed",
                )
            sig_id = (
                await s.execute(
                    text(
                        "INSERT INTO app.engagement_signatures (tenant_id, engagement_id, "
                        "signer_name, signer_title, letter_sha256, consent_terms, consent_ai, "
                        "ip_hash, user_agent_hash) VALUES (:t, :e, :n, :ti, :h, true, true, "
                        ":ip, :ua) RETURNING id"
                    ),
                    {
                        "t": tenant_id,
                        "e": engagement_id,
                        "n": payload.signer_name.strip(),
                        "ti": payload.signer_title.strip(),
                        "h": payload.letter_sha256,
                        "ip": _hash(ip),
                        "ua": _hash(agent),
                    },
                )
            ).scalar_one()
            await record(
                s,
                "engagement.accepted",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="engagement",
                resource_id=engagement_id,
                details={
                    "signature_id": str(sig_id),
                    "letter_sha256": payload.letter_sha256,
                    "signer_title": payload.signer_title.strip(),
                },
            )
            if was_onboarding:
                await record(
                    s,
                    "tenant.activated",
                    actor_id=principal.user_id,
                    tenant_id=tenant_id,
                    resource_type="tenant",
                    resource_id=tenant_id,
                    details={"by": "engagement_accepted"},
                )
            row = (await _engagements(s, "WHERE e.id = :i", i=engagement_id))[0]
            return _engagement_out(row, staff=False)
    except DBAPIError as exc:
        _raise_refused(exc)

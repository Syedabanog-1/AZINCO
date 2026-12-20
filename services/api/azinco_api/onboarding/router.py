"""Onboarding API routes: organisation registration, business profile, chart of accounts, entity.

The engagement letter is no longer signed here: since Step 1.4 (ADR-0025) a platform
administrator issues it after the client is accepted (Base Standard §9.6, §9.1), and the client
accepts it at `/api/v1/tenants/{tenant_id}/engagement`. Letters signed under the earlier flow stay
in `app.agreements` as history; they do not count as an engagement.
"""

from __future__ import annotations

import json
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from azinco_api.audit.writer import record
from azinco_api.auth.deps import (
    ProblemHTTPException,
    csrf_protect,
    get_session_factory,
    require_principal,
)
from azinco_api.auth.rbac import Permission, tenant_permissions
from azinco_api.auth.service import Principal
from azinco_api.db.tenancy import tenant_session
from azinco_api.ledger.client import (
    LedgerClient,
    LedgerRejectedError,
    LedgerUnavailableError,
)
from azinco_api.onboarding.coa import (
    CoaOnboardingError,
    load_master_template,
    parse_client_mapping_csv,
    select_for_profile,
)
from azinco_common.coa import CoaTemplateError

router = APIRouter(
    prefix="/api/v1/onboarding", tags=["onboarding"], dependencies=[Depends(csrf_protect)]
)


# ----------------------------------------------------------------------------- schemas
class StartOnboardingRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    home_jurisdiction: str = Field(pattern=r"^[A-Z]{2}$")
    base_currency: str = Field(pattern=r"^[A-Z]{3}$")


class ProfileRequest(BaseModel):
    tenant_id: uuid.UUID
    business_type: str = Field(pattern=r"^(shop|mall|factory|corporate|services|other)$")
    entity_type: str = Field(
        pattern=r"^(sole_proprietorship|partnership|private_limited|llc|other)$"
    )
    tax_id: str | None = Field(default=None, max_length=64)
    registration_number: str | None = Field(default=None, max_length=64)
    industry_activities: str | None = Field(default=None, max_length=255)
    fiscal_year_end_month: int = Field(ge=1, le=12, default=6)
    inventory_method: str = Field(
        pattern=r"^(fifo|weighted_average|periodic|none)$", default="none"
    )
    sales_tax_registered: bool = False


class SelectCoaRequest(BaseModel):
    tenant_id: uuid.UUID
    template_version: str = Field(default="v1", pattern=r"^v[1-9][0-9]{0,2}$")
    include_codes: list[Annotated[str, Field(pattern=r"^[1-8][0-9]{4}$")]] = Field(
        default_factory=list, max_length=300
    )


class EntitySetupRequest(BaseModel):
    """The client's legal entity. Omitted fields come from the organisation record."""

    tenant_id: uuid.UUID
    legal_name: str | None = Field(default=None, min_length=2, max_length=200)
    jurisdiction: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    functional_currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")


class EntityAccountsRequest(BaseModel):
    tenant_id: uuid.UUID


class ClientMappingUploadRequest(BaseModel):
    tenant_id: uuid.UUID
    csv_content: str = Field(min_length=1, max_length=1_000_000)


# ----------------------------------------------------------------------------- helpers
def _require(principal: Principal, tenant_id: uuid.UUID, permission: Permission) -> None:
    """The caller must hold `permission` in `tenant_id` (RLS alone trusts the given tenant id).

    404 rather than 403, so another organisation's existence is not confirmed.
    """
    if permission not in tenant_permissions(principal.roles_in(tenant_id)):
        raise ProblemHTTPException(404, "Not found.", "not_found")


def get_ledger_client(request: Request) -> LedgerClient:
    client: LedgerClient = request.app.state.ledger_client
    return client


# ----------------------------------------------------------------------------- endpoints
@router.get("/status")
async def get_onboarding_status(
    principal: Annotated[Principal, Depends(require_principal)],
    factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
) -> dict[str, Any]:
    """Returns onboarding progress and active stage for the authenticated client."""
    # Find any tenant where user has membership
    tenant_ids = [m.tenant_id for m in principal.memberships]
    if not tenant_ids:
        return {"has_tenant": False, "stage": "needs_tenant", "tenant": None}

    tenant_id = tenant_ids[0]
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        t_row = (
            (
                await s.execute(
                    text(
                        "SELECT id, name, status, home_jurisdiction, base_currency, funds_handling "
                        "FROM app.tenants WHERE id = :tid"
                    ),
                    {"tid": tenant_id},
                )
            )
            .mappings()
            .first()
        )

        if not t_row:
            return {"has_tenant": False, "stage": "needs_tenant", "tenant": None}

        profile_row = (
            (
                await s.execute(
                    text("SELECT * FROM app.tenant_profiles WHERE tenant_id = :tid"),
                    {"tid": tenant_id},
                )
            )
            .mappings()
            .first()
        )

        accepted = bool(
            (
                await s.execute(
                    text("SELECT app.client_accepted(:tid)"),
                    {"tid": tenant_id},
                )
            ).scalar()
        )
        engagement_row = (
            (
                await s.execute(
                    text(
                        "SELECT e.id, e.accepted_at, e.letter_sha256, g.signer_name "
                        "FROM app.engagements e "
                        "JOIN app.engagement_signatures g ON g.id = e.signature_id "
                        "WHERE e.status = 'accepted'"
                    )
                )
            )
            .mappings()
            .first()
        )

    # Base Standard order: profile -> KYC and acceptance (§9.6) -> engagement letter (§9.1).
    status_val = str(t_row["status"])
    if profile_row is None:
        stage = "profile"
    elif not accepted:
        stage = "kyc"
    elif engagement_row is None:
        stage = "engagement"
    else:
        stage = "completed"

    return {
        "has_tenant": True,
        "stage": stage,
        "tenant": {
            "id": str(t_row["id"]),
            "name": t_row["name"],
            "status": status_val,
            "home_jurisdiction": t_row["home_jurisdiction"],
            "base_currency": t_row["base_currency"],
        },
        "profile": dict(profile_row) if profile_row else None,
        "engagement": {
            "id": str(engagement_row["id"]),
            "accepted_at": engagement_row["accepted_at"].isoformat(),
            "signer_name": engagement_row["signer_name"],
            "letter_sha256": engagement_row["letter_sha256"],
        }
        if engagement_row
        else None,
    }


@router.post("/start")
async def start_onboarding(
    payload: StartOnboardingRequest,
    principal: Annotated[Principal, Depends(require_principal)],
    factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
) -> dict[str, Any]:
    """Registers a new tenant in onboarding status and grants client_owner role to the caller."""
    new_tenant_id = uuid.uuid4()
    async with tenant_session(factory, new_tenant_id, principal.user_id) as s:
        await s.execute(
            text(
                "INSERT INTO app.tenants "
                "(id, name, status, home_jurisdiction, base_currency, funds_handling) "
                "VALUES (:id, :name, 'onboarding', :jur, :curr, 'ledger')"
            ),
            {
                "id": new_tenant_id,
                "name": payload.name.strip(),
                "jur": payload.home_jurisdiction,
                "curr": payload.base_currency,
            },
        )
        await s.execute(
            text(
                "INSERT INTO app.tenant_memberships (tenant_id, user_id, role, granted_by) "
                "VALUES (:tid, :uid, 'client_owner', :uid)"
            ),
            {"tid": new_tenant_id, "uid": principal.user_id},
        )
        await record(
            s,
            "tenant.created",
            actor_id=principal.user_id,
            tenant_id=new_tenant_id,
            resource_type="tenant",
            resource_id=new_tenant_id,
            details={"name": payload.name, "jurisdiction": payload.home_jurisdiction},
        )

    return {
        "success": True,
        "tenant_id": str(new_tenant_id),
        "name": payload.name,
        "next_stage": "profile",
    }


@router.post("/profile")
async def save_profile(
    payload: ProfileRequest,
    principal: Annotated[Principal, Depends(require_principal)],
    factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
) -> dict[str, Any]:
    """Saves tenant business profile and accounting policy settings."""
    _require(principal, payload.tenant_id, Permission.TENANT_MANAGE)
    async with tenant_session(factory, payload.tenant_id, principal.user_id) as s:
        await s.execute(
            text(
                """
                INSERT INTO app.tenant_profiles (
                    tenant_id, business_type, entity_type, tax_id, registration_number,
                    industry_activities, fiscal_year_end_month, inventory_method, delivery_mode,
                    sales_tax_registered
                ) VALUES (
                    :tid, :btype, :etype, :tax_id, :reg_no,
                    :activities, :fmonth, :inv_method, 'mode_b', :st_reg
                )
                ON CONFLICT (tenant_id) DO UPDATE SET
                    business_type = EXCLUDED.business_type,
                    entity_type = EXCLUDED.entity_type,
                    tax_id = EXCLUDED.tax_id,
                    registration_number = EXCLUDED.registration_number,
                    industry_activities = EXCLUDED.industry_activities,
                    fiscal_year_end_month = EXCLUDED.fiscal_year_end_month,
                    inventory_method = EXCLUDED.inventory_method,
                    sales_tax_registered = EXCLUDED.sales_tax_registered,
                    updated_at = now()
                """
            ),
            {
                "tid": payload.tenant_id,
                "btype": payload.business_type,
                "etype": payload.entity_type,
                "tax_id": payload.tax_id,
                "reg_no": payload.registration_number,
                "activities": payload.industry_activities,
                "fmonth": payload.fiscal_year_end_month,
                "inv_method": payload.inventory_method,
                "st_reg": payload.sales_tax_registered,
            },
        )
        await record(
            s,
            "tenant.profile_updated",
            actor_id=principal.user_id,
            tenant_id=payload.tenant_id,
            resource_type="tenant_profile",
            resource_id=payload.tenant_id,
            details={"business_type": payload.business_type, "entity_type": payload.entity_type},
        )

    return {"success": True, "next_stage": "kyc"}


@router.post("/coa/select")
async def select_coa_accounts(
    payload: SelectCoaRequest,
    principal: Annotated[Principal, Depends(require_principal)],
    factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
) -> dict[str, Any]:
    """Select master chart-of-accounts codes from the saved profile and store the selection.

    Core + the accounts the template's rules require for the entity type, business type and
    sales-tax registration + `include_codes` (Step 1.7, ADR-0017). Ledger accounts are created
    from the selection when the client's entity is set up, in its functional currency.
    """
    _require(principal, payload.tenant_id, Permission.TENANT_MANAGE)
    try:
        template = load_master_template(payload.template_version)
    except CoaOnboardingError as exc:
        raise ProblemHTTPException(422, str(exc), "invalid_coa_template") from exc

    async with tenant_session(factory, payload.tenant_id, principal.user_id) as s:
        profile = (
            (
                await s.execute(
                    text(
                        "SELECT business_type, entity_type, sales_tax_registered "
                        "FROM app.tenant_profiles WHERE tenant_id = :tid"
                    ),
                    {"tid": payload.tenant_id},
                )
            )
            .mappings()
            .first()
        )
        if profile is None:
            raise ProblemHTTPException(
                409, "Complete the business profile before selecting accounts.", "profile_required"
            )
        try:
            selection = select_for_profile(
                template,
                entity_type=str(profile["entity_type"]),
                business_type=str(profile["business_type"]),
                sales_tax_registered=bool(profile["sales_tax_registered"]),
                include=payload.include_codes,
            )
        except CoaOnboardingError as exc:
            raise ProblemHTTPException(422, str(exc), "invalid_coa_selection") from exc

        codes = [a.code for a in selection.accounts]
        await s.execute(
            text(
                """
                INSERT INTO app.tenant_coa_selections (
                    tenant_id, template_id, template_version, selected_codes
                ) VALUES (:tid, :tpl_id, :tpl_ver, CAST(:codes AS jsonb))
                ON CONFLICT (tenant_id) DO UPDATE SET
                    template_id = EXCLUDED.template_id,
                    template_version = EXCLUDED.template_version,
                    selected_codes = EXCLUDED.selected_codes,
                    updated_at = now()
                """
            ),
            {
                "tid": payload.tenant_id,
                "tpl_id": template.template_id,
                "tpl_ver": template.version,
                "codes": json.dumps(codes),
            },
        )
        await record(
            s,
            "tenant.coa_selected",
            actor_id=principal.user_id,
            tenant_id=payload.tenant_id,
            resource_type="tenant_coa_selection",
            resource_id=payload.tenant_id,
            details={
                "template_id": template.template_id,
                "template_version": template.version,
                "account_count": len(codes),
                "included_codes": sorted(set(payload.include_codes)),
            },
        )

    return {
        "template_id": template.template_id,
        "template_version": template.version,
        "account_count": len(codes),
        "notes": list(selection.notes),
        "accounts": [
            {
                "code": a.code,
                "name": a.name,
                "ledger_class": a.ledger_class,
                "normal_side": a.normal_side,
                "core": a.core,
                "is_suspense": a.is_suspense,
            }
            for a in selection.accounts
        ],
    }


@router.post("/client-mapping")
async def upload_client_mapping(
    payload: ClientMappingUploadRequest,
    principal: Annotated[Principal, Depends(require_principal)],
    factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
) -> dict[str, Any]:
    """Validate and store the client's GL -> master GL mapping (BS §6.9, Step 1.7).

    Checked against the template version of the tenant's stored selection, so the mapping and the
    selected accounts always come from the same chart. An upload replaces the previous mapping.
    """
    _require(principal, payload.tenant_id, Permission.TENANT_MANAGE)
    async with tenant_session(factory, payload.tenant_id, principal.user_id) as s:
        sel = (
            (
                await s.execute(
                    text(
                        "SELECT template_version, selected_codes "
                        "FROM app.tenant_coa_selections WHERE tenant_id = :tid"
                    ),
                    {"tid": payload.tenant_id},
                )
            )
            .mappings()
            .first()
        )
        if sel is None:
            raise ProblemHTTPException(
                409, "Select the chart of accounts before uploading a mapping.", "coa_required"
            )
        try:
            template = load_master_template(str(sel["template_version"]))
            entries = parse_client_mapping_csv(
                payload.csv_content, template, list(sel["selected_codes"])
            )
        except CoaOnboardingError as exc:
            raise ProblemHTTPException(422, str(exc), "invalid_client_mapping") from exc

        await s.execute(
            text("DELETE FROM app.client_coa_mappings WHERE tenant_id = :tid"),
            {"tid": payload.tenant_id},
        )
        await s.execute(
            text(
                """
                INSERT INTO app.client_coa_mappings (
                    tenant_id, client_gl_code, client_account_name,
                    master_gl_code, template_version, created_by
                ) VALUES (:tid, :ccode, :cname, :mcode, :tpl_ver, :uid)
                """
            ),
            [
                {
                    "tid": payload.tenant_id,
                    "ccode": e.client_gl_code,
                    "cname": e.client_account_name,
                    "mcode": e.master_gl_code,
                    "tpl_ver": template.version,
                    "uid": principal.user_id,
                }
                for e in entries
            ],
        )
        await record(
            s,
            "tenant.client_mapping_uploaded",
            actor_id=principal.user_id,
            tenant_id=payload.tenant_id,
            resource_type="client_coa_mapping",
            resource_id=payload.tenant_id,
            details={"template_version": template.version, "mapping_count": len(entries)},
        )

    return {
        "template_version": template.version,
        "mapping_count": len(entries),
        "mappings": [
            {
                "client_gl_code": e.client_gl_code,
                "client_account_name": e.client_account_name,
                "master_gl_code": e.master_gl_code,
                "master_account_name": e.master_account_name,
                "ledger_class": e.ledger_class,
            }
            for e in entries
        ],
    }


@router.get("/client-mapping")
async def get_client_mapping(
    tenant_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_principal)],
    factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
) -> dict[str, Any]:
    """The stored client GL -> master GL mapping."""
    _require(principal, tenant_id, Permission.TENANT_READ)
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        rows = (
            (
                await s.execute(
                    text(
                        "SELECT client_gl_code, client_account_name, master_gl_code, "
                        "template_version, created_at FROM app.client_coa_mappings "
                        "WHERE tenant_id = :tid ORDER BY client_gl_code"
                    ),
                    {"tid": tenant_id},
                )
            )
            .mappings()
            .all()
        )
    return {
        "tenant_id": str(tenant_id),
        "mapping_count": len(rows),
        "mappings": [
            {
                "client_gl_code": r["client_gl_code"],
                "client_account_name": r["client_account_name"],
                "master_gl_code": r["master_gl_code"],
                "template_version": r["template_version"],
                "created_at": r["created_at"].isoformat(),
            }
            for r in rows
        ],
    }


# ----------------------------------------------------------------------------- legal entity
async def _selected_accounts(s: AsyncSession, tenant_id: uuid.UUID) -> list[dict[str, object]]:
    """Ledger-account bodies for the tenant's stored chart selection (ADR-0017).

    The stored codes are checked again against the template they came from, so a template that
    has since failed validation or lost its approval is never applied to the books.
    """
    sel = (
        (
            await s.execute(
                text(
                    "SELECT template_version, selected_codes "
                    "FROM app.tenant_coa_selections WHERE tenant_id = :tid"
                ),
                {"tid": tenant_id},
            )
        )
        .mappings()
        .first()
    )
    if sel is None:
        raise ProblemHTTPException(
            409, "Select the chart of accounts before setting up the entity.", "coa_required"
        )
    try:
        template = load_master_template(str(sel["template_version"]))
        accounts = template.select(core=False, include=[str(c) for c in sel["selected_codes"]])
    except (CoaOnboardingError, CoaTemplateError) as exc:
        raise ProblemHTTPException(422, str(exc), "invalid_coa_selection") from exc
    # Accounts carry no currency of their own: they post in the entity's functional currency.
    return [
        {
            "code": a.code,
            "name": a.name,
            "account_class": a.ledger_class,
            "is_suspense": a.is_suspense,
            "currency": None,
        }
        for a in accounts
        if a.ledger_class is not None
    ]


async def _entity(s: AsyncSession, tenant_id: uuid.UUID) -> dict[str, Any] | None:
    row = (
        (
            await s.execute(
                text(
                    "SELECT id, legal_name, jurisdiction, functional_currency, created_at "
                    "FROM app.entities WHERE tenant_id = :tid ORDER BY created_at LIMIT 1"
                ),
                {"tid": tenant_id},
            )
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


async def _sync_ledger_accounts(
    ledger: LedgerClient,
    principal: Principal,
    tenant_id: uuid.UUID,
    entity_id: uuid.UUID,
    accounts: list[dict[str, object]],
) -> dict[str, Any]:
    try:
        result = await ledger.sync_accounts(
            tenant_id=tenant_id,
            actor_id=principal.user_id,
            entity_id=entity_id,
            accounts=accounts,
        )
    except LedgerRejectedError as exc:
        raise ProblemHTTPException(422, str(exc), exc.code) from exc
    except LedgerUnavailableError as exc:
        raise ProblemHTTPException(
            503,
            "The ledger service is not available, so the accounts were not created. The entity "
            "is saved; retry with POST /api/v1/onboarding/entity/accounts.",
            "ledger_unavailable",
        ) from exc
    return {
        "created_count": len(result.created),
        "existing_count": len(result.existing),
        "created": list(result.created),
    }


def _entity_out(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "legal_name": row["legal_name"],
        "jurisdiction": str(row["jurisdiction"]),
        "functional_currency": str(row["functional_currency"]),
        "created_at": row["created_at"].isoformat(),
    }


@router.post("/entity", status_code=201)
async def set_up_entity(
    payload: EntitySetupRequest,
    principal: Annotated[Principal, Depends(require_principal)],
    factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
    ledger: Annotated[LedgerClient, Depends(get_ledger_client)],
) -> dict[str, Any]:
    """Create the client's legal entity and its ledger accounts from the chart selection.

    Needs a signed engagement letter (BS §9.1) and a stored chart selection (Step 1.7). One entity
    per organisation at onboarding. The entity is saved first; its accounts are then created by
    the Ledger Service in one transaction (ADR-0016). If that step fails it can be repeated with
    `POST /entity/accounts` without creating anything twice.
    """
    _require(principal, payload.tenant_id, Permission.TENANT_MANAGE)
    async with tenant_session(factory, payload.tenant_id, principal.user_id) as s:
        # Serialise set-up per organisation so two requests cannot create two entities.
        await s.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"entity-setup:{payload.tenant_id}"},
        )
        if await _entity(s, payload.tenant_id) is not None:
            raise ProblemHTTPException(
                409, "This organisation already has its entity.", "entity_exists"
            )
        tenant = (
            (
                await s.execute(
                    text(
                        "SELECT name, home_jurisdiction, base_currency "
                        "FROM app.tenants WHERE id = :tid"
                    ),
                    {"tid": payload.tenant_id},
                )
            )
            .mappings()
            .first()
        )
        if tenant is None:
            raise ProblemHTTPException(404, "Not found.", "not_found")
        in_force = (
            await s.execute(
                text("SELECT app.engagement_in_force(:tid)"), {"tid": payload.tenant_id}
            )
        ).scalar()
        if not in_force:
            raise ProblemHTTPException(
                409,
                "Accept the engagement letter before setting up the entity.",
                "engagement_required",
            )
        accounts = await _selected_accounts(s, payload.tenant_id)
        legal_name = (payload.legal_name or str(tenant["name"])).strip()
        jurisdiction = payload.jurisdiction or str(tenant["home_jurisdiction"])
        currency = payload.functional_currency or str(tenant["base_currency"])
        row = (
            (
                await s.execute(
                    text(
                        "INSERT INTO app.entities "
                        "(tenant_id, legal_name, jurisdiction, functional_currency) "
                        "VALUES (:tid, :name, :jur, :cur) "
                        "RETURNING id, legal_name, jurisdiction, functional_currency, created_at"
                    ),
                    {
                        "tid": payload.tenant_id,
                        "name": legal_name,
                        "jur": jurisdiction,
                        "cur": currency,
                    },
                )
            )
            .mappings()
            .one()
        )
        entity = dict(row)
        await record(
            s,
            "entity.created",
            actor_id=principal.user_id,
            tenant_id=payload.tenant_id,
            resource_type="entity",
            resource_id=entity["id"],
            details={
                "jurisdiction": jurisdiction,
                "functional_currency": currency,
                "account_count": len(accounts),
            },
        )
    # Committed: the Ledger Service (its own connection) can now see the entity.
    sync = await _sync_ledger_accounts(ledger, principal, payload.tenant_id, entity["id"], accounts)
    return {"entity": _entity_out(entity), "accounts": sync}


@router.post("/entity/accounts")
async def sync_entity_accounts(
    payload: EntityAccountsRequest,
    principal: Annotated[Principal, Depends(require_principal)],
    factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
    ledger: Annotated[LedgerClient, Depends(get_ledger_client)],
) -> dict[str, Any]:
    """Create any selected account the entity does not have yet (retry, or a wider selection).

    Existing accounts are kept as they are; nothing is deleted or re-classed.
    """
    _require(principal, payload.tenant_id, Permission.TENANT_MANAGE)
    async with tenant_session(factory, payload.tenant_id, principal.user_id) as s:
        entity = await _entity(s, payload.tenant_id)
        if entity is None:
            raise ProblemHTTPException(
                409, "Set up the entity first (POST /api/v1/onboarding/entity).", "entity_required"
            )
        accounts = await _selected_accounts(s, payload.tenant_id)
    sync = await _sync_ledger_accounts(ledger, principal, payload.tenant_id, entity["id"], accounts)
    return {"entity": _entity_out(entity), "accounts": sync}


@router.get("/entity")
async def get_entity(
    tenant_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_principal)],
    factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
) -> dict[str, Any]:
    """The organisation's entity and its ledger accounts (read from the ledger, RLS-scoped)."""
    _require(principal, tenant_id, Permission.TENANT_READ)
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        entity = await _entity(s, tenant_id)
        if entity is None:
            return {"entity": None, "account_count": 0, "accounts": []}
        rows = (
            (
                await s.execute(
                    text(
                        "SELECT code, name, class::text AS account_class, is_suspense, active "
                        "FROM ledger.accounts WHERE entity_id = :eid ORDER BY code"
                    ),
                    {"eid": entity["id"]},
                )
            )
            .mappings()
            .all()
        )
    return {
        "entity": _entity_out(entity),
        "account_count": len(rows),
        "accounts": [dict(r) for r in rows],
    }

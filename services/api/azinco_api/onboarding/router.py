"""Onboarding API routes: organization registration, profile, accounting policies, and e-signing."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from azinco_api.audit.writer import ActorType, record
from azinco_api.auth.deps import (
    ProblemHTTPException,
    get_session_factory,
    require_principal,
)
from azinco_api.auth.rbac import TenantRole
from azinco_api.auth.service import Principal
from azinco_api.db.tenancy import tenant_session
from azinco_api.onboarding.engagement import (
    REVIEWER_OF_RECORD,
    calculate_agreement_hash,
    generate_engagement_letter,
)

router = APIRouter(prefix="/api/v1/onboarding", tags=["onboarding"])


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


class SignAgreementRequest(BaseModel):
    tenant_id: uuid.UUID
    signer_name: str = Field(min_length=2, max_length=100)
    signer_title: str = Field(min_length=2, max_length=100)
    confirm_legal_consent: bool


# ----------------------------------------------------------------------------- helpers
def _ensure_client_owner(principal: Principal, tenant_id: uuid.UUID) -> None:
    roles = principal.roles_by_tenant.get(tenant_id, set())
    if TenantRole.CLIENT_OWNER not in roles:
        raise ProblemHTTPException(
            403, "You must be a client owner to manage onboarding for this organisation.", "forbidden"
        )


# ----------------------------------------------------------------------------- endpoints
@router.get("/status")
async def get_onboarding_status(
    principal: Annotated[Principal, Depends(require_principal)],
    factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
) -> dict[str, Any]:
    """Returns onboarding progress and active stage for the authenticated client."""
    # Find any tenant where user has membership
    tenant_ids = list(principal.roles_by_tenant.keys())
    if not tenant_ids:
        return {"has_tenant": False, "stage": "needs_tenant", "tenant": None}

    tenant_id = tenant_ids[0]
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        t_row = (
            await s.execute(
                text(
                    "SELECT id, name, status, home_jurisdiction, base_currency, funds_handling "
                    "FROM app.tenants WHERE id = :tid"
                ),
                {"tid": tenant_id},
            )
        ).mappings().first()

        if not t_row:
            return {"has_tenant": False, "stage": "needs_tenant", "tenant": None}

        profile_row = (
            await s.execute(
                text("SELECT * FROM app.tenant_profiles WHERE tenant_id = :tid"),
                {"tid": tenant_id},
            )
        ).mappings().first()

        agreement_row = (
            await s.execute(
                text(
                    "SELECT id, agreement_type, version, signer_name, signed_at, document_hash "
                    "FROM app.agreements WHERE tenant_id = :tid AND status = 'active'"
                ),
                {"tid": tenant_id},
            )
        ).mappings().first()

    status_val = str(t_row["status"])
    if status_val == "active":
        stage = "completed"
    elif profile_row is None:
        stage = "profile"
    elif agreement_row is None:
        stage = "agreement"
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
        "agreement": {
            "id": str(agreement_row["id"]),
            "signed_at": agreement_row["signed_at"].isoformat(),
            "signer_name": agreement_row["signer_name"],
            "document_hash": agreement_row["document_hash"],
        } if agreement_row else None,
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
                "INSERT INTO app.tenants (id, name, status, home_jurisdiction, base_currency, funds_handling) "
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
            resource_type="tenant",
            resource_id=new_tenant_id,
            data={"name": payload.name, "jurisdiction": payload.home_jurisdiction},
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
    _ensure_client_owner(principal, payload.tenant_id)
    async with tenant_session(factory, payload.tenant_id, principal.user_id) as s:
        await s.execute(
            text(
                """
                INSERT INTO app.tenant_profiles (
                    tenant_id, business_type, entity_type, tax_id, registration_number,
                    industry_activities, fiscal_year_end_month, inventory_method, delivery_mode
                ) VALUES (
                    :tid, :btype, :etype, :tax_id, :reg_no,
                    :activities, :fmonth, :inv_method, 'mode_b'
                )
                ON CONFLICT (tenant_id) DO UPDATE SET
                    business_type = EXCLUDED.business_type,
                    entity_type = EXCLUDED.entity_type,
                    tax_id = EXCLUDED.tax_id,
                    registration_number = EXCLUDED.registration_number,
                    industry_activities = EXCLUDED.industry_activities,
                    fiscal_year_end_month = EXCLUDED.fiscal_year_end_month,
                    inventory_method = EXCLUDED.inventory_method,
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
            },
        )
        await record(
            s,
            "tenant.profile_updated",
            actor_id=principal.user_id,
            resource_type="tenant_profile",
            resource_id=payload.tenant_id,
            data={"business_type": payload.business_type, "entity_type": payload.entity_type},
        )

    return {"success": True, "next_stage": "agreement"}


@router.get("/engagement-letter")
async def get_engagement_letter_preview(
    tenant_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_principal)],
    factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
) -> dict[str, Any]:
    """Renders the binding engagement letter tailored to the tenant's details."""
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        t_row = (
            await s.execute(
                text("SELECT name, home_jurisdiction, base_currency FROM app.tenants WHERE id = :tid"),
                {"tid": tenant_id},
            )
        ).mappings().first()
        if not t_row:
            raise HTTPException(404, "Tenant not found.")

        p_row = (
            await s.execute(
                text("SELECT business_type, entity_type FROM app.tenant_profiles WHERE tenant_id = :tid"),
                {"tid": tenant_id},
            )
        ).mappings().first()

    btype = p_row["business_type"] if p_row else "corporate"
    etype = p_row["entity_type"] if p_row else "private_limited"

    title, content = generate_engagement_letter(
        tenant_name=t_row["name"],
        home_jurisdiction=t_row["home_jurisdiction"],
        base_currency=t_row["base_currency"],
        business_type=btype,
        entity_type=etype,
    )

    return {
        "title": title,
        "content_markdown": content,
        "reviewer_of_record": REVIEWER_OF_RECORD,
        "governing_rules": [
            "AI prepares -> deterministic code calculates -> a qualified Reviewer of Record approves",
            "Mode B: Full professional human review on every financial deliverable",
            "Deliverables remain locked until final balance invoice settlement",
        ],
    }


@router.post("/sign-agreement")
async def sign_engagement_agreement(
    payload: SignAgreementRequest,
    request: Request,
    principal: Annotated[Principal, Depends(require_principal)],
    factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
) -> dict[str, Any]:
    """E-signs the engagement letter, marks tenant status active, and writes immutable audit event."""
    if not payload.confirm_legal_consent:
        raise ProblemHTTPException(400, "You must confirm legal consent to execute the agreement.", "consent_required")

    _ensure_client_owner(principal, payload.tenant_id)
    now_str = datetime.now(UTC).isoformat()
    client_ip = request.client.host if request.client else "127.0.0.1"

    async with tenant_session(factory, payload.tenant_id, principal.user_id) as s:
        t_row = (
            await s.execute(
                text("SELECT name, home_jurisdiction, base_currency FROM app.tenants WHERE id = :tid"),
                {"tid": payload.tenant_id},
            )
        ).mappings().first()
        if not t_row:
            raise HTTPException(404, "Tenant not found.")

        p_row = (
            await s.execute(
                text("SELECT business_type, entity_type FROM app.tenant_profiles WHERE tenant_id = :tid"),
                {"tid": payload.tenant_id},
            )
        ).mappings().first()

        btype = p_row["business_type"] if p_row else "corporate"
        etype = p_row["entity_type"] if p_row else "private_limited"

        title, content = generate_engagement_letter(
            tenant_name=t_row["name"],
            home_jurisdiction=t_row["home_jurisdiction"],
            base_currency=t_row["base_currency"],
            business_type=btype,
            entity_type=etype,
        )

        doc_hash = calculate_agreement_hash(
            content, payload.signer_name.strip(), payload.signer_title.strip(), now_str
        )
        agreement_id = uuid.uuid4()

        await s.execute(
            text(
                """
                INSERT INTO app.agreements (
                    id, tenant_id, agreement_type, version, title, content_html,
                    signer_user_id, signer_name, signer_title, signer_ip, document_hash, status
                ) VALUES (
                    :aid, :tid, 'engagement_letter', '1.0', :title, :content,
                    :uid, :sname, :stitle, :sip, :dhash, 'active'
                )
                """
            ),
            {
                "aid": agreement_id,
                "tid": payload.tenant_id,
                "title": title,
                "content": content,
                "uid": principal.user_id,
                "sname": payload.signer_name.strip(),
                "stitle": payload.signer_title.strip(),
                "sip": client_ip,
                "dhash": doc_hash,
            },
        )

        # Transition tenant status from onboarding to active
        await s.execute(
            text("UPDATE app.tenants SET status = 'active', updated_at = now() WHERE id = :tid"),
            {"tid": payload.tenant_id},
        )

        await record(
            s,
            "agreement.signed",
            actor_id=principal.user_id,
            resource_type="agreement",
            resource_id=agreement_id,
            data={"document_hash": doc_hash, "signer_title": payload.signer_title},
        )
        await record(
            s,
            "tenant.activated",
            actor_id=principal.user_id,
            resource_type="tenant",
            resource_id=payload.tenant_id,
        )

    return {
        "success": True,
        "status": "active",
        "agreement_id": str(agreement_id),
        "document_hash": doc_hash,
        "message": "Engagement agreement executed successfully. Your organisation is active.",
    }

"""SQLAlchemy models for schema `app` (Blueprint Part 3 §3.3 — Tenancy & IAM).

The Alembic migrations are the source of truth for the database; `alembic check` in CI
fails if these models and the migrations drift apart.
"""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import BYTEA, CITEXT, JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

SCHEMA = "app"

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_name)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(schema=SCHEMA, naming_convention=NAMING_CONVENTION)


# ----------------------------------------------------------------------------- enums
class TenantStatus(enum.StrEnum):
    ONBOARDING = "onboarding"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    OFFBOARDED = "offboarded"


class FundsHandling(enum.StrEnum):
    """BS §5.3. LEDGER (Option A) is the default; SEGREGATED (Option B) stays disabled
    in the application until the Reviewer of Record and legal counsel approve it."""

    LEDGER = "ledger"
    SEGREGATED = "segregated"


class UserType(enum.StrEnum):
    CLIENT = "client"
    STAFF = "staff"
    SYSTEM = "system"


class UserStatus(enum.StrEnum):
    PENDING_VERIFICATION = "pending_verification"
    ACTIVE = "active"
    DISABLED = "disabled"


class Locale(enum.StrEnum):
    EN = "en"
    UR = "ur"


class TenantRole(enum.StrEnum):
    """Tenant-scoped roles (Blueprint Part 1 §1.4)."""

    CLIENT_OWNER = "client_owner"
    CLIENT_STAFF = "client_staff"
    SUPPORT_OPS = "support_ops"
    REVIEWER = "reviewer"
    SECOND_REVIEWER = "second_reviewer"
    LOCAL_PARTNER = "local_partner"
    AUDITOR = "auditor"


class ApprovalSubject(enum.StrEnum):
    JOURNAL_POST = "journal_post"
    PERIOD_REOPEN = "period_reopen"


class PlatformRole(enum.StrEnum):
    PLATFORM_ADMIN = "platform_admin"
    AI_ENGINEER = "ai_engineer"
    COMPLIANCE_OFFICER = "compliance_officer"


def _pg_enum(enum_cls: type[enum.StrEnum], name: str) -> Enum:
    return Enum(
        enum_cls,
        name=name,
        schema=SCHEMA,
        values_callable=lambda e: [m.value for m in e],
        create_type=False,  # types are created explicitly by the migration
    )


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


def _updated_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


# ----------------------------------------------------------------------------- tables
class Tenant(Base):
    __tablename__ = "tenants"
    __table_args__ = (
        CheckConstraint("home_jurisdiction ~ '^[A-Z]{2}$'", name="home_jurisdiction_iso2"),
        CheckConstraint("base_currency ~ '^[A-Z]{3}$'", name="base_currency_iso4217"),
        CheckConstraint("length(btrim(name)) > 0", name="name_not_blank"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[TenantStatus] = mapped_column(
        _pg_enum(TenantStatus, "tenant_status"),
        nullable=False,
        server_default=TenantStatus.ONBOARDING.value,
    )
    home_jurisdiction: Mapped[str] = mapped_column(String(2), nullable=False)
    base_currency: Mapped[str] = mapped_column(String(3), nullable=False, server_default="PKR")
    funds_handling: Mapped[FundsHandling] = mapped_column(
        _pg_enum(FundsHandling, "funds_handling"),
        nullable=False,
        server_default=FundsHandling.LEDGER.value,
    )
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("position('@' in email) > 1", name="email_has_at"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    email: Mapped[str] = mapped_column(CITEXT, nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    password_hash: Mapped[str | None] = mapped_column(Text)  # set by auth (Step 0.7)
    user_type: Mapped[UserType] = mapped_column(_pg_enum(UserType, "user_type"), nullable=False)
    status: Mapped[UserStatus] = mapped_column(
        _pg_enum(UserStatus, "user_status"),
        nullable=False,
        server_default=UserStatus.PENDING_VERIFICATION.value,
    )
    locale: Mapped[Locale] = mapped_column(
        _pg_enum(Locale, "locale"), nullable=False, server_default=Locale.EN.value
    )
    mfa_enabled: Mapped[bool] = mapped_column(nullable=False, server_default=text("false"))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()
    # --- authentication (revision 0003)
    mfa_secret_enc: Mapped[str | None] = mapped_column(Text)
    failed_login_count: Mapped[int] = mapped_column(nullable=False, server_default=text("0"))
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TenantMembership(Base):
    __tablename__ = "tenant_memberships"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True, index=True
    )
    role: Mapped[TenantRole] = mapped_column(_pg_enum(TenantRole, "tenant_role"), primary_key=True)
    granted_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()


class PlatformRoleGrant(Base):
    __tablename__ = "platform_roles"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True
    )
    role: Mapped[PlatformRole] = mapped_column(
        _pg_enum(PlatformRole, "platform_role"), primary_key=True
    )
    granted_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    created_at: Mapped[datetime] = _created_at()


class Session(Base):
    """Server-side login session; the cookie carries a random token, the DB only its SHA-256."""

    __tablename__ = "sessions"
    __table_args__ = (CheckConstraint("octet_length(token_hash) = 32", name="token_hash_sha256"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    token_hash: Mapped[bytes] = mapped_column(BYTEA, nullable=False, unique=True)
    mfa_verified: Mapped[bool] = mapped_column(nullable=False, server_default=text("false"))
    created_at: Mapped[datetime] = _created_at()
    last_seen_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EmailVerificationToken(Base):
    __tablename__ = "email_verification_tokens"
    __table_args__ = (CheckConstraint("octet_length(token_hash) = 32", name="token_hash_sha256"),)

    token_hash: Mapped[bytes] = mapped_column(BYTEA, primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()


class Entity(Base):
    """A legal entity whose books are kept (a tenant may hold several). Migration 0005."""

    __tablename__ = "entities"
    __table_args__ = (
        CheckConstraint("length(btrim(legal_name)) > 0", name="entities_legal_name_check"),
        CheckConstraint("jurisdiction ~ '^[A-Z]{2}$'", name="entities_jurisdiction_check"),
        CheckConstraint(
            "functional_currency ~ '^[A-Z]{3}$'", name="entities_functional_currency_check"
        ),
        # Target of composite (tenant_id, entity_id) foreign keys in schema `ledger`.
        UniqueConstraint("tenant_id", "id", name="uq_entities_tenant_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    legal_name: Mapped[str] = mapped_column(Text, nullable=False)
    jurisdiction: Mapped[str] = mapped_column(CHAR(2), nullable=False)
    functional_currency: Mapped[str] = mapped_column(CHAR(3), nullable=False, server_default="PKR")
    created_at: Mapped[datetime] = _created_at()


class Approval(Base):
    """A reviewer's decision. Inserted only by the signed-in human reviewer (DB trigger checks
    role, MFA and status and snapshots name/role); immutable; consumed once by the ledger."""

    __tablename__ = "approvals"
    __table_args__ = (
        CheckConstraint(
            "licence_status IN ('verified', 'pending', 'not_recorded')",
            name="approvals_licence_status_check",
        ),
        Index("ix_approvals_subject", "tenant_id", "subject_type", "subject_id"),
        UniqueConstraint("tenant_id", "id", name="uq_approvals_tenant_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    subject_type: Mapped[ApprovalSubject] = mapped_column(
        _pg_enum(ApprovalSubject, "approval_subject"), nullable=False
    )
    subject_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    approver_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    approver_role: Mapped[TenantRole] = mapped_column(
        _pg_enum(TenantRole, "tenant_role"), nullable=False
    )
    approver_name: Mapped[str] = mapped_column(Text, nullable=False)
    licence_status: Mapped[str] = mapped_column(Text, nullable=False, server_default="not_recorded")
    # Snapshots taken by the guard trigger (migration 0011), never supplied by the caller.
    licence_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("reviewer_licences.id"))
    jurisdiction: Mapped[str | None] = mapped_column(CHAR(2))
    subject_hash: Mapped[str | None] = mapped_column(CHAR(64))
    comment: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )


class TenantProfile(Base):
    """Business entity profile and accounting policy settings (FR-ONB-01, FR-ONB-02, FR-ONB-16)."""

    __tablename__ = "tenant_profiles"
    __table_args__ = (
        CheckConstraint(
            "business_type IN ('shop', 'mall', 'factory', 'corporate', 'services', 'other')",
            name="valid_business_type",
        ),
        CheckConstraint(
            "entity_type IN "
            "('sole_proprietorship', 'partnership', 'private_limited', 'llc', 'other')",
            name="valid_entity_type",
        ),
        CheckConstraint(
            "fiscal_year_end_month BETWEEN 1 AND 12",
            name="valid_fiscal_year_month",
        ),
        CheckConstraint(
            "inventory_method IN ('fifo', 'weighted_average', 'periodic', 'none')",
            name="valid_inventory_method",
        ),
        CheckConstraint(
            "delivery_mode IN ('mode_a', 'mode_b', 'mode_c', 'mode_d')",
            name="valid_delivery_mode",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True
    )
    business_type: Mapped[str] = mapped_column(Text, nullable=False)
    entity_type: Mapped[str] = mapped_column(Text, nullable=False)
    tax_id: Mapped[str | None] = mapped_column(Text)
    registration_number: Mapped[str | None] = mapped_column(Text)
    industry_activities: Mapped[str | None] = mapped_column(Text)
    fiscal_year_end_month: Mapped[int] = mapped_column(nullable=False, server_default=text("6"))
    inventory_method: Mapped[str] = mapped_column(Text, nullable=False, server_default="none")
    delivery_mode: Mapped[str] = mapped_column(Text, nullable=False, server_default="mode_b")
    sales_tax_registered: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class Agreement(Base):
    """Signed legal engagement letters and terms (FR-ONB-08, BS §9.1)."""

    __tablename__ = "agreements"

    id: Mapped[uuid.UUID] = _uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    agreement_type: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="engagement_letter"
    )
    version: Mapped[str] = mapped_column(Text, nullable=False, server_default="1.0")
    title: Mapped[str] = mapped_column(Text, nullable=False)
    content_html: Mapped[str] = mapped_column(Text, nullable=False)
    signer_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    signer_name: Mapped[str] = mapped_column(Text, nullable=False)
    signer_title: Mapped[str] = mapped_column(Text, nullable=False)
    signer_ip: Mapped[str | None] = mapped_column(Text)
    document_hash: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="active")
    signed_at: Mapped[datetime] = _created_at()
    created_at: Mapped[datetime] = _created_at()


class TenantCoaSelection(Base):
    """Master chart-of-accounts selection derived from the client's profile."""

    __tablename__ = "tenant_coa_selections"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True
    )
    template_id: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="azinco-master-coa"
    )
    template_version: Mapped[str] = mapped_column(Text, nullable=False, server_default="v1")
    selected_codes: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class ClientCoaMapping(Base):
    """Client legacy GL code -> AZINCO master GL code mapping uploaded during onboarding."""

    __tablename__ = "client_coa_mappings"
    __table_args__ = (
        UniqueConstraint("tenant_id", "client_gl_code", name="uq_client_coa_mapping_code"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    client_gl_code: Mapped[str] = mapped_column(Text, nullable=False)
    client_account_name: Mapped[str] = mapped_column(Text, nullable=False)
    master_gl_code: Mapped[str] = mapped_column(Text, nullable=False)
    template_version: Mapped[str] = mapped_column(Text, nullable=False, server_default="v1")
    created_by: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = _created_at()


class OpeningBalanceUpload(Base):
    """A client's opening trial balance as received, and the draft journal built from it.

    Evidence for every opening journal line (`document_id`). Migration 0010: the app role may only
    update `status` and `journal_id`, and may not delete.
    """

    __tablename__ = "opening_balance_uploads"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'draft_created', 'superseded', 'ledger_failed')",
            name="status_known",
        ),
        CheckConstraint("content_sha256 ~ '^[0-9a-f]{64}$'", name="sha256_hex"),
        CheckConstraint("total_debit = total_credit", name="totals_balance"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_iso4217"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    entity_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("entities.id", ondelete="RESTRICT"), nullable=False
    )
    opening_date: Mapped[date] = mapped_column(Date, nullable=False)
    file_name: Mapped[str] = mapped_column(Text, nullable=False)
    content_sha256: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    line_count: Mapped[int] = mapped_column(Integer, nullable=False)
    total_debit: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False)
    total_credit: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False)
    currency: Mapped[str] = mapped_column(CHAR(3), nullable=False)
    template_version: Mapped[str] = mapped_column(Text, nullable=False)
    warnings: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    journal_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    created_by: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = _created_at()


class ReviewerLicence(Base):
    """A reviewer's professional licence for one jurisdiction (migration 0011, BS §8.7).

    Entered by the reviewer as `pending`; verified or revoked by a platform administrator or
    compliance officer, never by the holder. Holder, body, number and jurisdiction never change.
    """

    __tablename__ = "reviewer_licences"
    __table_args__ = (
        CheckConstraint(
            "length(btrim(professional_body)) BETWEEN 2 AND 120", name="professional_body_check"
        ),
        CheckConstraint(
            "length(btrim(licence_number)) BETWEEN 1 AND 80", name="licence_number_check"
        ),
        CheckConstraint("jurisdiction ~ '^[A-Z]{2}$'", name="jurisdiction_check"),
        CheckConstraint("length(btrim(holder_name)) > 0", name="holder_name_check"),
        CheckConstraint("status IN ('pending', 'verified', 'revoked')", name="status_check"),
        CheckConstraint(
            "valid_until IS NULL OR valid_until >= valid_from", name="reviewer_licences_validity"
        ),
        CheckConstraint(
            "verified_by IS NULL OR verified_by <> user_id",
            name="reviewer_licences_not_self_verified",
        ),
        CheckConstraint(
            "status = 'pending' OR (verified_by IS NOT NULL AND verified_at IS NOT NULL)",
            name="reviewer_licences_decision_recorded",
        ),
        UniqueConstraint(
            "user_id",
            "professional_body",
            "licence_number",
            "jurisdiction",
            name="uq_reviewer_licences_number",
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    holder_name: Mapped[str] = mapped_column(Text, nullable=False)
    professional_body: Mapped[str] = mapped_column(Text, nullable=False)
    licence_number: Mapped[str] = mapped_column(Text, nullable=False)
    jurisdiction: Mapped[str] = mapped_column(CHAR(2), nullable=False)
    valid_from: Mapped[date] = mapped_column(Date, nullable=False)
    valid_until: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    verified_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()


class ReviewQuery(Base):
    """A reviewer's question to the client or an escalation about one journal (migration 0012).

    While any query on a journal is open, the API refuses to approve it. Written text never changes.
    """

    __tablename__ = "review_queries"
    __table_args__ = (
        CheckConstraint("kind IN ('client_question', 'escalation')", name="kind_check"),
        CheckConstraint("status IN ('open', 'answered', 'resolved')", name="status_check"),
        CheckConstraint("length(btrim(message)) BETWEEN 3 AND 2000", name="message_check"),
        CheckConstraint("response IS NULL OR length(btrim(response)) > 0", name="response_check"),
        CheckConstraint(
            "status = 'open' OR (response IS NOT NULL AND responded_by IS NOT NULL "
            "AND responded_at IS NOT NULL)",
            name="review_queries_response_recorded",
        ),
        CheckConstraint(
            "kind <> 'escalation' OR responded_by IS NULL OR responded_by <> raised_by",
            name="review_queries_escalation_other_person",
        ),
        Index("ix_review_queries_journal", "tenant_id", "journal_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    journal_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="open")
    message: Mapped[str] = mapped_column(Text, nullable=False)
    raised_by: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    raised_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    response: Mapped[str | None] = mapped_column(Text)
    responded_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class JournalRevision(Base):
    """A reviewer's edit of a draft: the new draft replaces the old one (migration 0012)."""

    __tablename__ = "journal_revisions"
    __table_args__ = (
        CheckConstraint("length(btrim(reason)) BETWEEN 3 AND 500", name="reason_check"),
        CheckConstraint("journal_id <> replaces_journal_id", name="journal_revisions_distinct"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    journal_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, unique=True)
    replaces_journal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, unique=True
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    edited_by: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = _created_at()


class Document(Base):
    """A client document: upload, virus scan, duplicate link (Step 1.2, migration 0013).

    Keys are tenant-scoped (`t/{tenant_id}/...`, CHECK). A document in a final status (`clean`,
    `quarantined`, `rejected`) never changes again (trigger). The app role cannot delete.
    """

    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_documents_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "duplicate_of"],
            ["documents.tenant_id", "documents.id"],
            name="fk_documents_duplicate_same_tenant",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "purpose IN ('general', 'kyc', 'opening_balances', 'bookkeeping')", name="purpose"
        ),
        CheckConstraint(
            "status IN ('pending_upload', 'scan_failed', 'clean', 'quarantined', 'rejected')",
            name="status",
        ),
        CheckConstraint("upload_key = 't/' || tenant_id || '/incoming/' || id", name="upload_key"),
        CheckConstraint(
            "object_key = 't/' || tenant_id || '/documents/' || id", name="object_key_scoped"
        ),
        Index("ix_documents_tenant_created", "tenant_id", "created_at"),
        Index("ix_documents_tenant_sha256", "tenant_id", "sha256"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    purpose: Mapped[str] = mapped_column(Text, nullable=False, server_default="general")
    file_name: Mapped[str] = mapped_column(Text, nullable=False)
    content_type: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    declared_sha256: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    sha256: Mapped[str | None] = mapped_column(CHAR(64))
    upload_key: Mapped[str] = mapped_column(Text, nullable=False)
    object_key: Mapped[str] = mapped_column(Text, nullable=False)
    object_version: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending_upload")
    reject_reason: Mapped[str | None] = mapped_column(Text)
    scan_engine: Mapped[str | None] = mapped_column(Text)
    scan_signature: Mapped[str | None] = mapped_column(Text)
    scan_detail: Mapped[str | None] = mapped_column(Text)
    scanned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duplicate_of: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    uploaded_by: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = _created_at()
    upload_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

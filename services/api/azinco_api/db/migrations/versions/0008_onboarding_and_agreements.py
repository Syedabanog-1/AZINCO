"""Schema `app` extension for onboarding profiles and engagement agreements (Phase 1 Step 1.1).

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-28

Adds:
- `app.tenant_profiles`: entity classification, accounting policies, jurisdiction settings
  (FR-ONB-01, FR-ONB-02, FR-ONB-16).
- `app.agreements`: immutable signed engagement letters with signer details, document hash and
  audit trail (FR-ONB-08, BS §9.1).
- RLS policies enforcing strict tenant isolation for both tables.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

S = "app"
RUNTIME_ROLES = ("azinco_app", "azinco_worker", "azinco_ledger", "azinco_audit", "azinco_readonly")


def upgrade() -> None:
    # 1. tenant_profiles
    op.create_table(
        "tenant_profiles",
        sa.Column(
            "tenant_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey(f"{S}.tenants.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("business_type", sa.Text(), nullable=False),
        sa.Column("entity_type", sa.Text(), nullable=False),
        sa.Column("tax_id", sa.Text(), nullable=True),
        sa.Column("registration_number", sa.Text(), nullable=True),
        sa.Column("industry_activities", sa.Text(), nullable=True),
        sa.Column("fiscal_year_end_month", sa.Integer(), nullable=False, server_default="6"),
        sa.Column("inventory_method", sa.Text(), nullable=False, server_default="none"),
        sa.Column("delivery_mode", sa.Text(), nullable=False, server_default="mode_b"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "business_type IN ('shop', 'mall', 'factory', 'corporate', 'services', 'other')",
            name="valid_business_type",
        ),
        sa.CheckConstraint(
            "entity_type IN "
            "('sole_proprietorship', 'partnership', 'private_limited', 'llc', 'other')",
            name="valid_entity_type",
        ),
        sa.CheckConstraint(
            "fiscal_year_end_month BETWEEN 1 AND 12",
            name="valid_fiscal_year_month",
        ),
        sa.CheckConstraint(
            "inventory_method IN ('fifo', 'weighted_average', 'periodic', 'none')",
            name="valid_inventory_method",
        ),
        sa.CheckConstraint(
            "delivery_mode IN ('mode_a', 'mode_b', 'mode_c', 'mode_d')",
            name="valid_delivery_mode",
        ),
        schema=S,
    )

    # 2. agreements
    op.create_table(
        "agreements",
        sa.Column(
            "id",
            pg.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "tenant_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey(f"{S}.tenants.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("agreement_type", sa.Text(), nullable=False, server_default="engagement_letter"),
        sa.Column("version", sa.Text(), nullable=False, server_default="1.0"),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("content_html", sa.Text(), nullable=False),
        sa.Column(
            "signer_user_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey(f"{S}.users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("signer_name", sa.Text(), nullable=False),
        sa.Column("signer_title", sa.Text(), nullable=False),
        sa.Column("signer_ip", sa.Text(), nullable=True),
        sa.Column("document_hash", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="active"),
        sa.Column(
            "signed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        schema=S,
    )

    # 3. tenant_coa_selections
    op.create_table(
        "tenant_coa_selections",
        sa.Column(
            "tenant_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey(f"{S}.tenants.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("template_id", sa.Text(), nullable=False, server_default="azinco-master-coa"),
        sa.Column("template_version", sa.Text(), nullable=False, server_default="v1"),
        sa.Column("selected_codes", pg.JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        schema=S,
    )

    # 4. client_coa_mappings
    op.create_table(
        "client_coa_mappings",
        sa.Column(
            "id",
            pg.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "tenant_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey(f"{S}.tenants.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("client_gl_code", sa.Text(), nullable=False),
        sa.Column("client_account_name", sa.Text(), nullable=False),
        sa.Column("master_gl_code", sa.Text(), nullable=False),
        sa.Column("template_version", sa.Text(), nullable=False, server_default="v1"),
        sa.Column(
            "created_by",
            pg.UUID(as_uuid=True),
            sa.ForeignKey(f"{S}.users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("tenant_id", "client_gl_code", name="uq_client_coa_mapping_code"),
        schema=S,
    )

    # Permissions
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE ON {S}.tenant_profiles, {S}.tenant_coa_selections "
        "TO azinco_app"
    )
    op.execute(f"GRANT SELECT, INSERT ON {S}.agreements TO azinco_app")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {S}.client_coa_mappings TO azinco_app")
    op.execute(
        f"GRANT SELECT ON {S}.tenant_profiles, {S}.agreements, "
        f"{S}.tenant_coa_selections, {S}.client_coa_mappings "
        "TO azinco_worker, azinco_readonly, azinco_audit"
    )

    # RLS Enable and Force
    for tbl in ("tenant_profiles", "agreements", "tenant_coa_selections", "client_coa_mappings"):
        op.execute(f"ALTER TABLE {S}.{tbl} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {S}.{tbl} FORCE ROW LEVEL SECURITY")

    # RLS Policies
    for tbl in ("tenant_profiles", "agreements", "tenant_coa_selections", "client_coa_mappings"):
        op.execute(
            f"CREATE POLICY {tbl}_isolation ON {S}.{tbl} FOR ALL "
            f"USING (tenant_id = {S}.current_tenant_id()) "
            f"WITH CHECK (tenant_id = {S}.current_tenant_id())"
        )


def downgrade() -> None:
    for tbl in ("client_coa_mappings", "tenant_coa_selections", "agreements", "tenant_profiles"):
        op.execute(f"DROP POLICY IF EXISTS {tbl}_isolation ON {S}.{tbl}")
        op.drop_table(tbl, schema=S)

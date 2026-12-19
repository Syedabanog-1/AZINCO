"""Opening trial-balance uploads: the evidence behind the opening journal (Step 1.7, ADR-0017).

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-18

Each upload keeps the client's trial balance exactly as received (text + SHA-256), the totals the
deterministic checks produced, and the draft opening journal created from it in the Ledger
Service. The upload id is the `document_id` on every opening journal line (BS §6.4: every entry
links to its source evidence).

The received content is evidence, so the application role may only change `status` and
`journal_id` (column-level grant) and may never delete a row.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels = None
depends_on = None

S = "app"
T = "opening_balance_uploads"
STATUSES = ("pending", "draft_created", "superseded", "ledger_failed")


def upgrade() -> None:
    op.create_table(
        T,
        sa.Column(
            "id",
            pg.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "tenant_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey(f"{S}.tenants.id", ondelete="RESTRICT"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "entity_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey(f"{S}.entities.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("opening_date", sa.Date(), nullable=False),
        sa.Column("file_name", sa.Text(), nullable=False),
        sa.Column("content_sha256", sa.CHAR(64), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("line_count", sa.Integer(), nullable=False),
        sa.Column("total_debit", sa.Numeric(20, 4), nullable=False),
        sa.Column("total_credit", sa.Numeric(20, 4), nullable=False),
        sa.Column("currency", sa.CHAR(3), nullable=False),
        sa.Column("template_version", sa.Text(), nullable=False),
        sa.Column("warnings", pg.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("journal_id", pg.UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.Text(), nullable=False, server_default="pending"),
        sa.Column(
            "created_by",
            pg.UUID(as_uuid=True),
            sa.ForeignKey(f"{S}.users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "status IN (" + ", ".join(f"'{s}'" for s in STATUSES) + ")", name="status_known"
        ),
        sa.CheckConstraint("content_sha256 ~ '^[0-9a-f]{64}$'", name="sha256_hex"),
        sa.CheckConstraint("total_debit = total_credit", name="totals_balance"),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_iso4217"),
        schema=S,
    )

    op.execute(f"GRANT SELECT, INSERT ON {S}.{T} TO azinco_app")
    op.execute(f"GRANT UPDATE (status, journal_id) ON {S}.{T} TO azinco_app")
    op.execute(f"GRANT SELECT ON {S}.{T} TO azinco_worker, azinco_readonly, azinco_audit")
    op.execute(f"ALTER TABLE {S}.{T} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {S}.{T} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {T}_isolation ON {S}.{T} FOR ALL "
        f"USING (tenant_id = {S}.current_tenant_id()) "
        f"WITH CHECK (tenant_id = {S}.current_tenant_id())"
    )


def downgrade() -> None:
    op.drop_table(T, schema=S)

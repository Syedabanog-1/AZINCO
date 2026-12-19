"""Client profile: sales-tax registration flag (Step 1.7, ADR-0017).

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-18

The chart-of-accounts onboarding rules add input/output sales-tax (VAT) accounts only for clients
registered for sales tax. Registration is its own fact, separate from the income-tax number, so
the profile records it explicitly. Existing rows default to not registered.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels = None
depends_on = None

S = "app"


def upgrade() -> None:
    op.add_column(
        "tenant_profiles",
        sa.Column("sales_tax_registered", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema=S,
    )


def downgrade() -> None:
    op.drop_column("tenant_profiles", "sales_tax_registered", schema=S)

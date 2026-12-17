"""Ledger account class `clearing` for the AZINCO master chart of accounts (ADR-0017, DEC-15).

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-01

The Founder-provided master chart of accounts has temporary control accounts (bank transfers,
payroll, payment-processor and opening-balance clearing, unidentified receipts, suspense) with no
normal side; they are reclassified before reporting. They are neither liabilities nor assets, so
they get their own class instead of being reported as liabilities. Memorandum codes (9xxxx) are
off-ledger and never become ledger accounts, so they need no class.

Downgrade rebuilds the type without `clearing`. Accounts are never deleted (migration 0005), so it
refuses while any `clearing` account exists - restore from backup in that case.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Safe inside the migration transaction on PostgreSQL 12+; the value is not used here.
    op.execute("ALTER TYPE ledger.account_class ADD VALUE IF NOT EXISTS 'clearing'")


_OLD_CLASSES = "'asset', 'liability', 'equity', 'revenue', 'cogs', 'opex', 'other', 'tax'"


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM ledger.accounts WHERE class::text = 'clearing') THEN
                RAISE EXCEPTION 'clearing accounts exist; downgrade would lose them - '
                    'restore from backup instead';
            END IF;
        END $$
        """
    )
    op.execute("ALTER TYPE ledger.account_class RENAME TO account_class_0007")
    op.execute(f"CREATE TYPE ledger.account_class AS ENUM ({_OLD_CLASSES})")
    op.execute(
        "ALTER TABLE ledger.accounts ALTER COLUMN class TYPE ledger.account_class "
        "USING class::text::ledger.account_class"
    )
    op.execute("DROP TYPE ledger.account_class_0007")

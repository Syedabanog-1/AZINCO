"""Founder-only encrypted company records.

Revision ID: 0022
Revises: 0021
Create Date: 2027-01-02

Sources: Base Standard §12 (encryption, access control, audit); ADR-0029. The company registration
number can identify a natural person, so it is treated as sensitive identity data.

* `app.founder`: the one designated Founder account. Written only by the schema owner
  (`python -m azinco_api.founder.designate`); no runtime role can appoint a Founder. The API may
  only move the failed-code counter of the Founder's own row.
* `app.founder_records`: ciphertext only. The database refuses text that is not in the encrypted
  format. Row-level security shows rows to the Founder alone; the worker (AI agents), ledger, audit
  and read-only roles have no grant at all.
"""

from __future__ import annotations

from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels = None
depends_on = None

S = "app"
IS_FOUNDER = f"EXISTS (SELECT 1 FROM {S}.founder f WHERE f.user_id = {S}.current_user_id())"


def upgrade() -> None:
    op.execute(
        f"""
        CREATE TABLE {S}.founder (
            singleton      boolean     PRIMARY KEY DEFAULT true,
            user_id        uuid        NOT NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            designated_at  timestamptz NOT NULL DEFAULT now(),
            failed_codes   integer     NOT NULL DEFAULT 0,
            locked_until   timestamptz NULL,
            CONSTRAINT uq_founder_user UNIQUE (user_id),
            CONSTRAINT ck_founder_singleton CHECK (singleton),
            CONSTRAINT ck_founder_failed_codes CHECK (failed_codes >= 0)
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE {S}.founder_records (
            kind        text        PRIMARY KEY,
            ciphertext  text        NOT NULL,
            updated_by  uuid        NOT NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            updated_at  timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT ck_founder_records_kind CHECK (kind IN ('company_registration_number')),
            CONSTRAINT ck_founder_records_encrypted
                CHECK (ciphertext ~ '^v1:[A-Za-z0-9_-]{{40,}}=*$')
        )
        """
    )
    for table in ("founder", "founder_records"):
        op.execute(f"ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
    # The operator's designation command runs as the schema owner. It may manage the designation and
    # delete records, but has no policy to read them.
    op.execute(
        f"CREATE POLICY founder_designation ON {S}.founder FOR ALL TO azinco_migrator "
        "USING (true) WITH CHECK (true)"
    )
    op.execute(
        f"CREATE POLICY founder_records_removal ON {S}.founder_records FOR DELETE "
        "TO azinco_migrator USING (true)"
    )
    op.execute(f"GRANT SELECT, UPDATE (failed_codes, locked_until) ON {S}.founder TO azinco_app")
    op.execute(
        f"CREATE POLICY founder_own ON {S}.founder FOR ALL TO azinco_app "
        f"USING (user_id = {S}.current_user_id()) WITH CHECK (user_id = {S}.current_user_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {S}.founder_records TO azinco_app")
    op.execute(
        f"CREATE POLICY founder_records_founder ON {S}.founder_records FOR ALL TO azinco_app "
        f"USING ({IS_FOUNDER}) "
        f"WITH CHECK ({IS_FOUNDER} AND updated_by = {S}.current_user_id())"
    )


def downgrade() -> None:
    op.execute(f"DROP TABLE {S}.founder_records")
    op.execute(f"DROP TABLE {S}.founder")

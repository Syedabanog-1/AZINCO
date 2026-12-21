"""Reviewer actions: questions to the client, escalations, and journal revisions (Step 1.11).

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-18

BS §7.5 / HITL-03: approve, edit, reject, ask client, escalate. HITL-04: an edit before posting
replaces the draft. FR-REV-06: every human correction is stored.

* `app.review_queries`: a reviewer's question to the client (`client_question`) or an escalation to
  another reviewer (`escalation`) about one journal. While any query on a journal is `open`, the
  journal cannot be approved (enforced by the API). The text a person wrote is never changed
  (column-level grant): only status, response, responder and, after an edit, `journal_id` move.
* `app.journal_revisions`: when a reviewer edits a draft, the new draft, the draft it replaces, the
  reason and the editor. The replaced draft stays in the ledger as `discarded`.
"""

from __future__ import annotations

from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels = None
depends_on = None

S = "app"


def _rls(table: str) -> None:
    op.execute(f"ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_isolation ON {S}.{table} FOR ALL "
        f"USING (tenant_id = {S}.current_tenant_id()) "
        f"WITH CHECK (tenant_id = {S}.current_tenant_id())"
    )


def upgrade() -> None:
    op.execute(
        f"""
        CREATE TABLE {S}.review_queries (
            id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id    uuid NOT NULL REFERENCES {S}.tenants(id) ON DELETE RESTRICT,
            journal_id   uuid NOT NULL,
            kind         text NOT NULL CHECK (kind IN ('client_question', 'escalation')),
            status       text NOT NULL DEFAULT 'open'
                         CHECK (status IN ('open', 'answered', 'resolved')),
            message      text NOT NULL CHECK (length(btrim(message)) BETWEEN 3 AND 2000),
            raised_by    uuid NOT NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            raised_at    timestamptz NOT NULL DEFAULT now(),
            response     text NULL CHECK (response IS NULL OR length(btrim(response)) > 0),
            responded_by uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            responded_at timestamptz NULL,
            CONSTRAINT ck_review_queries_response_recorded CHECK (
                status = 'open'
                OR (response IS NOT NULL AND responded_by IS NOT NULL
                    AND responded_at IS NOT NULL)),
            CONSTRAINT ck_review_queries_escalation_other_person CHECK (
                kind <> 'escalation' OR responded_by IS NULL OR responded_by <> raised_by)
        )
        """
    )
    op.execute(
        f"CREATE INDEX ix_review_queries_journal ON {S}.review_queries (tenant_id, journal_id)"
    )
    _rls("review_queries")
    op.execute(f"GRANT SELECT, INSERT ON {S}.review_queries TO azinco_app")
    op.execute(
        f"GRANT UPDATE (status, response, responded_by, responded_at, journal_id) "
        f"ON {S}.review_queries TO azinco_app"
    )
    op.execute(
        f"GRANT SELECT ON {S}.review_queries TO azinco_worker, azinco_audit, azinco_readonly"
    )

    op.execute(
        f"""
        CREATE TABLE {S}.journal_revisions (
            id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id           uuid NOT NULL REFERENCES {S}.tenants(id) ON DELETE RESTRICT,
            journal_id          uuid NOT NULL,
            replaces_journal_id uuid NOT NULL,
            reason              text NOT NULL CHECK (length(btrim(reason)) BETWEEN 3 AND 500),
            edited_by           uuid NOT NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            created_at          timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT ck_journal_revisions_distinct CHECK (journal_id <> replaces_journal_id),
            CONSTRAINT uq_journal_revisions_journal_id UNIQUE (journal_id),
            CONSTRAINT uq_journal_revisions_replaces_journal_id UNIQUE (replaces_journal_id)
        )
        """
    )
    _rls("journal_revisions")
    op.execute(f"GRANT SELECT, INSERT ON {S}.journal_revisions TO azinco_app")
    op.execute(
        f"GRANT SELECT ON {S}.journal_revisions TO azinco_worker, azinco_audit, azinco_readonly"
    )


def downgrade() -> None:
    op.execute(f"DROP TABLE {S}.journal_revisions")
    op.execute(f"DROP TABLE {S}.review_queries")

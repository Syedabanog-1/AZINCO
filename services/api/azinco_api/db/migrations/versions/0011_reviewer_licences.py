"""Reviewer licence register; licence, jurisdiction and item hash snapshotted on every approval.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-18

BS §8.7: each approval records the reviewer's name, licence status and time, and cannot be made by
an agent. Blueprint §2.12: the approver needs a valid licence for the engagement's jurisdiction at
approval time; the approval records the licence, its status, the jurisdiction and the item hash.

* `app.reviewer_licences`: a reviewer's professional licence (body, number, jurisdiction, validity)
  and the holder's display name, taken from the session (officers cannot read other users' rows).
  Entered by the reviewer (`pending`); verified or revoked by a platform administrator or compliance
  officer, never by the licence holder (CHECK). Holder, body, number and jurisdiction never change
  after entry (column-level grant).
* `app.approval_guard()` now also snapshots, from the database and not from the caller:
  - `jurisdiction`: of the entity whose journal (or period) is approved;
  - `licence_id` / `licence_status`: the approver's verified, unexpired licence for that
    jurisdiction (`verified`), else `pending` if one awaits verification, else `not_recorded`;
  - `subject_hash`: SHA-256 of the journal as approved (header and every line), so the record shows
    exactly what the reviewer saw.
  Whether an unverified status may approve is decided by the API (it refuses); ledger and test
  fixtures that write approvals directly keep working.
"""

from __future__ import annotations

from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels = None
depends_on = None

S = "app"
DEFINER = "SECURITY DEFINER SET search_path = pg_catalog, public, app, ledger"

_GUARD_HEAD = f"""
CREATE OR REPLACE FUNCTION {S}.approval_guard() RETURNS trigger LANGUAGE plpgsql {DEFINER} AS $$
DECLARE
    v_user record;
    v_role {S}.tenant_role;
"""

_GUARD_CHECKS = f"""
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'approvals are immutable (% rejected)', TG_OP
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    -- The approver is always the signed-in human in context: nobody approves for another.
    IF NEW.approver_id IS DISTINCT FROM {S}.current_user_id() THEN
        RAISE EXCEPTION 'approver must be the current user'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT u.user_type, u.status, u.mfa_enabled, u.display_name INTO v_user
      FROM {S}.users u WHERE u.id = NEW.approver_id;
    IF NOT FOUND OR v_user.user_type = 'system' OR v_user.status <> 'active'
       OR NOT v_user.mfa_enabled THEN
        RAISE EXCEPTION 'approver must be an active human with MFA enabled'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT m.role INTO v_role FROM {S}.tenant_memberships m
     WHERE m.tenant_id = NEW.tenant_id AND m.user_id = NEW.approver_id
       AND m.role IN ('reviewer', 'second_reviewer')
       AND (m.expires_at IS NULL OR m.expires_at > now())
     ORDER BY m.role LIMIT 1;
    IF v_role IS NULL THEN
        RAISE EXCEPTION 'approver needs the reviewer role in this tenant'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    NEW.approver_role := v_role;          -- snapshots: cannot be forged by the caller
    NEW.approver_name := v_user.display_name;
    NEW.decided_at    := clock_timestamp();
"""

NEW_GUARD = (
    _GUARD_HEAD
    + """    v_jur char(2);
    v_licence uuid;
"""
    + _GUARD_CHECKS
    + f"""
    -- Jurisdiction of the entity behind the subject (journal or period).
    IF NEW.subject_type = 'journal_post' THEN
        SELECT e.jurisdiction INTO v_jur FROM ledger.journals j
          JOIN {S}.entities e ON e.id = j.entity_id
         WHERE j.id = NEW.subject_id AND j.tenant_id = NEW.tenant_id;
        -- What the reviewer approved: header and every line, in line order.
        SELECT encode(sha256(convert_to(
                   j.entity_id::text || '|' || j.journal_date::text || '|' || j.description
                   || E'\\n' || coalesce(string_agg(
                        l.line_no::text || '|' || l.account_id::text || '|' || l.debit::text
                        || '|' || l.credit::text || '|' || l.currency || '|'
                        || coalesce(l.document_id::text, '') || '|' || coalesce(l.memo, ''),
                        E'\\n' ORDER BY l.line_no), ''),
                   'UTF8')), 'hex')
          INTO NEW.subject_hash
          FROM ledger.journals j LEFT JOIN ledger.journal_lines l ON l.journal_id = j.id
         WHERE j.id = NEW.subject_id AND j.tenant_id = NEW.tenant_id
         GROUP BY j.id;
    ELSIF NEW.subject_type = 'period_reopen' THEN
        SELECT e.jurisdiction INTO v_jur FROM ledger.periods p
          JOIN {S}.entities e ON e.id = p.entity_id
         WHERE p.id = NEW.subject_id AND p.tenant_id = NEW.tenant_id;
    END IF;
    NEW.jurisdiction := v_jur;
    NEW.licence_id := NULL;
    NEW.licence_status := 'not_recorded';
    IF v_jur IS NOT NULL THEN
        SELECT r.id INTO v_licence FROM {S}.reviewer_licences r
         WHERE r.user_id = NEW.approver_id AND r.jurisdiction = v_jur AND r.status = 'verified'
           AND r.valid_from <= current_date
           AND (r.valid_until IS NULL OR r.valid_until >= current_date)
         ORDER BY r.verified_at DESC LIMIT 1;
        IF v_licence IS NOT NULL THEN
            NEW.licence_id := v_licence;
            NEW.licence_status := 'verified';
        ELSIF EXISTS (SELECT 1 FROM {S}.reviewer_licences r
                       WHERE r.user_id = NEW.approver_id AND r.jurisdiction = v_jur
                         AND r.status = 'pending') THEN
            NEW.licence_status := 'pending';
        END IF;
    END IF;
    RETURN NEW;
END $$
"""
)

OLD_GUARD = _GUARD_HEAD + _GUARD_CHECKS + "    RETURN NEW;\nEND $$\n"


def upgrade() -> None:
    op.execute(
        f"""
        CREATE TABLE {S}.reviewer_licences (
            id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id          uuid NOT NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            holder_name      text NOT NULL CHECK (length(btrim(holder_name)) > 0),
            professional_body text NOT NULL
                             CHECK (length(btrim(professional_body)) BETWEEN 2 AND 120),
            licence_number   text NOT NULL CHECK (length(btrim(licence_number)) BETWEEN 1 AND 80),
            jurisdiction     char(2) NOT NULL CHECK (jurisdiction ~ '^[A-Z]{{2}}$'),
            valid_from       date NOT NULL,
            valid_until      date NULL,
            status           text NOT NULL DEFAULT 'pending'
                             CHECK (status IN ('pending', 'verified', 'revoked')),
            verified_by      uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            verified_at      timestamptz NULL,
            decision_note    text NULL,
            created_at       timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT ck_reviewer_licences_validity
                CHECK (valid_until IS NULL OR valid_until >= valid_from),
            CONSTRAINT ck_reviewer_licences_not_self_verified
                CHECK (verified_by IS NULL OR verified_by <> user_id),
            CONSTRAINT ck_reviewer_licences_decision_recorded
                CHECK (status = 'pending' OR (verified_by IS NOT NULL AND verified_at IS NOT NULL)),
            CONSTRAINT uq_reviewer_licences_number
                UNIQUE (user_id, professional_body, licence_number, jurisdiction)
        )
        """
    )
    op.execute(f"CREATE INDEX ix_reviewer_licences_user_id ON {S}.reviewer_licences (user_id)")
    op.execute(f"GRANT SELECT, INSERT ON {S}.reviewer_licences TO azinco_app")
    op.execute(
        f"GRANT UPDATE (status, verified_by, verified_at, decision_note) "
        f"ON {S}.reviewer_licences TO azinco_app"
    )
    op.execute(f"GRANT SELECT ON {S}.reviewer_licences TO azinco_audit, azinco_readonly")
    # Platform-level data, not a tenant's: each reviewer sees only their own licences; platform
    # administrators and compliance officers (who verify them) see all. The approval trigger runs
    # as the approver, so it finds only the approver's own licences.
    op.execute(f"ALTER TABLE {S}.reviewer_licences ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {S}.reviewer_licences FORCE ROW LEVEL SECURITY")
    officer = (
        f"EXISTS (SELECT 1 FROM {S}.platform_roles pr WHERE pr.user_id = {S}.current_user_id() "
        "AND pr.role IN ('platform_admin', 'compliance_officer'))"
    )
    op.execute(
        f"CREATE POLICY reviewer_licences_own_or_officer ON {S}.reviewer_licences FOR ALL "
        f"USING (user_id = {S}.current_user_id() OR {officer}) "
        f"WITH CHECK (user_id = {S}.current_user_id() OR {officer})"
    )

    op.execute(
        f"ALTER TABLE {S}.approvals "
        f"ADD COLUMN licence_id uuid NULL REFERENCES {S}.reviewer_licences(id), "
        "ADD COLUMN jurisdiction char(2) NULL, "
        "ADD COLUMN subject_hash char(64) NULL"
    )
    op.execute(NEW_GUARD)


def downgrade() -> None:
    op.execute(OLD_GUARD)
    op.execute(
        f"ALTER TABLE {S}.approvals DROP COLUMN subject_hash, DROP COLUMN jurisdiction, "
        "DROP COLUMN licence_id"
    )
    op.execute(f"DROP TABLE {S}.reviewer_licences")

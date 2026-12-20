"""PEP declarations and determinations; client acceptance decisions.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-20

Phase 1, Step 1.3e. Sources: Base Standard §9.6 (client acceptance: identity and business
verification, sanctions and PEP screening, conflict and independence check, accept or reject),
§8.7 (decisions by named, qualified people with licence status and time; never by an agent),
§12 (audit, tenant isolation); KYC Policy v1.1 s6 (PEP-01: declaration, public sources, human
review; a negative declaration is not clearance; PEP is not an automatic refusal); RISK-02
(high risk needs a second reviewer); ADR-0024.

* `app.pep_records`: for each person behind the client, the client's DECLARATION and the
  reviewer's DETERMINATION (category, position, country, sources checked). Rows are never
  changed: a new record supersedes the current one of its kind; a new declaration also
  supersedes the current determination, which must then be made again.
* `app.client_acceptance_decisions`: the reviewer's decision (`accepted` or `rejected`) with the
  conflict-of-interest check, the reason, the KYC checklist, risk assessment and sanctions
  screening it rests on, the decider's name and licence status for the client's jurisdiction,
  and the time. One current decision per client; a new one supersedes it.
* `app.client_accepted(tenant)`: true when the current decision is `accepted`. Step 1.5 makes
  task creation depend on it.

`app.acceptance_guard()` refuses an `accepted` decision unless, at that moment and in the
database:
  - the decider is a reviewer of the client with a verified, unexpired licence for its
    jurisdiction;
  - the KYC checklist is the open one, no required item is outstanding, and no party changed
    after it was generated;
  - the risk assessment is the confirmed one, rests on that checklist, is not prohibited, and
    carries the PEP escalations the determinations call for; a HIGH band is accepted only by a
    second reviewer who did not prepare the assessment;
  - the sanctions screening is the current run, used every active list import, has no open or
    confirmed match, and no party changed after it;
  - every current person has a current PEP declaration and determination.
"""

from __future__ import annotations

from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels = None
depends_on = None

S = "app"
DEFINER = "SECURITY DEFINER SET search_path = pg_catalog, public, app"
CATEGORIES = (
    "'none', 'foreign', 'domestic', 'international_organisation', "
    "'associate_foreign', 'associate_domestic'"
)

FUNCTIONS = f"""
CREATE OR REPLACE FUNCTION {S}.pep_record_guard() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
DECLARE
    v_user uuid := {S}.current_user_id();
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'PEP records are kept, not deleted'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF v_user IS NULL THEN
        RAISE EXCEPTION 'PEP records are made by a signed-in person'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'UPDATE' THEN
        IF NOT (OLD.status = 'current' AND NEW.status = 'superseded') THEN
            RAISE EXCEPTION 'a PEP record only becomes superseded'
                USING ERRCODE = 'check_violation';
        END IF;
        NEW.superseded_at := clock_timestamp();
        RETURN NEW;
    END IF;
    IF NEW.status <> 'current' THEN
        RAISE EXCEPTION 'a PEP record starts as current' USING ERRCODE = 'check_violation';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM {S}.kyc_parties p WHERE p.id = NEW.party_id
                    AND p.tenant_id = NEW.tenant_id AND p.party_kind = 'person'
                    AND p.removed_at IS NULL) THEN
        RAISE EXCEPTION 'PEP records are kept for current persons only'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.record_kind = 'determination' THEN
        IF NOT {S}.tenant_user_has_role(NEW.tenant_id, v_user,
                                        ARRAY['reviewer', 'second_reviewer']) THEN
            RAISE EXCEPTION 'only a reviewer of this client determines PEP status'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF NOT EXISTS (SELECT 1 FROM {S}.pep_records d WHERE d.party_id = NEW.party_id
                        AND d.record_kind = 'declaration' AND d.status = 'current') THEN
            RAISE EXCEPTION 'the client declaration comes first'
                USING ERRCODE = 'check_violation';
        END IF;
        UPDATE {S}.pep_records SET status = 'superseded'
         WHERE party_id = NEW.party_id AND record_kind = 'determination'
           AND status = 'current';
    ELSE
        -- A new declaration also needs a new determination.
        UPDATE {S}.pep_records SET status = 'superseded'
         WHERE party_id = NEW.party_id AND status = 'current';
    END IF;
    NEW.recorded_by := v_user;
    NEW.recorded_at := clock_timestamp();
    RETURN NEW;
END $$
-- @@
CREATE OR REPLACE FUNCTION {S}.acceptance_guard() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
DECLARE
    v_user uuid := {S}.current_user_id();
    v_cl record;
    v_risk record;
    v_run record;
    v_needed text;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'acceptance decisions are kept, not deleted'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF v_user IS NULL OR NOT {S}.tenant_user_has_role(
            coalesce(NEW.tenant_id, OLD.tenant_id), v_user,
            ARRAY['reviewer', 'second_reviewer']) THEN
        RAISE EXCEPTION 'only a reviewer of this client decides on acceptance'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'UPDATE' THEN
        IF NOT (OLD.status = 'current' AND NEW.status = 'superseded') THEN
            RAISE EXCEPTION 'a decision only becomes superseded'
                USING ERRCODE = 'check_violation';
        END IF;
        NEW.superseded_at := clock_timestamp();
        RETURN NEW;
    END IF;
    IF NEW.status <> 'current' THEN
        RAISE EXCEPTION 'a decision starts as current' USING ERRCODE = 'check_violation';
    END IF;

    -- Who decides, from the session; licence for the client's jurisdiction, from the register.
    NEW.decided_by := v_user;
    NEW.decided_at := clock_timestamp();
    SELECT u.display_name INTO NEW.decided_by_name FROM {S}.users u WHERE u.id = v_user;
    SELECT t.home_jurisdiction INTO NEW.jurisdiction FROM {S}.tenants t
     WHERE t.id = NEW.tenant_id;
    NEW.licence_id := NULL;
    NEW.licence_status := 'not_recorded';
    SELECT r.id INTO NEW.licence_id FROM {S}.reviewer_licences r
     WHERE r.user_id = v_user AND r.jurisdiction = NEW.jurisdiction AND r.status = 'verified'
       AND r.valid_from <= current_date
       AND (r.valid_until IS NULL OR r.valid_until >= current_date)
     ORDER BY r.verified_at DESC LIMIT 1;
    IF NEW.licence_id IS NOT NULL THEN
        NEW.licence_status := 'verified';
    ELSIF EXISTS (SELECT 1 FROM {S}.reviewer_licences r WHERE r.user_id = v_user
                   AND r.jurisdiction = NEW.jurisdiction AND r.status = 'pending') THEN
        NEW.licence_status := 'pending';
    END IF;

    IF NEW.decision = 'accepted' THEN
        IF NEW.licence_status <> 'verified' THEN
            RAISE EXCEPTION 'accepting a client needs your verified licence for %',
                NEW.jurisdiction USING ERRCODE = 'insufficient_privilege';
        END IF;
        SELECT c.id, c.generated_at INTO v_cl FROM {S}.kyc_checklists c
         WHERE c.id = NEW.checklist_id AND c.tenant_id = NEW.tenant_id AND c.status = 'open';
        IF NOT FOUND OR coalesce({S}.kyc_outstanding_required(NEW.tenant_id), 1) <> 0 THEN
            RAISE EXCEPTION 'the KYC checklist is not complete' USING ERRCODE = 'check_violation';
        END IF;
        IF EXISTS (SELECT 1 FROM {S}.kyc_parties p WHERE p.tenant_id = NEW.tenant_id
                    AND (p.created_at > v_cl.generated_at OR p.updated_at > v_cl.generated_at
                         OR p.removed_at > v_cl.generated_at)) THEN
            RAISE EXCEPTION 'the parties changed after the KYC checklist was generated'
                USING ERRCODE = 'check_violation';
        END IF;

        SELECT a.id, a.checklist_id, a.final_band, a.prohibited, a.prepared_by, a.flags
          INTO v_risk FROM {S}.risk_assessments a
         WHERE a.id = NEW.risk_assessment_id AND a.tenant_id = NEW.tenant_id
           AND a.status = 'confirmed';
        IF NOT FOUND OR v_risk.checklist_id IS DISTINCT FROM NEW.checklist_id THEN
            RAISE EXCEPTION 'a confirmed risk assessment of the current checklist is needed'
                USING ERRCODE = 'check_violation';
        END IF;
        IF v_risk.prohibited THEN
            RAISE EXCEPTION 'the risk assessment marks this client as prohibited'
                USING ERRCODE = 'check_violation';
        END IF;
        NEW.final_band := v_risk.final_band;
        IF v_risk.final_band = 'high' AND (
               NOT {S}.tenant_user_has_role(NEW.tenant_id, v_user, ARRAY['second_reviewer'])
               OR v_user = v_risk.prepared_by) THEN
            RAISE EXCEPTION 'a high-risk client is accepted by a second reviewer, not the preparer'
                USING ERRCODE = 'insufficient_privilege';
        END IF;

        SELECT r.id, r.screened_at, r.imports INTO v_run FROM {S}.sanctions_screening_runs r
         WHERE r.id = NEW.screening_run_id AND r.tenant_id = NEW.tenant_id
           AND r.status = 'current';
        IF NOT FOUND THEN
            RAISE EXCEPTION 'the current sanctions screening is needed'
                USING ERRCODE = 'check_violation';
        END IF;
        IF EXISTS (SELECT 1 FROM {S}.sanctions_screening_results x WHERE x.run_id = v_run.id
                    AND x.status IN ('open', 'confirmed_match')) THEN
            RAISE EXCEPTION 'the sanctions screening has an open or confirmed match'
                USING ERRCODE = 'check_violation';
        END IF;
        IF EXISTS (SELECT 1 FROM {S}.sanctions_list_imports i WHERE i.status = 'active'
                    AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v_run.imports) u
                                     WHERE u ->> 'import_id' = i.id::text))
           OR EXISTS (SELECT 1 FROM {S}.kyc_parties p WHERE p.tenant_id = NEW.tenant_id
                       AND (p.created_at > v_run.screened_at OR p.updated_at > v_run.screened_at
                            OR p.removed_at > v_run.screened_at)) THEN
            RAISE EXCEPTION 'the sanctions screening is out of date; screen again'
                USING ERRCODE = 'check_violation';
        END IF;

        IF EXISTS (SELECT 1 FROM {S}.kyc_parties p WHERE p.tenant_id = NEW.tenant_id
                    AND p.party_kind = 'person' AND p.removed_at IS NULL
                    AND (NOT EXISTS (SELECT 1 FROM {S}.pep_records d WHERE d.party_id = p.id
                                      AND d.record_kind = 'declaration'
                                      AND d.status = 'current')
                         OR NOT EXISTS (SELECT 1 FROM {S}.pep_records d
                                         WHERE d.party_id = p.id
                                           AND d.record_kind = 'determination'
                                           AND d.status = 'current'))) THEN
            RAISE EXCEPTION 'every person needs a PEP declaration and determination'
                USING ERRCODE = 'check_violation';
        END IF;
        FOR v_needed IN
            SELECT DISTINCT CASE WHEN d.category IN ('foreign', 'associate_foreign')
                                 THEN 'foreign_pep' ELSE 'domestic_or_io_pep' END
              FROM {S}.pep_records d JOIN {S}.kyc_parties p ON p.id = d.party_id
             WHERE p.tenant_id = NEW.tenant_id AND p.removed_at IS NULL
               AND d.record_kind = 'determination' AND d.status = 'current'
               AND d.category <> 'none'
        LOOP
            IF NOT v_needed = ANY (v_risk.flags) THEN
                RAISE EXCEPTION 'the risk assessment does not carry %; assess the risk again',
                    v_needed USING ERRCODE = 'check_violation';
            END IF;
        END LOOP;
    END IF;

    UPDATE {S}.client_acceptance_decisions SET status = 'superseded'
     WHERE tenant_id = NEW.tenant_id AND status = 'current';
    RETURN NEW;
END $$
-- @@
CREATE OR REPLACE FUNCTION {S}.client_accepted(p_tenant uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY INVOKER SET search_path = pg_catalog, public, app AS $$
    SELECT EXISTS (SELECT 1 FROM {S}.client_acceptance_decisions d
                    WHERE d.tenant_id = p_tenant AND d.status = 'current'
                      AND d.decision = 'accepted')
$$
"""


def upgrade() -> None:
    op.execute(
        f"""
        CREATE TABLE {S}.pep_records (
            id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id     uuid NOT NULL,
            party_id      uuid NOT NULL,
            record_kind   text NOT NULL CHECK (record_kind IN ('declaration', 'determination')),
            category      text NOT NULL CHECK (category IN ({CATEGORIES})),
            position      text NULL CHECK (position IS NULL
                                           OR length(btrim(position)) BETWEEN 2 AND 200),
            country       char(2) NULL CHECK (country IS NULL OR country ~ '^[A-Z]{{2}}$'),
            note          text NULL CHECK (note IS NULL OR length(note) <= 2000),
            status        text NOT NULL DEFAULT 'current'
                          CHECK (status IN ('current', 'superseded')),
            recorded_by   uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            recorded_at   timestamptz NOT NULL DEFAULT now(),
            superseded_at timestamptz NULL,
            CONSTRAINT fk_pep_records_party FOREIGN KEY (tenant_id, party_id)
                REFERENCES {S}.kyc_parties (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT ck_pep_records_position_for_pep CHECK (
                category = 'none' OR position IS NOT NULL),
            CONSTRAINT ck_pep_records_sources_noted CHECK (
                record_kind = 'declaration' OR length(btrim(coalesce(note, ''))) >= 10)
        )
        """
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_pep_records_current ON {S}.pep_records (party_id, record_kind) "
        "WHERE status = 'current'"
    )
    op.execute(f"CREATE INDEX ix_pep_records_tenant ON {S}.pep_records (tenant_id)")

    op.execute(
        f"""
        CREATE TABLE {S}.client_acceptance_decisions (
            id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id          uuid NOT NULL REFERENCES {S}.tenants(id) ON DELETE CASCADE,
            decision           text NOT NULL CHECK (decision IN ('accepted', 'rejected')),
            status             text NOT NULL DEFAULT 'current'
                               CHECK (status IN ('current', 'superseded')),
            checklist_id       uuid NULL,
            risk_assessment_id uuid NULL REFERENCES {S}.risk_assessments(id)
                               ON DELETE RESTRICT,
            screening_run_id   uuid NULL,
            final_band         text NULL CHECK (final_band IN ('low', 'medium', 'high')),
            conflict_check     text NOT NULL
                               CHECK (conflict_check IN ('no_conflict', 'conflict_managed')),
            conflict_note      text NULL
                               CHECK (conflict_note IS NULL OR length(conflict_note) <= 2000),
            reason             text NOT NULL CHECK (length(btrim(reason)) BETWEEN 10 AND 2000),
            pep_summary        jsonb NOT NULL DEFAULT '[]'::jsonb
                               CHECK (jsonb_typeof(pep_summary) = 'array'),
            basis_sha256       char(64) NOT NULL CHECK (basis_sha256 ~ '^[0-9a-f]{{64}}$'),
            production_ready   boolean NOT NULL,
            jurisdiction       char(2) NULL,
            licence_id         uuid NULL REFERENCES {S}.reviewer_licences(id) ON DELETE RESTRICT,
            licence_status     text NOT NULL DEFAULT 'not_recorded'
                               CHECK (licence_status IN ('verified', 'pending', 'not_recorded')),
            decided_by         uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            decided_by_name    text NULL,
            decided_at         timestamptz NOT NULL DEFAULT now(),
            superseded_at      timestamptz NULL,
            CONSTRAINT fk_acceptance_checklist FOREIGN KEY (tenant_id, checklist_id)
                REFERENCES {S}.kyc_checklists (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT fk_acceptance_screening FOREIGN KEY (tenant_id, screening_run_id)
                REFERENCES {S}.sanctions_screening_runs (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT ck_acceptance_conflict_note CHECK (
                conflict_check = 'no_conflict' OR length(btrim(coalesce(conflict_note, ''))) >= 10),
            CONSTRAINT ck_acceptance_basis_complete CHECK (
                decision <> 'accepted'
                OR (checklist_id IS NOT NULL AND risk_assessment_id IS NOT NULL
                    AND screening_run_id IS NOT NULL AND final_band IS NOT NULL
                    AND licence_status = 'verified'))
        )
        """
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_acceptance_one_current ON {S}.client_acceptance_decisions "
        "(tenant_id) WHERE status = 'current'"
    )

    for statement in FUNCTIONS.split("\n-- @@\n"):
        op.execute(statement)
    op.execute(
        f"CREATE TRIGGER trg_pep_records_guard BEFORE INSERT OR UPDATE OR DELETE "
        f"ON {S}.pep_records FOR EACH ROW EXECUTE FUNCTION {S}.pep_record_guard()"
    )
    op.execute(
        f"CREATE TRIGGER trg_acceptance_guard BEFORE INSERT OR UPDATE OR DELETE "
        f"ON {S}.client_acceptance_decisions FOR EACH ROW "
        f"EXECUTE FUNCTION {S}.acceptance_guard()"
    )

    op.execute(f"GRANT SELECT, INSERT ON {S}.pep_records TO azinco_app")
    op.execute(f"GRANT UPDATE (status) ON {S}.pep_records TO azinco_app")
    op.execute(f"GRANT SELECT, INSERT ON {S}.client_acceptance_decisions TO azinco_app")
    op.execute(f"GRANT UPDATE (status) ON {S}.client_acceptance_decisions TO azinco_app")
    for table in ("pep_records", "client_acceptance_decisions"):
        op.execute(f"GRANT SELECT ON {S}.{table} TO azinco_worker, azinco_audit, azinco_readonly")
        op.execute(f"ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_isolation ON {S}.{table} FOR ALL "
            f"USING (tenant_id = {S}.current_tenant_id()) "
            f"WITH CHECK (tenant_id = {S}.current_tenant_id())"
        )
    op.execute(f"REVOKE ALL ON FUNCTION {S}.client_accepted(uuid) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {S}.client_accepted(uuid) TO azinco_app, azinco_worker")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION {S}.client_accepted(uuid)")
    op.execute(f"DROP TABLE {S}.client_acceptance_decisions")
    op.execute(f"DROP TABLE {S}.pep_records")
    op.execute(f"DROP FUNCTION {S}.acceptance_guard()")
    op.execute(f"DROP FUNCTION {S}.pep_record_guard()")

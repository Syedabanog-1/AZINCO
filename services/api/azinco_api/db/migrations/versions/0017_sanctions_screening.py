"""Sanctions lists and screening.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-20

Phase 1, Step 1.3d. Sources: Base Standard §9.6 (sanctions screening before acceptance), §8.7
(decisions by named people, never by an agent), §12 (audit, tenant isolation); KYC Policy v1.1
s4 (SAN-01); ADR-0023.

Platform data (the official lists, the same for every client):

* `app.sanctions_list_imports`: one row per imported file: source, file SHA-256 and size, the
  date the list was generated, entry and name counts, the operator, and status. At most one
  ACTIVE import per source.
* `app.sanctions_entries` / `app.sanctions_names`: the entries and every name of the ACTIVE
  imports, with the normalised words used for matching (GIN index). When a newer file is
  imported, the entries of the older import are removed; the import row (file hash, counts,
  dates) is kept as the record of what was screened against.

Lists are public data: every runtime role may read them. Only the migration owner
(`azinco_migrator`, used by the import command) may write them.

Client data (tenant-isolated):

* `app.sanctions_screening_runs`: one screening of a client and its parties, with the imports
  (source, file hash, dates) it used. The newest run is `current`.
* `app.sanctions_screening_results`: one row per screened name: `no_match`, or a
  `possible_match` with its candidates, which a reviewer resolves as `false_positive` or
  `confirmed_match` with a reason. The platform never clears a possible match on its own.

Guards: only a reviewer of the client runs a screening or decides on a result (both people
taken from the session); results of a superseded run cannot change; nothing is deleted.
"""

from __future__ import annotations

from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels = None
depends_on = None

S = "app"
DEFINER = "SECURITY DEFINER SET search_path = pg_catalog, public, app"
SOURCES = "'un_consolidated', 'uk_sanctions_list'"
READERS = "azinco_app, azinco_worker, azinco_audit, azinco_readonly"

FUNCTIONS = f"""
CREATE OR REPLACE FUNCTION {S}.sanctions_run_guard() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
DECLARE
    v_user uuid := {S}.current_user_id();
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'screening runs are kept, not deleted'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF v_user IS NULL OR NOT {S}.tenant_user_has_role(
            coalesce(NEW.tenant_id, OLD.tenant_id), v_user,
            ARRAY['reviewer', 'second_reviewer']) THEN
        RAISE EXCEPTION 'only a reviewer of this client runs sanctions screening'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'current' THEN
            RAISE EXCEPTION 'a screening run starts as current' USING ERRCODE = 'check_violation';
        END IF;
        NEW.screened_by := v_user;
        NEW.screened_at := clock_timestamp();
        RETURN NEW;
    END IF;
    IF NOT (OLD.status = 'current' AND NEW.status = 'superseded') THEN
        RAISE EXCEPTION 'screening run status % cannot become %', OLD.status, NEW.status
            USING ERRCODE = 'check_violation';
    END IF;
    NEW.superseded_at := clock_timestamp();
    RETURN NEW;
END $$
-- @@
CREATE OR REPLACE FUNCTION {S}.sanctions_result_guard() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
DECLARE
    v_user uuid := {S}.current_user_id();
    v_current boolean;
    v_expected text;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'screening results are kept, not deleted'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT r.status = 'current' INTO v_current FROM {S}.sanctions_screening_runs r
     WHERE r.id = coalesce(NEW.run_id, OLD.run_id);
    IF NOT coalesce(v_current, false) THEN
        RAISE EXCEPTION 'this screening run has been replaced' USING ERRCODE = 'check_violation';
    END IF;
    IF TG_OP = 'INSERT' THEN
        v_expected := CASE NEW.outcome WHEN 'no_match' THEN 'no_match' ELSE 'open' END;
        IF NEW.status <> v_expected OR NEW.decided_by IS NOT NULL THEN
            RAISE EXCEPTION 'a new result starts undecided' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;
    IF v_user IS NULL OR NOT {S}.tenant_user_has_role(OLD.tenant_id, v_user,
                                                     ARRAY['reviewer', 'second_reviewer']) THEN
        RAISE EXCEPTION 'only a reviewer of this client decides on a possible match'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NOT (OLD.status = 'open' AND NEW.status IN ('false_positive', 'confirmed_match')) THEN
        RAISE EXCEPTION 'result status % cannot become %', OLD.status, NEW.status
            USING ERRCODE = 'check_violation';
    END IF;
    NEW.decided_by := v_user;
    NEW.decided_at := clock_timestamp();
    RETURN NEW;
END $$
"""


def upgrade() -> None:
    op.execute(
        f"""
        CREATE TABLE {S}.sanctions_list_imports (
            id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            source             text NOT NULL CHECK (source IN ({SOURCES})),
            file_name          text NOT NULL CHECK (length(btrim(file_name)) BETWEEN 1 AND 200),
            file_sha256        char(64) NOT NULL CHECK (file_sha256 ~ '^[0-9a-f]{{64}}$'),
            file_bytes         bigint NOT NULL CHECK (file_bytes > 0),
            generated_on       date NOT NULL,
            entry_count        int NOT NULL CHECK (entry_count > 0),
            name_count         int NOT NULL CHECK (name_count >= entry_count),
            skipped_refs       text[] NOT NULL DEFAULT '{{}}',
            normaliser_version text NOT NULL,
            pack_sha256        char(64) NOT NULL CHECK (pack_sha256 ~ '^[0-9a-f]{{64}}$'),
            imported_by        text NOT NULL CHECK (length(btrim(imported_by)) BETWEEN 2 AND 160),
            imported_at        timestamptz NOT NULL DEFAULT now(),
            status             text NOT NULL DEFAULT 'active'
                               CHECK (status IN ('active', 'superseded')),
            superseded_at      timestamptz NULL
        )
        """
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_sanctions_imports_one_active ON {S}.sanctions_list_imports "
        "(source) WHERE status = 'active'"
    )
    op.execute(
        f"""
        CREATE TABLE {S}.sanctions_entries (
            id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            import_id      uuid NOT NULL REFERENCES {S}.sanctions_list_imports(id)
                           ON DELETE CASCADE,
            source         text NOT NULL CHECK (source IN ({SOURCES})),
            external_ref   text NOT NULL,
            entry_type     text NOT NULL CHECK (entry_type IN ('individual', 'entity')),
            primary_name   text NOT NULL,
            reference      text NULL,
            regime         text NULL,
            listed_on      date NULL,
            dates_of_birth text[] NOT NULL DEFAULT '{{}}',
            nationalities  text[] NOT NULL DEFAULT '{{}}',
            CONSTRAINT uq_sanctions_entries_ref UNIQUE (import_id, external_ref)
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE {S}.sanctions_names (
            id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            entry_id   uuid NOT NULL REFERENCES {S}.sanctions_entries(id) ON DELETE CASCADE,
            import_id  uuid NOT NULL REFERENCES {S}.sanctions_list_imports(id) ON DELETE CASCADE,
            name       text NOT NULL,
            tokens     text[] NOT NULL CHECK (cardinality(tokens) >= 1)
        )
        """
    )
    op.execute(f"CREATE INDEX ix_sanctions_names_tokens ON {S}.sanctions_names USING gin (tokens)")
    op.execute(f"CREATE INDEX ix_sanctions_names_entry ON {S}.sanctions_names (entry_id)")
    op.execute(f"CREATE INDEX ix_sanctions_entries_import ON {S}.sanctions_entries (import_id)")
    op.execute(f"CREATE INDEX ix_sanctions_names_import ON {S}.sanctions_names (import_id)")

    op.execute(
        f"""
        CREATE TABLE {S}.sanctions_screening_runs (
            id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id        uuid NOT NULL REFERENCES {S}.tenants(id) ON DELETE CASCADE,
            pack_id          text NOT NULL,
            pack_version     text NOT NULL,
            pack_sha256      char(64) NOT NULL CHECK (pack_sha256 ~ '^[0-9a-f]{{64}}$'),
            imports          jsonb NOT NULL CHECK (jsonb_typeof(imports) = 'array'
                                                   AND jsonb_array_length(imports) >= 1),
            subjects         int NOT NULL CHECK (subjects >= 1),
            possible_matches int NOT NULL CHECK (possible_matches >= 0),
            list_age_warning boolean NOT NULL,
            production_ready boolean NOT NULL,
            status           text NOT NULL DEFAULT 'current'
                             CHECK (status IN ('current', 'superseded')),
            screened_by      uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            screened_at      timestamptz NOT NULL DEFAULT now(),
            superseded_at    timestamptz NULL,
            CONSTRAINT uq_sanctions_runs_tenant_id_id UNIQUE (tenant_id, id)
        )
        """
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_sanctions_runs_one_current ON {S}.sanctions_screening_runs "
        "(tenant_id) WHERE status = 'current'"
    )
    op.execute(
        f"""
        CREATE TABLE {S}.sanctions_screening_results (
            id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id      uuid NOT NULL,
            run_id         uuid NOT NULL,
            subject_kind   text NOT NULL CHECK (subject_kind IN ('client', 'party')),
            party_id       uuid NULL,
            subject_name   text NOT NULL,
            subject_tokens text[] NOT NULL,
            outcome        text NOT NULL CHECK (outcome IN ('no_match', 'possible_match')),
            candidates     jsonb NOT NULL DEFAULT '[]'::jsonb
                           CHECK (jsonb_typeof(candidates) = 'array'),
            status         text NOT NULL CHECK (status IN
                           ('no_match', 'open', 'false_positive', 'confirmed_match')),
            decided_by     uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            decided_at     timestamptz NULL,
            decision_note  text NULL CHECK (decision_note IS NULL
                                            OR length(btrim(decision_note)) BETWEEN 10 AND 2000),
            CONSTRAINT fk_sanctions_results_run FOREIGN KEY (tenant_id, run_id)
                REFERENCES {S}.sanctions_screening_runs (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fk_sanctions_results_party FOREIGN KEY (tenant_id, party_id)
                REFERENCES {S}.kyc_parties (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT ck_sanctions_results_party_subject CHECK (
                (subject_kind = 'party') = (party_id IS NOT NULL)),
            CONSTRAINT ck_sanctions_results_outcome_status CHECK (
                (outcome = 'no_match') = (status = 'no_match')),
            CONSTRAINT ck_sanctions_results_candidates CHECK (
                (outcome = 'possible_match') = (jsonb_array_length(candidates) > 0)),
            CONSTRAINT ck_sanctions_results_decision_recorded CHECK (
                status NOT IN ('false_positive', 'confirmed_match')
                OR (decided_by IS NOT NULL AND decided_at IS NOT NULL
                    AND decision_note IS NOT NULL))
        )
        """
    )
    op.execute(f"CREATE INDEX ix_sanctions_results_run ON {S}.sanctions_screening_results (run_id)")
    op.execute(
        f"CREATE INDEX ix_sanctions_results_tenant ON {S}.sanctions_screening_results (tenant_id)"
    )

    for statement in FUNCTIONS.split("\n-- @@\n"):
        op.execute(statement)
    op.execute(
        f"CREATE TRIGGER trg_sanctions_runs_guard BEFORE INSERT OR UPDATE OR DELETE "
        f"ON {S}.sanctions_screening_runs FOR EACH ROW "
        f"EXECUTE FUNCTION {S}.sanctions_run_guard()"
    )
    op.execute(
        f"CREATE TRIGGER trg_sanctions_results_guard BEFORE INSERT OR UPDATE OR DELETE "
        f"ON {S}.sanctions_screening_results FOR EACH ROW "
        f"EXECUTE FUNCTION {S}.sanctions_result_guard()"
    )

    # Lists: public data, read by everyone; written only by the owner role (import command).
    for table in ("sanctions_list_imports", "sanctions_entries", "sanctions_names"):
        op.execute(f"GRANT SELECT ON {S}.{table} TO {READERS}")
        op.execute(f"ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY {table}_read ON {S}.{table} FOR SELECT USING (true)")
        op.execute(
            f"CREATE POLICY {table}_import ON {S}.{table} FOR ALL TO azinco_migrator "
            "USING (true) WITH CHECK (true)"
        )

    # Screening: tenant data.
    op.execute(f"GRANT SELECT, INSERT ON {S}.sanctions_screening_runs TO azinco_app")
    op.execute(f"GRANT UPDATE (status) ON {S}.sanctions_screening_runs TO azinco_app")
    op.execute(f"GRANT SELECT, INSERT ON {S}.sanctions_screening_results TO azinco_app")
    op.execute(
        f"GRANT UPDATE (status, decision_note) ON {S}.sanctions_screening_results TO azinco_app"
    )
    for table in ("sanctions_screening_runs", "sanctions_screening_results"):
        op.execute(f"GRANT SELECT ON {S}.{table} TO azinco_worker, azinco_audit, azinco_readonly")
        op.execute(f"ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_isolation ON {S}.{table} FOR ALL "
            f"USING (tenant_id = {S}.current_tenant_id()) "
            f"WITH CHECK (tenant_id = {S}.current_tenant_id())"
        )


def downgrade() -> None:
    op.execute(f"DROP TABLE {S}.sanctions_screening_results")
    op.execute(f"DROP TABLE {S}.sanctions_screening_runs")
    op.execute(f"DROP FUNCTION {S}.sanctions_result_guard()")
    op.execute(f"DROP FUNCTION {S}.sanctions_run_guard()")
    op.execute(f"DROP TABLE {S}.sanctions_names")
    op.execute(f"DROP TABLE {S}.sanctions_entries")
    op.execute(f"DROP TABLE {S}.sanctions_list_imports")

"""Ingestion queue, extractions and their evidence.

Revision ID: 0023
Revises: 0022
Create Date: 2027-01-02

Sources: Base Standard §5.1 (no processing before the advance), §7.3(3) (fields with confidence and
source region), §8.3 (idempotent steps), §8.4 (tenant scope, evidence), §8.8; ADR-0028.

* `app.ingestion_runs`: one row per document of a task. The database adds it, in the same
  transaction, when a task enters In Escrow (Work Active) or a document is attached to such a task.
* `app.extractions`, `app.extraction_fields`: what the agent read. Never changed or deleted. A
  machine-read value without source text, page and box is refused.
* The worker role still has no write right on any table of this schema. It has two functions:
  claim the next run, and report the result of a run it holds the lease of.
"""

from __future__ import annotations

from alembic import op

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels = None
depends_on = None

S = "app"
DEFINER = "SECURITY DEFINER SET search_path = pg_catalog, public, app"
TABLES = ("ingestion_runs", "extractions", "extraction_fields")
MAX_ATTEMPTS = 5

FUNCTIONS = f"""
CREATE FUNCTION {S}.enqueue_ingestion(p_tenant uuid, p_task uuid, p_document uuid) RETURNS void
LANGUAGE plpgsql {DEFINER} AS $$
BEGIN
    INSERT INTO {S}.ingestion_runs (tenant_id, task_id, document_id)
    SELECT td.tenant_id, td.task_id, td.document_id
      FROM {S}.task_documents td
      JOIN {S}.tasks t ON t.tenant_id = td.tenant_id AND t.id = td.task_id
      JOIN {S}.documents d ON d.tenant_id = td.tenant_id AND d.id = td.document_id
     WHERE td.tenant_id = p_tenant AND td.task_id = p_task
       AND (p_document IS NULL OR td.document_id = p_document)
       AND t.state = 'in_escrow' AND d.status = 'clean'
       AND d.content_type IN ('application/pdf', 'image/png', 'image/jpeg', 'image/tiff')
    ON CONFLICT (tenant_id, task_id, document_id) DO UPDATE
       SET status = 'queued', attempts = 0, not_before = now(), failure = NULL, updated_at = now()
     WHERE {S}.ingestion_runs.status = 'failed';
END $$
-- @@
CREATE FUNCTION {S}.ingestion_on_task() RETURNS trigger LANGUAGE plpgsql {DEFINER} AS $$
BEGIN
    PERFORM {S}.enqueue_ingestion(NEW.tenant_id, NEW.id, NULL);
    RETURN NULL;
END $$
-- @@
CREATE FUNCTION {S}.ingestion_on_document() RETURNS trigger LANGUAGE plpgsql {DEFINER} AS $$
BEGIN
    PERFORM {S}.enqueue_ingestion(NEW.tenant_id, NEW.task_id, NEW.document_id);
    RETURN NULL;
END $$
-- @@
CREATE FUNCTION {S}.extraction_is_final() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'extractions are never changed or deleted'
        USING ERRCODE = 'check_violation';
END $$
-- @@
CREATE FUNCTION {S}.claim_ingestion(p_lease interval)
RETURNS TABLE (run_id uuid, lease uuid, tenant_id uuid, task_id uuid, document_id uuid)
LANGUAGE plpgsql {DEFINER} AS $$
BEGIN
    IF p_lease NOT BETWEEN interval '10 seconds' AND interval '1 hour' THEN
        RAISE EXCEPTION 'lease out of range' USING ERRCODE = 'check_violation';
    END IF;
    -- A worker that died on its last attempt leaves the run for a person to look at.
    UPDATE {S}.ingestion_runs r
       SET status = 'failed', failure = 'worker_lost', lease_token = NULL, updated_at = now()
     WHERE r.status = 'running' AND r.not_before < now() AND r.attempts >= {MAX_ATTEMPTS};
    RETURN QUERY
    UPDATE {S}.ingestion_runs r
       SET status = 'running', attempts = r.attempts + 1, lease_token = gen_random_uuid(),
           not_before = now() + p_lease, updated_at = now()
     WHERE r.id = (SELECT q.id FROM {S}.ingestion_runs q
                    WHERE q.status IN ('queued', 'running') AND q.not_before <= now()
                    ORDER BY q.created_at, q.id LIMIT 1 FOR UPDATE SKIP LOCKED)
    RETURNING r.id, r.lease_token, r.tenant_id, r.task_id, r.document_id;
END $$
-- @@
CREATE FUNCTION {S}.finish_ingestion(
    p_run uuid, p_lease uuid, p_status text, p_failure text, p_extraction jsonb) RETURNS text
LANGUAGE plpgsql {DEFINER} AS $$
DECLARE
    v_run record;
    v_id uuid;
    v_status text := p_status;
BEGIN
    SELECT * INTO v_run FROM {S}.ingestion_runs WHERE id = p_run FOR UPDATE;
    IF NOT FOUND OR v_run.status <> 'running' OR v_run.lease_token IS DISTINCT FROM p_lease THEN
        RAISE EXCEPTION 'this worker does not hold the run'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF p_status NOT IN ('awaiting_review', 'manual_entry', 'failed', 'retry')
       OR (p_status = 'awaiting_review') <> (p_extraction IS NOT NULL)
       OR (p_status = 'awaiting_review') = (p_failure IS NOT NULL) THEN
        RAISE EXCEPTION 'inconsistent result' USING ERRCODE = 'check_violation';
    END IF;
    IF p_status = 'retry' THEN
        v_status := CASE WHEN v_run.attempts >= {MAX_ATTEMPTS} THEN 'failed' ELSE 'queued' END;
    END IF;
    IF p_extraction IS NOT NULL THEN
        IF NOT EXISTS (SELECT 1 FROM {S}.documents d
                        WHERE d.tenant_id = v_run.tenant_id AND d.id = v_run.document_id
                          AND d.sha256 = p_extraction->>'document_sha256'
                          AND d.id = (p_extraction->>'document_id')::uuid) THEN
            RAISE EXCEPTION 'the extraction is not of this document'
                USING ERRCODE = 'check_violation';
        END IF;
        INSERT INTO {S}.extractions (tenant_id, run_id, document_id, document_sha256,
            idempotency_key, engine_id, engine_version, model, prompt_version, model_call_id,
            pages, doc_type, doc_type_confidence, flags)
        VALUES (v_run.tenant_id, v_run.id, v_run.document_id, p_extraction->>'document_sha256',
            p_extraction->>'idempotency_key', p_extraction->>'engine_id',
            p_extraction->>'engine_version', p_extraction->>'model',
            p_extraction->>'prompt_version', (p_extraction->>'model_call_id')::uuid,
            (p_extraction->>'pages')::int, p_extraction->>'doc_type',
            (p_extraction->>'doc_type_confidence')::numeric, p_extraction->'flags')
        RETURNING id INTO v_id;
        INSERT INTO {S}.extraction_fields (tenant_id, extraction_id, position, path, value, reading,
            confidence, source_text, page, bbox_x, bbox_y, bbox_w, bbox_h)
        SELECT v_run.tenant_id, v_id, f.n, f.v->>'path', f.v->>'value', f.v->>'reading',
               (f.v->>'confidence')::numeric, f.v->>'source_text', (f.v->>'page')::int,
               (f.v->'bbox'->>'x')::numeric, (f.v->'bbox'->>'y')::numeric,
               (f.v->'bbox'->>'w')::numeric, (f.v->'bbox'->>'h')::numeric
          FROM jsonb_array_elements(p_extraction->'fields') WITH ORDINALITY AS f(v, n);
    END IF;
    UPDATE {S}.ingestion_runs
       SET status = v_status, failure = p_failure, lease_token = NULL, updated_at = now(),
           not_before = CASE WHEN v_status = 'queued'
                             THEN now() + interval '30 seconds' * power(2, v_run.attempts - 1)
                             ELSE now() END
     WHERE id = p_run;
    PERFORM audit.append_event(v_run.tenant_id, 'agent', NULL, 'ingestion.' || v_status,
        'document', v_run.document_id::text, NULL,
        jsonb_build_object('run_id', p_run, 'task_id', v_run.task_id, 'attempt', v_run.attempts,
                           'failure', p_failure, 'extraction_id', v_id,
                           'model', p_extraction->>'model'));
    RETURN v_status;
END $$
"""


def upgrade() -> None:
    op.execute(
        f"""
        CREATE TABLE {S}.ingestion_runs (
            id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id    uuid NOT NULL,
            task_id      uuid NOT NULL,
            document_id  uuid NOT NULL,
            status       text NOT NULL DEFAULT 'queued',
            attempts     integer NOT NULL DEFAULT 0,
            not_before   timestamptz NOT NULL DEFAULT now(),
            lease_token  uuid NULL,
            failure      text NULL,
            created_at   timestamptz NOT NULL DEFAULT now(),
            updated_at   timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_ingestion_runs_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_ingestion_runs_document UNIQUE (tenant_id, task_id, document_id),
            CONSTRAINT fk_ingestion_runs_task FOREIGN KEY (tenant_id, task_id)
                REFERENCES {S}.tasks (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT fk_ingestion_runs_document FOREIGN KEY (tenant_id, document_id)
                REFERENCES {S}.documents (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT ck_ingestion_runs_status CHECK (status IN (
                'queued', 'running', 'awaiting_review', 'manual_entry', 'failed')),
            CONSTRAINT ck_ingestion_runs_lease CHECK (
                (status = 'running') = (lease_token IS NOT NULL)),
            CONSTRAINT ck_ingestion_runs_failure CHECK (length(failure) <= 200)
        )
        """
    )
    op.execute(
        f"CREATE INDEX ix_ingestion_runs_due ON {S}.ingestion_runs (not_before) "
        "WHERE status IN ('queued', 'running')"
    )
    op.execute(
        f"""
        CREATE TABLE {S}.extractions (
            id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id            uuid NOT NULL,
            run_id               uuid NOT NULL,
            document_id          uuid NOT NULL,
            document_sha256      char(64) NOT NULL,
            idempotency_key      char(64) NOT NULL,
            engine_id            text NOT NULL,
            engine_version       text NOT NULL,
            model                text NOT NULL,
            prompt_version       text NOT NULL,
            model_call_id        uuid NOT NULL,
            pages                integer NOT NULL,
            doc_type             text NOT NULL,
            doc_type_confidence  numeric(5,4) NOT NULL,
            flags                jsonb NOT NULL,
            created_at           timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_extractions_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_extractions_run UNIQUE (run_id),
            CONSTRAINT fk_extractions_run FOREIGN KEY (tenant_id, run_id)
                REFERENCES {S}.ingestion_runs (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT fk_extractions_document FOREIGN KEY (tenant_id, document_id)
                REFERENCES {S}.documents (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT ck_extractions_pages CHECK (pages >= 1),
            CONSTRAINT ck_extractions_confidence CHECK (doc_type_confidence BETWEEN 0 AND 1),
            CONSTRAINT ck_extractions_flags CHECK (jsonb_typeof(flags) = 'array')
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE {S}.extraction_fields (
            id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id      uuid NOT NULL,
            extraction_id  uuid NOT NULL,
            position       integer NOT NULL,
            path           text NOT NULL,
            value          text NOT NULL,
            reading        text NOT NULL,
            confidence     numeric(5,4) NULL,
            source_text    text NOT NULL,
            page           integer NOT NULL,
            bbox_x         numeric(9,8) NOT NULL,
            bbox_y         numeric(9,8) NOT NULL,
            bbox_w         numeric(9,8) NOT NULL,
            bbox_h         numeric(9,8) NOT NULL,
            CONSTRAINT uq_extraction_fields_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_extraction_fields_path UNIQUE (extraction_id, path),
            CONSTRAINT fk_extraction_fields_extraction FOREIGN KEY (tenant_id, extraction_id)
                REFERENCES {S}.extractions (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT ck_extraction_fields_reading CHECK (
                reading IN ('agreed', 'rules_only', 'model_only', 'conflict')),
            CONSTRAINT ck_extraction_fields_confidence CHECK (confidence BETWEEN 0 AND 1),
            CONSTRAINT ck_extraction_fields_evidence CHECK (
                page >= 1 AND length(btrim(source_text)) > 0
                AND bbox_x BETWEEN 0 AND 1 AND bbox_y BETWEEN 0 AND 1
                AND bbox_w BETWEEN 0 AND 1 AND bbox_h BETWEEN 0 AND 1)
        )
        """
    )
    for statement in FUNCTIONS.split("\n-- @@\n"):
        op.execute(statement)
    op.execute(
        f"CREATE TRIGGER trg_tasks_ingestion AFTER UPDATE OF state ON {S}.tasks FOR EACH ROW "
        "WHEN (NEW.state = 'in_escrow' AND OLD.state IS DISTINCT FROM NEW.state) "
        f"EXECUTE FUNCTION {S}.ingestion_on_task()"
    )
    op.execute(
        f"CREATE TRIGGER trg_task_documents_ingestion AFTER INSERT ON {S}.task_documents "
        f"FOR EACH ROW EXECUTE FUNCTION {S}.ingestion_on_document()"
    )
    for table in ("extractions", "extraction_fields"):
        op.execute(
            f"CREATE TRIGGER trg_{table}_final BEFORE UPDATE OR DELETE ON {S}.{table} "
            f"FOR EACH ROW EXECUTE FUNCTION {S}.extraction_is_final()"
        )
    for table in TABLES:
        op.execute(f"GRANT SELECT ON {S}.{table} TO azinco_app, azinco_audit, azinco_readonly")
        op.execute(f"ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_isolation ON {S}.{table} FOR ALL "
            f"USING (tenant_id = {S}.current_tenant_id()) "
            f"WITH CHECK (tenant_id = {S}.current_tenant_id())"
        )
        # The functions above run as the owner and take the tenant from the run itself.
        op.execute(
            f"CREATE POLICY {table}_functions ON {S}.{table} FOR ALL TO azinco_migrator "
            "USING (true) WITH CHECK (true)"
        )
    op.execute(
        f"CREATE POLICY documents_ingestion ON {S}.documents FOR SELECT TO azinco_migrator "
        "USING (true)"
    )
    for fn in (
        "enqueue_ingestion(uuid, uuid, uuid)",
        "ingestion_on_task()",
        "ingestion_on_document()",
        "claim_ingestion(interval)",
        "finish_ingestion(uuid, uuid, text, text, jsonb)",
    ):
        op.execute(f"REVOKE ALL ON FUNCTION {S}.{fn} FROM PUBLIC")
    for fn in ("claim_ingestion(interval)", "finish_ingestion(uuid, uuid, text, text, jsonb)"):
        op.execute(f"GRANT EXECUTE ON FUNCTION {S}.{fn} TO azinco_worker")


def downgrade() -> None:
    op.execute(f"DROP TRIGGER trg_tasks_ingestion ON {S}.tasks")
    op.execute(f"DROP TRIGGER trg_task_documents_ingestion ON {S}.task_documents")
    op.execute(f"DROP POLICY documents_ingestion ON {S}.documents")
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE {S}.{table}")
    for fn in (
        "finish_ingestion(uuid, uuid, text, text, jsonb)",
        "claim_ingestion(interval)",
        "ingestion_on_document()",
        "ingestion_on_task()",
        "enqueue_ingestion(uuid, uuid, uuid)",
        "extraction_is_final()",
    ):
        op.execute(f"DROP FUNCTION {S}.{fn}")

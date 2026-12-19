"""Client risk assessments.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-19

Phase 1, Step 1.3c. Sources: Base Standard §9.6 (client acceptance, risk rating), §8.7 (decisions
by named, qualified people, never by an agent), §12 (audit, tenant isolation); KYC Policy v1.1 s3
(RISK-01 scoring, RISK-02 review frequency and second reviewer, RISK-03 mandatory escalations);
ADR-0022.

`app.risk_assessments` keeps every assessment: the risk pack (id, version, SHA-256), the
reviewer's answers and flags, each factor's points, the total, the score band, the mandatory
escalations, the final band and the next review date. The figures are computed by the API's
deterministic engine and never change after insert.

`app.risk_assessment_guard()` enforces the life cycle:

    prepared ──confirm──▶ confirmed ──▶ superseded
        └────────────────────────────▶ superseded

* only a reviewer of the client prepares or confirms; the database takes both people from
  the session, never from the request;
* an incomplete assessment (a factor not assessed) cannot be confirmed;
* a HIGH final band needs a second reviewer (role `second_reviewer`) who did not prepare it;
* an assessment cannot be confirmed once the checklist it was based on has been superseded;
* confirming sets `next_review_due` from the band's review period.
"""

from __future__ import annotations

from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels = None
depends_on = None

S = "app"
DEFINER = "SECURITY DEFINER SET search_path = pg_catalog, public, app"
BANDS = "'low', 'medium', 'high'"

FUNCTIONS = f"""
-- Does `p_user` hold one of `p_roles` in `p_tenant` (active human account)?
CREATE OR REPLACE FUNCTION {S}.tenant_user_has_role(p_tenant uuid, p_user uuid, p_roles text[])
RETURNS boolean LANGUAGE sql STABLE {DEFINER} AS $$
    SELECT EXISTS (
        SELECT 1 FROM {S}.tenant_memberships m JOIN {S}.users u ON u.id = m.user_id
         WHERE m.tenant_id = p_tenant AND m.user_id = p_user
           AND m.role::text = ANY (p_roles)
           AND u.status = 'active' AND u.user_type <> 'system')
$$
-- @@
CREATE OR REPLACE FUNCTION {S}.risk_assessment_guard() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
DECLARE
    v_user uuid := {S}.current_user_id();
    v_open boolean;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'risk assessments are kept, not deleted'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF v_user IS NULL OR NOT {S}.tenant_user_has_role(
            coalesce(NEW.tenant_id, OLD.tenant_id), v_user,
            ARRAY['reviewer', 'second_reviewer']) THEN
        RAISE EXCEPTION 'only a reviewer of this client assesses risk'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'prepared' THEN
            RAISE EXCEPTION 'an assessment starts as prepared' USING ERRCODE = 'check_violation';
        END IF;
        NEW.prepared_by := v_user;
        NEW.prepared_at := clock_timestamp();
        NEW.confirmed_by := NULL;
        NEW.confirmed_at := NULL;
        NEW.next_review_due := NULL;
        RETURN NEW;
    END IF;
    IF OLD.status = 'prepared' AND NEW.status = 'confirmed' THEN
        IF OLD.incomplete THEN
            RAISE EXCEPTION 'every factor must be assessed before confirmation'
                USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.checklist_id IS NOT NULL THEN
            SELECT c.status = 'open' INTO v_open FROM {S}.kyc_checklists c
             WHERE c.id = OLD.checklist_id;
            IF NOT coalesce(v_open, false) THEN
                RAISE EXCEPTION 'the KYC checklist behind this assessment has been replaced'
                    USING ERRCODE = 'check_violation';
            END IF;
        END IF;
        IF OLD.needs_second_reviewer THEN
            IF NOT {S}.tenant_user_has_role(OLD.tenant_id, v_user, ARRAY['second_reviewer']) THEN
                RAISE EXCEPTION 'a high-risk assessment is confirmed by a second reviewer'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            IF v_user = OLD.prepared_by THEN
                RAISE EXCEPTION 'the second reviewer cannot be the person who prepared it'
                    USING ERRCODE = 'check_violation';
            END IF;
        END IF;
        NEW.confirmed_by := v_user;
        NEW.confirmed_at := clock_timestamp();
        NEW.next_review_due := ((NEW.confirmed_at AT TIME ZONE 'UTC')::date
                                + make_interval(months => OLD.review_months))::date;
    ELSIF OLD.status IN ('prepared', 'confirmed') AND NEW.status = 'superseded' THEN
        NEW.superseded_at := clock_timestamp();
    ELSE
        RAISE EXCEPTION 'assessment status % cannot become %', OLD.status, NEW.status
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$
"""


def upgrade() -> None:
    op.execute(
        f"""
        CREATE TABLE {S}.risk_assessments (
            id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id             uuid NOT NULL REFERENCES {S}.tenants(id) ON DELETE CASCADE,
            checklist_id          uuid NULL,
            pack_id               text NOT NULL,
            pack_version          text NOT NULL,
            pack_sha256           char(64) NOT NULL CHECK (pack_sha256 ~ '^[0-9a-f]{{64}}$'),
            answers               jsonb NOT NULL CHECK (jsonb_typeof(answers) = 'object'),
            flags                 text[] NOT NULL DEFAULT '{{}}',
            factor_scores         jsonb NOT NULL CHECK (jsonb_typeof(factor_scores) = 'array'),
            total                 int NOT NULL CHECK (total BETWEEN 0 AND 100),
            score_band            text NOT NULL CHECK (score_band IN ({BANDS})),
            escalations           text[] NOT NULL DEFAULT '{{}}',
            final_band            text NOT NULL CHECK (final_band IN ({BANDS})),
            incomplete            boolean NOT NULL,
            prohibited            boolean NOT NULL,
            review_months         int NOT NULL CHECK (review_months BETWEEN 1 AND 60),
            needs_second_reviewer boolean NOT NULL,
            production_ready      boolean NOT NULL,
            rationale             text NOT NULL
                                  CHECK (length(btrim(rationale)) BETWEEN 10 AND 2000),
            status                text NOT NULL DEFAULT 'prepared'
                                  CHECK (status IN ('prepared', 'confirmed', 'superseded')),
            prepared_by           uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            prepared_at           timestamptz NOT NULL DEFAULT now(),
            confirmed_by          uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            confirmed_at          timestamptz NULL,
            next_review_due       date NULL,
            superseded_at         timestamptz NULL,
            CONSTRAINT fk_risk_assessments_checklist FOREIGN KEY (tenant_id, checklist_id)
                REFERENCES {S}.kyc_checklists (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT ck_risk_assessments_final_not_below_score CHECK (
                array_position(ARRAY[{BANDS}], final_band)
                >= array_position(ARRAY[{BANDS}], score_band)),
            CONSTRAINT ck_risk_assessments_prohibited_is_high CHECK (
                NOT prohibited OR final_band = 'high'),
            CONSTRAINT ck_risk_assessments_escalated_is_high CHECK (
                cardinality(escalations) = 0 OR final_band = 'high'),
            CONSTRAINT ck_risk_assessments_second_reviewer_high CHECK (
                NOT needs_second_reviewer OR final_band = 'high'),
            CONSTRAINT ck_risk_assessments_confirmation_recorded CHECK (
                status <> 'confirmed' OR (confirmed_by IS NOT NULL AND confirmed_at IS NOT NULL
                                          AND next_review_due IS NOT NULL AND NOT incomplete)),
            CONSTRAINT ck_risk_assessments_four_eyes CHECK (
                NOT needs_second_reviewer OR confirmed_by IS NULL
                OR confirmed_by <> prepared_by)
        )
        """
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_risk_assessments_one_prepared ON {S}.risk_assessments "
        "(tenant_id) WHERE status = 'prepared'"
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_risk_assessments_one_confirmed ON {S}.risk_assessments "
        "(tenant_id) WHERE status = 'confirmed'"
    )
    for statement in FUNCTIONS.split("\n-- @@\n"):
        op.execute(statement)
    op.execute(
        f"CREATE TRIGGER trg_risk_assessments_guard BEFORE INSERT OR UPDATE OR DELETE "
        f"ON {S}.risk_assessments FOR EACH ROW EXECUTE FUNCTION {S}.risk_assessment_guard()"
    )
    op.execute(f"GRANT SELECT, INSERT ON {S}.risk_assessments TO azinco_app")
    op.execute(f"GRANT UPDATE (status) ON {S}.risk_assessments TO azinco_app")
    op.execute(
        f"GRANT SELECT ON {S}.risk_assessments TO azinco_worker, azinco_audit, azinco_readonly"
    )
    op.execute(f"ALTER TABLE {S}.risk_assessments ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {S}.risk_assessments FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY risk_assessments_isolation ON {S}.risk_assessments FOR ALL "
        f"USING (tenant_id = {S}.current_tenant_id()) "
        f"WITH CHECK (tenant_id = {S}.current_tenant_id())"
    )
    op.execute(f"REVOKE ALL ON FUNCTION {S}.tenant_user_has_role(uuid, uuid, text[]) FROM PUBLIC")


def downgrade() -> None:
    op.execute(f"DROP TABLE {S}.risk_assessments")
    op.execute(f"DROP FUNCTION {S}.risk_assessment_guard()")
    op.execute(f"DROP FUNCTION {S}.tenant_user_has_role(uuid, uuid, text[])")

"""Jurisdictions, engagements and the client's e-acceptance of the engagement letter.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-20

Phase 1, Step 1.4. Sources: Base Standard §3 (delivery modes; Mode A only where licensed and
authorised), §9.1 (engagement letter signed before work starts), §9.3 (payment model chosen by
the Platform Admin and written into the letter), §5.3 (funds handling: Option A ledger by
default, Option B segregated disabled until approved), §9.6 (acceptance before work), §8.7
(named people, never an agent), §12 (audit, tenant isolation); ADR-0025.

* `app.jurisdictions`: platform reference data. `filing_enabled` (Mode A) and
  `option_b_enabled` (segregated client funds) start FALSE everywhere; nothing in the runtime
  can switch them on (Step 1.15 adds the approval-gated admin path).
* `app.engagements`: what the Platform Admin offers one client: services, period, delivery mode,
  payment model and its terms, funds handling, the letter text and its SHA-256, the template it
  came from, and the acceptance decision it rests on. Status: issued -> accepted (by the client's
  signature) | withdrawn | superseded; accepted -> superseded | terminated.
* `app.engagement_signatures`: the client owner's e-acceptance: name, title, time, a hash of the
  IP address and of the browser, the letter hash they saw, both consents, and a signature hash
  computed by the database. Never changed or deleted.
* `app.engagement_in_force(tenant)`: an accepted engagement exists and the client is still
  accepted (Step 1.5 uses it).
* `app.platform_client_overview()`: the client list for platform administrators only.
* Policy ENG-01 (engagement letter template) is added to the register as a draft naming
  template v1 and its SHA-256; counsel and the founder approve it.

The database refuses, whatever the API does:
  - an engagement not issued by a platform administrator;
  - an engagement for a client whose current acceptance decision is not `accepted`, or that
    names another decision;
  - Mode A while the jurisdiction's `filing_enabled` is false;
  - segregated funds while the jurisdiction's `option_b_enabled` is false;
  - a letter whose stored SHA-256 is not the SHA-256 of its text;
  - a signature by anyone but a client owner, on a letter that is not the issued one, is
    expired, or has a different hash, or after the client's acceptance changed.
"""

from __future__ import annotations

import json

from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels = None
depends_on = None

S = "app"
DEFINER = "SECURITY DEFINER SET search_path = pg_catalog, public, app"
TEMPLATE_SHA256 = "c3385336f64d9afebacdea569b808201ff850aac325753a34155a01f02d4925b"
SERVICES = (
    "'bookkeeping', 'bank_reconciliation', 'management_reports', 'financial_statements', "
    "'payroll_records', 'sales_tax_records', 'income_tax_records'"
)
JURISDICTIONS = (
    ("PK", "Pakistan"),
    ("GB", "United Kingdom"),
    ("US", "United States"),
    ("CA", "Canada"),
    ("AU", "Australia"),
)
PLATFORM_ADMIN = (
    f"EXISTS (SELECT 1 FROM {S}.platform_roles pr "
    f"WHERE pr.user_id = {S}.current_user_id() AND pr.role = 'platform_admin')"
)

FUNCTIONS = f"""
CREATE OR REPLACE FUNCTION {S}.is_platform_admin() RETURNS boolean
LANGUAGE sql STABLE {DEFINER} AS $$
    SELECT {PLATFORM_ADMIN}
$$
-- @@
CREATE OR REPLACE FUNCTION {S}.engagement_guard() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
DECLARE
    v_user uuid := {S}.current_user_id();
    v_j record;
    v_sig record;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'engagements are kept, not deleted'
            USING ERRCODE = 'insufficient_privilege';
    END IF;

    IF TG_OP = 'UPDATE' THEN
        IF OLD.status = 'issued' AND NEW.status = 'accepted' THEN
            -- Only through the client's signature (the trigger on engagement_signatures).
            SELECT s.id, s.signed_at INTO v_sig FROM {S}.engagement_signatures s
             WHERE s.engagement_id = OLD.id;
            IF NOT FOUND OR pg_trigger_depth() < 2 THEN
                RAISE EXCEPTION 'an engagement is accepted only by the client''s signature'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            NEW.signature_id := v_sig.id;
            NEW.accepted_at := v_sig.signed_at;
        ELSIF OLD.status = 'accepted' AND NEW.status = 'superseded' THEN
            IF pg_trigger_depth() < 2 THEN
                RAISE EXCEPTION 'an accepted engagement is superseded only by a newly accepted one'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            NEW.ended_at := clock_timestamp();
        ELSIF OLD.status = 'issued' AND NEW.status = 'superseded' THEN
            IF NOT {S}.is_platform_admin() THEN
                RAISE EXCEPTION 'only a platform administrator replaces an offer'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            NEW.ended_by := v_user;
            NEW.ended_at := clock_timestamp();
        ELSIF (OLD.status = 'issued' AND NEW.status = 'withdrawn')
           OR (OLD.status = 'accepted' AND NEW.status = 'terminated') THEN
            IF NOT {S}.is_platform_admin() THEN
                RAISE EXCEPTION 'only a platform administrator withdraws or ends an engagement'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            IF length(btrim(coalesce(NEW.end_reason, ''))) < 10 THEN
                RAISE EXCEPTION 'give the reason' USING ERRCODE = 'check_violation';
            END IF;
            NEW.ended_by := v_user;
            NEW.ended_at := clock_timestamp();
        ELSE
            RAISE EXCEPTION 'an engagement cannot go from % to %', OLD.status, NEW.status
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    -- INSERT: a new offer.
    IF v_user IS NULL OR NOT {S}.is_platform_admin() THEN
        RAISE EXCEPTION 'only a platform administrator issues an engagement'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.status <> 'issued' THEN
        RAISE EXCEPTION 'an engagement starts as issued' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.jurisdiction IS DISTINCT FROM (SELECT t.home_jurisdiction FROM {S}.tenants t
                                           WHERE t.id = NEW.tenant_id) THEN
        RAISE EXCEPTION 'the engagement is for the client''s own jurisdiction'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT j.filing_enabled, j.option_b_enabled INTO v_j FROM {S}.jurisdictions j
     WHERE j.code = NEW.jurisdiction;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'jurisdiction % is not set up', NEW.jurisdiction
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.delivery_mode = 'mode_a' AND NOT v_j.filing_enabled THEN
        RAISE EXCEPTION 'Mode A (Prepare and File) is disabled for %', NEW.jurisdiction
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.funds_handling = 'segregated' AND NOT v_j.option_b_enabled THEN
        RAISE EXCEPTION 'segregated client funds (Option B) are disabled for %', NEW.jurisdiction
            USING ERRCODE = 'check_violation';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM {S}.client_acceptance_decisions d
                    WHERE d.id = NEW.acceptance_decision_id AND d.tenant_id = NEW.tenant_id
                      AND d.status = 'current' AND d.decision = 'accepted') THEN
        RAISE EXCEPTION 'the client''s current acceptance decision must be accepted'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.letter_sha256 <> encode(sha256(convert_to(NEW.letter_text, 'UTF8')), 'hex') THEN
        RAISE EXCEPTION 'the letter hash does not match its text'
            USING ERRCODE = 'check_violation';
    END IF;
    NEW.issued_by := v_user;
    SELECT u.display_name INTO NEW.issued_by_name FROM {S}.users u WHERE u.id = v_user;
    NEW.issued_at := clock_timestamp();
    NEW.offer_expires_at := NEW.issued_at + interval '30 days';
    NEW.signature_id := NULL;
    NEW.accepted_at := NULL;
    NEW.ended_by := NULL;
    NEW.ended_at := NULL;
    NEW.end_reason := NULL;
    UPDATE {S}.engagements SET status = 'superseded'
     WHERE tenant_id = NEW.tenant_id AND status = 'issued';
    RETURN NEW;
END $$
-- @@
CREATE OR REPLACE FUNCTION {S}.engagement_signature_guard() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
DECLARE
    v_user uuid := {S}.current_user_id();
    v_e record;
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'signatures are never changed or deleted'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF v_user IS NULL OR NOT {S}.tenant_user_has_role(NEW.tenant_id, v_user,
                                                       ARRAY['client_owner']) THEN
        RAISE EXCEPTION 'only an owner of the client accepts the engagement letter'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT e.status, e.offer_expires_at, e.letter_sha256, e.acceptance_decision_id
      INTO v_e FROM {S}.engagements e
     WHERE e.id = NEW.engagement_id AND e.tenant_id = NEW.tenant_id FOR UPDATE;
    IF NOT FOUND OR v_e.status <> 'issued' THEN
        RAISE EXCEPTION 'this engagement letter is not open for acceptance'
            USING ERRCODE = 'check_violation';
    END IF;
    IF v_e.offer_expires_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'this engagement letter has expired; ask for a new one'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.letter_sha256 <> v_e.letter_sha256 THEN
        RAISE EXCEPTION 'the letter you accepted is not the one issued'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM {S}.client_acceptance_decisions d
                    WHERE d.id = v_e.acceptance_decision_id AND d.status = 'current'
                      AND d.decision = 'accepted') THEN
        RAISE EXCEPTION 'the client''s acceptance changed after the letter was issued'
            USING ERRCODE = 'check_violation';
    END IF;
    NEW.signer_user_id := v_user;
    NEW.signed_at := clock_timestamp();
    NEW.signature_sha256 := encode(sha256(convert_to(
        NEW.letter_sha256 || '|' || v_user::text || '|' || NEW.signer_name || '|'
        || NEW.signer_title || '|' || to_char(NEW.signed_at AT TIME ZONE 'UTC',
                                              'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
        'UTF8')), 'hex');
    RETURN NEW;
END $$
-- @@
CREATE OR REPLACE FUNCTION {S}.engagement_signed() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
BEGIN
    UPDATE {S}.engagements SET status = 'superseded'
     WHERE tenant_id = NEW.tenant_id AND status = 'accepted';
    UPDATE {S}.engagements SET status = 'accepted' WHERE id = NEW.engagement_id;
    UPDATE {S}.tenants SET status = 'active', updated_at = now()
     WHERE id = NEW.tenant_id AND status = 'onboarding';
    RETURN NULL;
END $$
-- @@
CREATE OR REPLACE FUNCTION {S}.engagement_in_force(p_tenant uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY INVOKER SET search_path = pg_catalog, public, app AS $$
    SELECT EXISTS (SELECT 1 FROM {S}.engagements e
                    WHERE e.tenant_id = p_tenant AND e.status = 'accepted')
       AND {S}.client_accepted(p_tenant)
$$
-- @@
CREATE OR REPLACE FUNCTION {S}.platform_client_overview()
RETURNS TABLE (tenant_id uuid, name text, jurisdiction char(2), tenant_status text,
               created_at timestamptz, acceptance text, engagement text)
LANGUAGE plpgsql STABLE {DEFINER} AS $$
BEGIN
    IF NOT {S}.is_platform_admin() THEN
        RAISE EXCEPTION 'platform administrators only' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN QUERY
    SELECT t.id, t.name::text, t.home_jurisdiction::char(2), t.status::text, t.created_at,
           coalesce((SELECT CASE d.decision WHEN 'accepted' THEN 'accepted'
                                            ELSE 'not_accepted' END
                       FROM {S}.client_acceptance_decisions d
                      WHERE d.tenant_id = t.id AND d.status = 'current'), 'pending'),
           coalesce((SELECT e.status FROM {S}.engagements e
                      WHERE e.tenant_id = t.id AND e.status IN ('accepted', 'issued')
                      ORDER BY (e.status = 'accepted') DESC LIMIT 1), 'none')
      FROM {S}.tenants t
     ORDER BY t.created_at DESC
     LIMIT 500;
END $$
"""


def upgrade() -> None:
    op.execute(
        f"""
        CREATE TABLE {S}.jurisdictions (
            code             char(2) PRIMARY KEY CHECK (code ~ '^[A-Z]{{2}}$'),
            name             text NOT NULL CHECK (length(btrim(name)) BETWEEN 2 AND 100),
            filing_enabled   boolean NOT NULL DEFAULT false,
            option_b_enabled boolean NOT NULL DEFAULT false,
            created_at       timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    values = ", ".join(f"('{c}', '{n}')" for c, n in JURISDICTIONS)
    op.execute(f"INSERT INTO {S}.jurisdictions (code, name) VALUES {values}")

    op.execute(
        f"""
        CREATE TABLE {S}.engagements (
            id                     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id              uuid NOT NULL REFERENCES {S}.tenants(id) ON DELETE CASCADE,
            status                 text NOT NULL DEFAULT 'issued'
                                   CHECK (status IN ('issued', 'accepted', 'withdrawn',
                                                     'superseded', 'terminated')),
            jurisdiction           char(2) NOT NULL REFERENCES {S}.jurisdictions(code),
            acceptance_decision_id uuid NOT NULL
                                   REFERENCES {S}.client_acceptance_decisions(id)
                                   ON DELETE RESTRICT,
            services               text[] NOT NULL
                                   CHECK (cardinality(services) BETWEEN 1 AND 7
                                          AND services <@ ARRAY[{SERVICES}]::text[]),
            period_start           date NOT NULL,
            period_end             date NOT NULL,
            delivery_mode          text NOT NULL
                                   CHECK (delivery_mode IN ('mode_a', 'mode_b', 'mode_c',
                                                            'mode_d')),
            payment_model          text NOT NULL
                                   CHECK (payment_model IN ('advance_balance',
                                                            'pay_on_completion', 'retainer')),
            funds_handling         text NOT NULL DEFAULT 'ledger'
                                   CHECK (funds_handling IN ('ledger', 'segregated')),
            fee_currency           char(3) NOT NULL CHECK (fee_currency ~ '^[A-Z]{{3}}$'),
            terms                  jsonb NOT NULL CHECK (jsonb_typeof(terms) = 'object'),
            template_id            text NOT NULL,
            template_version       text NOT NULL,
            template_sha256        char(64) NOT NULL CHECK (template_sha256 ~ '^[0-9a-f]{{64}}$'),
            letter_text            text NOT NULL
                                   CHECK (length(letter_text) BETWEEN 100 AND 100000),
            letter_sha256          char(64) NOT NULL CHECK (letter_sha256 ~ '^[0-9a-f]{{64}}$'),
            production_ready       boolean NOT NULL,
            basis                  jsonb NOT NULL DEFAULT '{{}}'::jsonb
                                   CHECK (jsonb_typeof(basis) = 'object'),
            issued_by              uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            issued_by_name         text NULL,
            issued_at              timestamptz NOT NULL DEFAULT now(),
            offer_expires_at       timestamptz NOT NULL DEFAULT now(),
            signature_id           uuid NULL,
            accepted_at            timestamptz NULL,
            ended_by               uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            ended_at               timestamptz NULL,
            end_reason             text NULL
                                   CHECK (end_reason IS NULL OR length(end_reason) <= 2000),
            CONSTRAINT uq_engagements_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT ck_engagements_period CHECK (
                period_end >= period_start AND period_end <= period_start + 1098)
        )
        """
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_engagements_one_issued ON {S}.engagements (tenant_id) "
        "WHERE status = 'issued'"
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_engagements_one_accepted ON {S}.engagements (tenant_id) "
        "WHERE status = 'accepted'"
    )

    op.execute(
        f"""
        CREATE TABLE {S}.engagement_signatures (
            id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id        uuid NOT NULL,
            engagement_id    uuid NOT NULL,
            signer_user_id   uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            signer_name      text NOT NULL CHECK (length(btrim(signer_name)) BETWEEN 2 AND 100),
            signer_title     text NOT NULL CHECK (length(btrim(signer_title)) BETWEEN 2 AND 100),
            letter_sha256    char(64) NOT NULL CHECK (letter_sha256 ~ '^[0-9a-f]{{64}}$'),
            consent_terms    boolean NOT NULL CHECK (consent_terms),
            consent_ai       boolean NOT NULL CHECK (consent_ai),
            ip_hash          text NOT NULL CHECK (ip_hash ~ '^sha256:[0-9a-f]{{64}}$'),
            user_agent_hash  text NOT NULL CHECK (user_agent_hash ~ '^sha256:[0-9a-f]{{64}}$'),
            signed_at        timestamptz NOT NULL DEFAULT now(),
            signature_sha256 char(64) NOT NULL DEFAULT repeat('0', 64)
                             CHECK (signature_sha256 ~ '^[0-9a-f]{{64}}$'),
            CONSTRAINT uq_engagement_signatures_engagement_id UNIQUE (engagement_id),
            CONSTRAINT fk_engagement_signatures_engagement FOREIGN KEY (tenant_id, engagement_id)
                REFERENCES {S}.engagements (tenant_id, id) ON DELETE RESTRICT
        )
        """
    )
    op.execute(
        f"ALTER TABLE {S}.engagements ADD CONSTRAINT fk_engagements_signature "
        f"FOREIGN KEY (signature_id) REFERENCES {S}.engagement_signatures(id) "
        "ON DELETE RESTRICT"
    )

    for statement in FUNCTIONS.split("\n-- @@\n"):
        op.execute(statement)
    op.execute(
        f"CREATE TRIGGER trg_engagements_guard BEFORE INSERT OR UPDATE OR DELETE "
        f"ON {S}.engagements FOR EACH ROW EXECUTE FUNCTION {S}.engagement_guard()"
    )
    op.execute(
        f"CREATE TRIGGER trg_engagement_signatures_guard BEFORE INSERT OR UPDATE OR DELETE "
        f"ON {S}.engagement_signatures FOR EACH ROW "
        f"EXECUTE FUNCTION {S}.engagement_signature_guard()"
    )
    op.execute(
        f"CREATE TRIGGER trg_engagement_signed AFTER INSERT ON {S}.engagement_signatures "
        f"FOR EACH ROW EXECUTE FUNCTION {S}.engagement_signed()"
    )

    # Reference data: everyone reads; nobody in the runtime writes.
    op.execute(
        f"GRANT SELECT ON {S}.jurisdictions TO azinco_app, azinco_worker, azinco_audit, "
        "azinco_readonly"
    )
    op.execute(f"ALTER TABLE {S}.jurisdictions ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {S}.jurisdictions FORCE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY jurisdictions_read_all ON {S}.jurisdictions FOR SELECT USING (true)")

    op.execute(f"GRANT SELECT, INSERT ON {S}.engagements TO azinco_app")
    op.execute(f"GRANT UPDATE (status, end_reason) ON {S}.engagements TO azinco_app")
    op.execute(f"GRANT SELECT, INSERT ON {S}.engagement_signatures TO azinco_app")
    for table in ("engagements", "engagement_signatures"):
        op.execute(f"GRANT SELECT ON {S}.{table} TO azinco_worker, azinco_audit, azinco_readonly")
        op.execute(f"ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_isolation ON {S}.{table} FOR ALL "
            f"USING (tenant_id = {S}.current_tenant_id()) "
            f"WITH CHECK (tenant_id = {S}.current_tenant_id())"
        )
    # The client overview (SECURITY DEFINER, platform administrators only) reads across
    # clients, like the authentication functions read users (migration 0003).
    for table, policy in (
        ("tenants", "tenants_platform_overview"),
        ("client_acceptance_decisions", "acceptance_platform_overview"),
        ("engagements", "engagements_platform_overview"),
    ):
        op.execute(
            f"CREATE POLICY {policy} ON {S}.{table} FOR SELECT TO azinco_migrator USING (true)"
        )

    for fn in ("engagement_in_force(uuid)", "platform_client_overview()", "is_platform_admin()"):
        op.execute(f"REVOKE ALL ON FUNCTION {S}.{fn} FROM PUBLIC")
    op.execute(
        f"GRANT EXECUTE ON FUNCTION {S}.engagement_in_force(uuid) TO azinco_app, azinco_worker"
    )
    op.execute(f"GRANT EXECUTE ON FUNCTION {S}.platform_client_overview() TO azinco_app")
    op.execute(f"GRANT EXECUTE ON FUNCTION {S}.is_platform_admin() TO azinco_app")

    # Policy ENG-01: the letter template, for counsel and the founder to approve.
    content = json.dumps(
        {
            "letter_template": {
                "id": "azinco-engagement-letter",
                "version": "v1",
                "sha256": TEMPLATE_SHA256,
            }
        },
        sort_keys=True,
    )
    # The register forces row-level security (officers only); the migration owner seeds it with
    # forcing switched off for the moment, as migration 0014 seeded before switching it on.
    for table in ("policies", "policy_versions"):
        op.execute(f"ALTER TABLE {S}.{table} NO FORCE ROW LEVEL SECURITY")
    op.execute(
        f"WITH p AS (INSERT INTO {S}.policies (code, area, title) VALUES ('ENG-01', 'legal', "
        "'Engagement letter template') RETURNING id) "
        f"INSERT INTO {S}.policy_versions (policy_id, version, content, source_ref, "
        f"required_approvals, change_note) SELECT p.id, 1, '{content}'::jsonb, "
        "'Base Standard 9.1, 9.3, 9.4, 9.5, 5.3 and Appendix A', "
        "ARRAY['counsel', 'founder']::text[], "
        "'Initial draft: engagement letter template v1' FROM p"
    )
    for table in ("policies", "policy_versions"):
        op.execute(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    for table in ("policies", "policy_versions"):
        op.execute(f"ALTER TABLE {S}.{table} NO FORCE ROW LEVEL SECURITY")
    op.execute(
        f"DELETE FROM {S}.policy_versions WHERE policy_id = "
        f"(SELECT id FROM {S}.policies WHERE code = 'ENG-01')"
    )
    op.execute(f"DELETE FROM {S}.policies WHERE code = 'ENG-01'")
    for table in ("policies", "policy_versions"):
        op.execute(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
    op.execute(f"DROP POLICY IF EXISTS tenants_platform_overview ON {S}.tenants")
    op.execute(
        f"DROP POLICY IF EXISTS acceptance_platform_overview ON {S}.client_acceptance_decisions"
    )
    op.execute(f"DROP FUNCTION {S}.platform_client_overview()")
    op.execute(f"DROP FUNCTION {S}.engagement_in_force(uuid)")
    op.execute(f"ALTER TABLE {S}.engagements DROP CONSTRAINT fk_engagements_signature")
    op.execute(f"DROP TABLE {S}.engagement_signatures")
    op.execute(f"DROP TABLE {S}.engagements")
    op.execute(f"DROP FUNCTION {S}.engagement_signed()")
    op.execute(f"DROP FUNCTION {S}.engagement_signature_guard()")
    op.execute(f"DROP FUNCTION {S}.engagement_guard()")
    op.execute(f"DROP FUNCTION {S}.is_platform_admin()")
    op.execute(f"DROP TABLE {S}.jurisdictions")

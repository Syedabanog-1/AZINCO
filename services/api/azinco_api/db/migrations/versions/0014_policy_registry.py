"""Policy registry: versioned policies, approval evidence and the outstanding-decision register.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-19

Phase 1, Step 1.3a. Sources: Base Standard §8.7 (approvals by named, qualified people), §9.6
(client acceptance), §12 (audit), §15 (phase gates); Client Acceptance, KYC and AML Policy v1.1;
Security and Legal Review Response v1.1.

Every configurable professional rule (document lists, risk scoring, thresholds, sanctions sources,
delivery modes ...) is a *policy*. Its content lives in immutable *versions*. A version moves
through the approval stages it requires, in a fixed order, and can be used by the platform only
once it is ACTIVE:

    draft -> pending_security_review -> pending_counsel_approval -> pending_founder_approval
          -> approved -> active -> superseded
    (any pending stage -> returned, when that stage's approver asks for changes or rejects)

Stages a version does not require are skipped; the Founder's approval is always the last stage.

* `app.policies`: the register (one row per decision ID, e.g. `KYC-03`).
* `app.policy_versions`: content (jsonb), source reference and required approvals. Content,
  source and required approvals never change after insert (column-level grants); a change is a
  new version. At most one ACTIVE version per policy (partial unique index).
* `app.policy_approvals`: insert-only evidence of each approver's decision: the approver's name
  and organisation, a reference to the signed document and its SHA-256. The platform never
  records an approval without signed evidence, and the person who records it is the signed-in
  officer (snapshotted by the database, not taken from the request).
* `app.policy_version_guard()`: the database refuses any status change that skips a stage or
  that lacks the matching approval evidence.
* `app.active_policy(code)`: the only way tenant-facing code reads a policy; it returns the
  ACTIVE, effective version or nothing, so draft proposals can never act as approved rules.

The register is seeded with the decisions from the two policy documents, all as DRAFT.
"""

from __future__ import annotations

import json

from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels = None
depends_on = None

S = "app"
DEFINER = "SECURITY DEFINER SET search_path = pg_catalog, public, app"

STATUSES = (
    "draft",
    "pending_security_review",
    "pending_counsel_approval",
    "pending_founder_approval",
    "approved",
    "active",
    "superseded",
    "returned",
)
KINDS = ("security_reviewer", "counsel", "founder")
AREAS = (
    "kyc",
    "risk",
    "sanctions",
    "pep",
    "monitoring",
    "aml",
    "security",
    "roles",
    "delivery",
    "legal",
)

# (code, area, title, source, required approvals, draft content)
SEED: list[tuple[str, str, str, str, list[str], dict[str, object]]] = [
    (
        "KYC-01",
        "kyc",
        "Core client document categories",
        "KYC Policy v1.1 s2.1",
        ["founder"],
        {"categories": ["government_id", "business_registration", "tax_registration"]},
    ),
    (
        "KYC-02",
        "kyc",
        "Document lists per country and client type",
        "KYC Policy v1.1 s2.3-2.6",
        ["counsel", "founder"],
        {
            "phase1_jurisdictions": ["PK", "GB"],
            "later_jurisdictions": ["US", "EU", "AE", "SA", "CA", "AU", "SG"],
            "document_states": [
                "required",
                "conditional",
                "optional",
                "not_applicable",
                "registration_pending",
                "alternative_accepted",
            ],
        },
    ),
    (
        "KYC-03",
        "kyc",
        "Whose identity is checked; beneficial ownership threshold",
        "KYC Policy v1.1 s2.7",
        ["founder"],
        {
            "beneficial_owner_threshold_percent": "25",
            "effective_control_regardless_of_percent": True,
            "trace_indirect_ownership": True,
            "jurisdiction_overrides": {},
        },
    ),
    (
        "KYC-04",
        "kyc",
        "Certified copies and remote onboarding",
        "KYC Policy v1.1 s2.8",
        ["founder"],
        {"certified_copies": "risk_based", "remote_onboarding": True},
    ),
    (
        "KYC-05",
        "kyc",
        "Document recency rules",
        "KYC Policy v1.1 s2.9",
        ["founder"],
        {
            "identity_document_must_be_unexpired": True,
            "registry_extract_max_age_days": 90,
            "proof_of_address_max_age_days": 90,
        },
    ),
    (
        "RISK-01",
        "risk",
        "Risk scoring matrix and bands",
        "KYC Policy v1.1 s3.1-3.2",
        ["founder"],
        {
            "factors": {
                "jurisdiction": 20,
                "business_nature": 20,
                "ownership_complexity": 15,
                "identity_verification": 15,
                "transactions_source_of_funds": 15,
                "pep_adverse_media": 10,
                "delivery_channel": 5,
            },
            "bands": {"low": [0, 29], "medium": [30, 59], "high": [60, 100]},
            "missing_information_scores_zero": False,
        },
    ),
    (
        "RISK-02",
        "risk",
        "Due diligence and review frequency per risk level",
        "KYC Policy v1.1 s3.3",
        ["founder"],
        {
            "periodic_review_months": {"low": 24, "medium": 12, "high": 6},
            "high_risk_needs_second_reviewer": True,
        },
    ),
    (
        "RISK-03",
        "risk",
        "Mandatory escalations independent of score",
        "KYC Policy v1.1 s3.4",
        ["founder"],
        {
            "escalations": [
                "possible_sanctions_match",
                "confirmed_sanctions_prohibition",
                "suspected_identity_fraud",
                "unresolved_beneficial_ownership",
                "foreign_pep",
                "domestic_or_io_pep",
                "prohibited_activity",
                "suspicious_source_of_funds",
                "missing_mandatory_kyc",
            ]
        },
    ),
    (
        "SAN-01",
        "sanctions",
        "Sanctions sources for all clients (UN, UK, NACTA)",
        "KYC Policy v1.1 s4",
        ["founder"],
        {
            "sources": ["un_consolidated", "uk_sanctions_list", "pk_nacta"],
            "refresh": "daily",
            "rescreen_on_change": True,
        },
    ),
    (
        "SAN-02",
        "sanctions",
        "Additional sanctions sources (OFAC, EU, CA, AU)",
        "KYC Policy v1.1 s5",
        ["founder"],
        {
            "all_clients": ["ofac_sdn", "ofac_non_sdn", "eu_financial_sanctions"],
            "on_exposure": ["ca_sanctions", "au_consolidated"],
        },
    ),
    (
        "PEP-01",
        "pep",
        "PEP screening approach",
        "KYC Policy v1.1 s6",
        ["founder"],
        {
            "method": "declaration_public_sources_human_review",
            "commercial_provider": None,
            "negative_declaration_is_clearance": False,
            "pep_is_automatic_refusal": False,
        },
    ),
    (
        "MON-01",
        "monitoring",
        "Large or unusual receipt review thresholds",
        "KYC Policy v1.1 s7",
        ["founder"],
        {
            "thresholds": {
                "PKR": {"cash": "500000", "other": "2000000"},
                "GBP": {"cash": "1000", "other": "10000"},
                "USD": {"cash": "1000", "other": "10000"},
                "EUR": {"cash": "1000", "other": "10000"},
                "AED": {"cash": "5000", "other": "40000"},
                "SAR": {"cash": "5000", "other": "40000"},
                "CAD": {"cash": "1500", "other": "15000"},
                "AUD": {"cash": "1500", "other": "15000"},
            },
            "separate_rules_for": ["azinco_fee_receipts", "client_record_transactions"],
        },
    ),
    (
        "AML-01",
        "aml",
        "AML reporting duties, supervisor, MLRO, retention",
        "KYC Policy v1.1 s8",
        ["counsel", "founder"],
        {},
    ),
    (
        "AML-02",
        "aml",
        "System never submits a regulatory report",
        "Base Standard 8.7, 9.6",
        ["founder"],
        {"autonomous_report_submission": False},
    ),
    (
        "SEC-01",
        "security",
        "Independent security review before real client data",
        "Security and Legal Review v1.1 s2",
        ["security_reviewer", "founder"],
        {"standard": "OWASP ASVS", "level": 2},
    ),
    (
        "SEC-02",
        "security",
        "Security requirements",
        "Security and Legal Review v1.1 s2",
        ["security_reviewer", "founder"],
        {},
    ),
    (
        "SEC-03",
        "security",
        "Treatment of security findings",
        "Security and Legal Review v1.1 s2.1",
        ["founder"],
        {
            "critical": "block",
            "high": "block_and_retest",
            "medium": "fix_or_founder_risk_acceptance",
            "low": "monitor",
        },
    ),
    (
        "ROLE-01",
        "roles",
        "Additional staff roles",
        "Security and Legal Review v1.1 s4",
        ["founder"],
        {"proposed_roles": ["accountant", "tax_professional", "aml_officer", "security_officer"]},
    ),
    (
        "DEL-01",
        "delivery",
        "Delivery modes A to D; Mode A disabled until licensed",
        "Base Standard 3",
        ["founder"],
        {
            "modes": ["A", "B", "C", "D"],
            "mode_a_requires": ["licence", "legal_authority", "approval"],
        },
    ),
    (
        "DEL-02",
        "delivery",
        "Client service options and launch plan",
        "Security and Legal Review v1.1 s5",
        ["counsel", "founder"],
        {"launch": {"PK": ["D", "B"], "GB": ["D", "B"]}, "show_coming_soon": True},
    ),
    (
        "DEL-03",
        "delivery",
        "Document delivery channels",
        "Security and Legal Review v1.1 s6",
        ["founder"],
        {
            "primary": "client_portal",
            "whatsapp": "notifications_only",
            "email": "secure_links_only",
        },
    ),
    (
        "LEG-01",
        "legal",
        "Counsel questions 1 to 14",
        "Security and Legal Review v1.1 s8",
        ["counsel", "founder"],
        {},
    ),
    (
        "LEG-02",
        "legal",
        "Legal documents required before launch",
        "Security and Legal Review v1.1 s9",
        ["counsel", "founder"],
        {},
    ),
]


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


GUARD = f"""
CREATE OR REPLACE FUNCTION {S}.policy_stage_for(p_kind text) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE p_kind WHEN 'security_reviewer' THEN 'pending_security_review'
                       WHEN 'counsel'           THEN 'pending_counsel_approval'
                       WHEN 'founder'           THEN 'pending_founder_approval' END
$$
-- @@
-- The stage after `p_from` for a version needing `p_required`: the next required kind in the
-- fixed order (security reviewer, counsel, founder), else 'approved'.
CREATE OR REPLACE FUNCTION {S}.policy_next_stage(p_from text, p_required text[]) RETURNS text
LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
    v_order text[] := ARRAY['security_reviewer', 'counsel', 'founder'];
    v_pos int := 0;
    i int;
BEGIN
    IF p_from <> 'draft' THEN
        v_pos := array_position(v_order,
            CASE p_from WHEN 'pending_security_review' THEN 'security_reviewer'
                        WHEN 'pending_counsel_approval' THEN 'counsel'
                        WHEN 'pending_founder_approval' THEN 'founder' END);
    END IF;
    FOR i IN (v_pos + 1)..3 LOOP
        IF v_order[i] = ANY (p_required) THEN
            RETURN {S}.policy_stage_for(v_order[i]);
        END IF;
    END LOOP;
    RETURN 'approved';
END $$
-- @@
CREATE OR REPLACE FUNCTION {S}.policy_version_guard() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
DECLARE
    v_kind text;
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'draft' THEN
            RAISE EXCEPTION 'a policy version starts as draft' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;
    IF NEW.status = OLD.status THEN
        RETURN NEW;
    END IF;
    v_kind := CASE OLD.status WHEN 'pending_security_review' THEN 'security_reviewer'
                              WHEN 'pending_counsel_approval' THEN 'counsel'
                              WHEN 'pending_founder_approval' THEN 'founder' END;
    IF OLD.status = 'draft' THEN
        IF NEW.status <> {S}.policy_next_stage('draft', OLD.required_approvals) THEN
            RAISE EXCEPTION 'a draft goes to its first approval stage, not %', NEW.status
                USING ERRCODE = 'check_violation';
        END IF;
        NEW.submitted_at := clock_timestamp();
    ELSIF v_kind IS NOT NULL AND NEW.status = 'returned' THEN
        IF NOT EXISTS (SELECT 1 FROM {S}.policy_approvals a
                        WHERE a.policy_version_id = OLD.id AND a.approval_kind = v_kind
                          AND a.decision IN ('changes_requested', 'rejected')) THEN
            RAISE EXCEPTION 'returning a version needs the % decision on record', v_kind
                USING ERRCODE = 'check_violation';
        END IF;
    ELSIF v_kind IS NOT NULL THEN
        IF NEW.status <> {S}.policy_next_stage(OLD.status, OLD.required_approvals) THEN
            RAISE EXCEPTION 'stage % cannot move to %', OLD.status, NEW.status
                USING ERRCODE = 'check_violation';
        END IF;
        IF NOT EXISTS (SELECT 1 FROM {S}.policy_approvals a
                        WHERE a.policy_version_id = OLD.id AND a.approval_kind = v_kind
                          AND a.decision = 'approved') THEN
            RAISE EXCEPTION 'the % approval is not on record', v_kind
                USING ERRCODE = 'check_violation';
        END IF;
    ELSIF OLD.status = 'approved' AND NEW.status = 'active' THEN
        IF NEW.effective_from IS NULL THEN
            RAISE EXCEPTION 'an active policy needs an effective date'
                USING ERRCODE = 'check_violation';
        END IF;
        NEW.activated_at := clock_timestamp();
    ELSIF OLD.status = 'active' AND NEW.status = 'superseded' THEN
        NEW.superseded_at := clock_timestamp();
    ELSE
        RAISE EXCEPTION 'policy status % cannot become %', OLD.status, NEW.status
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$
-- @@
CREATE OR REPLACE FUNCTION {S}.policy_approval_guard() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
DECLARE
    v_version record;
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'approval records are immutable (% rejected)', TG_OP
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT status, required_approvals INTO v_version
      FROM {S}.policy_versions WHERE id = NEW.policy_version_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'unknown policy version' USING ERRCODE = 'foreign_key_violation';
    END IF;
    IF NOT (NEW.approval_kind = ANY (v_version.required_approvals)) THEN
        RAISE EXCEPTION 'this version does not require a % approval', NEW.approval_kind
            USING ERRCODE = 'check_violation';
    END IF;
    IF v_version.status <> {S}.policy_stage_for(NEW.approval_kind) THEN
        RAISE EXCEPTION 'the version is %, not waiting for the %', v_version.status,
            NEW.approval_kind USING ERRCODE = 'check_violation';
    END IF;
    -- Who recorded it is the signed-in officer, never a value from the request.
    NEW.recorded_by := {S}.current_user_id();
    IF NEW.recorded_by IS NULL THEN
        RAISE EXCEPTION 'approval evidence is recorded by a signed-in person'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    NEW.recorded_at := clock_timestamp();
    RETURN NEW;
END $$
-- @@
-- Tenant-facing code reads policies only through this: the active, effective version or nothing.
CREATE OR REPLACE FUNCTION {S}.active_policy(p_code text)
RETURNS TABLE (code text, version int, content jsonb, effective_from date)
LANGUAGE sql STABLE SECURITY INVOKER SET search_path = pg_catalog, public, app AS $$
    SELECT p.code, v.version, v.content, v.effective_from
      FROM {S}.policies p JOIN {S}.policy_versions v ON v.policy_id = p.id
     WHERE p.code = p_code AND v.status = 'active' AND v.effective_from <= current_date
$$
"""


def upgrade() -> None:
    op.execute(
        f"""
        CREATE TABLE {S}.policies (
            id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            code        text NOT NULL UNIQUE CHECK (code ~ '^[A-Z]{{2,6}}-[0-9]{{2}}$'),
            area        text NOT NULL CHECK (area IN ({_in(AREAS)})),
            title       text NOT NULL CHECK (length(btrim(title)) BETWEEN 3 AND 200),
            created_at  timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE {S}.policy_versions (
            id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            policy_id          uuid NOT NULL REFERENCES {S}.policies(id) ON DELETE RESTRICT,
            version            int  NOT NULL CHECK (version >= 1),
            status             text NOT NULL DEFAULT 'draft' CHECK (status IN ({_in(STATUSES)})),
            content            jsonb NOT NULL DEFAULT '{{}}'::jsonb
                               CHECK (jsonb_typeof(content) = 'object'),
            source_ref         text NOT NULL CHECK (length(btrim(source_ref)) BETWEEN 3 AND 300),
            change_note        text NULL CHECK (change_note IS NULL OR length(change_note) <= 1000),
            required_approvals text[] NOT NULL
                               CHECK (cardinality(required_approvals) >= 1
                                      AND required_approvals <@ ARRAY[{_in(KINDS)}]::text[]
                                      AND 'founder' = ANY (required_approvals)),
            effective_from     date NULL,
            created_by         uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            created_at         timestamptz NOT NULL DEFAULT now(),
            submitted_at       timestamptz NULL,
            activated_at       timestamptz NULL,
            superseded_at      timestamptz NULL,
            CONSTRAINT uq_policy_versions_number UNIQUE (policy_id, version)
        )
        """
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_policy_versions_one_active ON {S}.policy_versions (policy_id) "
        "WHERE status = 'active'"
    )
    op.execute(
        f"""
        CREATE TABLE {S}.policy_approvals (
            id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            policy_version_id  uuid NOT NULL REFERENCES {S}.policy_versions(id) ON DELETE RESTRICT,
            approval_kind      text NOT NULL CHECK (approval_kind IN ({_in(KINDS)})),
            decision           text NOT NULL
                               CHECK (decision IN ('approved', 'changes_requested', 'rejected')),
            approver_name      text NOT NULL CHECK (length(btrim(approver_name)) BETWEEN 2 AND 160),
            approver_organisation text NULL
                               CHECK (approver_organisation IS NULL
                                      OR length(approver_organisation) <= 200),
            evidence_ref       text NOT NULL CHECK (length(btrim(evidence_ref)) BETWEEN 3 AND 300),
            evidence_sha256    char(64) NOT NULL CHECK (evidence_sha256 ~ '^[0-9a-f]{{64}}$'),
            signed_on          date NOT NULL,
            note               text NULL CHECK (note IS NULL OR length(note) <= 2000),
            recorded_by        uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            recorded_at        timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT ck_policy_approvals_note_on_refusal
                CHECK (decision = 'approved' OR length(btrim(coalesce(note, ''))) >= 3)
        )
        """
    )
    op.execute(
        f"CREATE INDEX ix_policy_approvals_version ON {S}.policy_approvals (policy_version_id)"
    )
    for statement in GUARD.split("\n-- @@\n"):
        op.execute(statement)
    op.execute(
        f"CREATE TRIGGER trg_policy_versions_guard BEFORE INSERT OR UPDATE ON {S}.policy_versions "
        f"FOR EACH ROW EXECUTE FUNCTION {S}.policy_version_guard()"
    )
    op.execute(
        f"CREATE TRIGGER trg_policy_approvals_guard "
        f"BEFORE INSERT OR UPDATE OR DELETE ON {S}.policy_approvals "
        f"FOR EACH ROW EXECUTE FUNCTION {S}.policy_approval_guard()"
    )

    # Seed the register (as the owner, before row-level security is switched on).
    for code, area, title, source, required, content in SEED:
        params = {
            "code": code,
            "area": area,
            "title": title,
            "source": source,
            "required": "{" + ",".join(required) + "}",
            "content": json.dumps(content, sort_keys=True),
        }
        op.execute(
            _sql_literal(
                f"WITH p AS (INSERT INTO {S}.policies (code, area, title) "
                "VALUES (:code, :area, :title) RETURNING id) "
                f"INSERT INTO {S}.policy_versions (policy_id, version, content, source_ref, "
                "required_approvals, change_note) SELECT p.id, 1, CAST(:content AS jsonb), "
                ":source, CAST(:required AS text[]), 'Initial draft from the policy document' "
                "FROM p",
                params,
            )
        )

    for table in ("policies", "policy_versions", "policy_approvals"):
        op.execute(f"GRANT SELECT, INSERT ON {S}.{table} TO azinco_app")
        op.execute(f"GRANT SELECT ON {S}.{table} TO azinco_audit, azinco_readonly")
        op.execute(f"ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"GRANT UPDATE (status, effective_from, submitted_at, activated_at, superseded_at) "
        f"ON {S}.policy_versions TO azinco_app"
    )
    # Platform-level data: only platform administrators and compliance officers read or write it.
    officer = (
        f"EXISTS (SELECT 1 FROM {S}.platform_roles pr WHERE pr.user_id = {S}.current_user_id() "
        "AND pr.role IN ('platform_admin', 'compliance_officer'))"
    )
    for table in ("policies", "policy_versions", "policy_approvals"):
        op.execute(
            f"CREATE POLICY {table}_officers ON {S}.{table} FOR ALL "
            f"USING ({officer}) WITH CHECK ({officer})"
        )
    # Anyone in the platform may read the register's titles and the ACTIVE version of a policy
    # (that is what `active_policy()` returns); drafts and approval evidence stay with officers.
    op.execute(f"CREATE POLICY policies_read_all ON {S}.policies FOR SELECT USING (true)")
    op.execute(
        f"CREATE POLICY policy_versions_read_active ON {S}.policy_versions FOR SELECT "
        "USING (status = 'active')"
    )
    op.execute(f"GRANT SELECT ON {S}.policies, {S}.policy_versions TO azinco_worker")
    op.execute(f"REVOKE ALL ON FUNCTION {S}.active_policy(text) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {S}.active_policy(text) TO azinco_app, azinco_worker")


def _sql_literal(sql: str, params: dict[str, str]) -> str:
    """Inline seed values as quoted literals (static data from this file, not user input)."""
    for key, value in params.items():
        sql = sql.replace(f":{key}", "'" + value.replace("'", "''") + "'")
    return sql


def downgrade() -> None:
    op.execute(f"DROP FUNCTION {S}.active_policy(text)")
    op.execute(f"DROP TABLE {S}.policy_approvals")
    op.execute(f"DROP TABLE {S}.policy_versions")
    op.execute(f"DROP TABLE {S}.policies")
    op.execute(f"DROP FUNCTION {S}.policy_approval_guard()")
    op.execute(f"DROP FUNCTION {S}.policy_version_guard()")
    op.execute(f"DROP FUNCTION {S}.policy_next_stage(text, text[])")
    op.execute(f"DROP FUNCTION {S}.policy_stage_for(text)")

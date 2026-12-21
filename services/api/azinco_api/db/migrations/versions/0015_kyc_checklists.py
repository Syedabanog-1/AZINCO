"""KYC parties, document checklists and checklist items.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-19

Phase 1, Step 1.3b. Sources: Base Standard §9.6 (client acceptance and KYC), §8.7 (decisions by
named people, never by an agent), §12 (audit, tenant isolation); KYC Policy v1.1 s2 (document
lists, beneficial ownership, recency); ADR-0021.

* `app.kyc_parties`: the people and organisations behind a client (proprietor, partners,
  members, directors, shareholders, authorised signatories), with ownership and control.
  Removed parties are kept (`removed_at`), never deleted.
* `app.kyc_checklists`: one generated checklist per run, stamped with the document pack
  (id, version, SHA-256) it came from. At most one OPEN checklist per tenant; regenerating
  supersedes the previous one.
* `app.kyc_checklist_items`: one document requirement each, for the client or for one party.

`app.kyc_item_guard()` enforces the item life cycle in the database, so the rules hold even if
the API is bypassed:

    missing ──submit──▶ submitted ──verify──▶ verified            (final)
       │                   │  ▲
       │                   └──reject──▶ rejected ──submit──┘
       └──────(reviewer)──▶ alternative_accepted                  (final)

* a document can be attached only if it belongs to the tenant, is `clean` and has purpose `kyc`;
* only a reviewer of the tenant decides (verify, reject, accept an alternative); the decider is
  taken from the session, never from the request, and cannot be the person who submitted;
* a verified identity document must have an expiry date; a verified registry extract or proof of
  address must have an issue date (the age limits are checked by the API from the pack);
* items of a superseded checklist cannot change.
"""

from __future__ import annotations

from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels = None
depends_on = None

S = "app"
DEFINER = "SECURITY DEFINER SET search_path = pg_catalog, public, app"

ROLES = (
    "individual",
    "proprietor",
    "partner",
    "member",
    "director",
    "shareholder",
    "authorised_signatory",
)
CLIENT_TYPES = ("individual", "sole_proprietor", "partnership", "llp", "private_company")
ITEM_STATES = ("required", "optional", "not_applicable", "registration_pending")
ITEM_STATUSES = (
    "missing",
    "submitted",
    "verified",
    "rejected",
    "alternative_accepted",
    "not_required",
)


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


FUNCTIONS = f"""
-- Is `p_user` a reviewer of `p_tenant` (active human account)? SECURITY DEFINER: reads
-- memberships without exposing them; answers yes/no only.
CREATE OR REPLACE FUNCTION {S}.kyc_is_reviewer(p_tenant uuid, p_user uuid) RETURNS boolean
LANGUAGE sql STABLE {DEFINER} AS $$
    SELECT EXISTS (
        SELECT 1 FROM {S}.tenant_memberships m JOIN {S}.users u ON u.id = m.user_id
         WHERE m.tenant_id = p_tenant AND m.user_id = p_user
           AND m.role IN ('reviewer', 'second_reviewer')
           AND u.status = 'active' AND u.user_type <> 'system')
$$
-- @@
CREATE OR REPLACE FUNCTION {S}.kyc_item_guard() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
DECLARE
    v_user uuid := {S}.current_user_id();
    v_open boolean;
    v_doc record;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'checklist items are kept, not deleted'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'INSERT' THEN
        -- New items start empty; progress carried over from a superseded checklist must match
        -- the source item exactly (same tenant, requirement, party, document and decision).
        IF NEW.carried_from IS NULL THEN
            IF NEW.status NOT IN ('missing', 'not_required') OR NEW.document_id IS NOT NULL
               OR NEW.decided_by IS NOT NULL OR NEW.submitted_by IS NOT NULL THEN
                RAISE EXCEPTION 'a new checklist item starts empty'
                    USING ERRCODE = 'check_violation';
            END IF;
        ELSIF NOT EXISTS (
            SELECT 1 FROM {S}.kyc_checklist_items o
             WHERE o.id = NEW.carried_from AND o.tenant_id = NEW.tenant_id
               AND o.requirement_code = NEW.requirement_code
               AND o.party_id IS NOT DISTINCT FROM NEW.party_id
               AND o.status = NEW.status
               AND o.document_id IS NOT DISTINCT FROM NEW.document_id
               AND o.submitted_by IS NOT DISTINCT FROM NEW.submitted_by
               AND o.decided_by IS NOT DISTINCT FROM NEW.decided_by
               AND o.issued_on IS NOT DISTINCT FROM NEW.issued_on
               AND o.expires_on IS NOT DISTINCT FROM NEW.expires_on) THEN
            RAISE EXCEPTION 'carried progress does not match its source item'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    SELECT c.status = 'open' INTO v_open FROM {S}.kyc_checklists c WHERE c.id = OLD.checklist_id;
    IF NOT coalesce(v_open, false) THEN
        RAISE EXCEPTION 'this checklist has been superseded' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.status = OLD.status AND NEW.status <> 'submitted' THEN
        RAISE EXCEPTION 'no change' USING ERRCODE = 'check_violation';
    END IF;
    IF v_user IS NULL THEN
        RAISE EXCEPTION 'checklist changes are made by a signed-in person'
            USING ERRCODE = 'insufficient_privilege';
    END IF;

    IF NEW.status = 'submitted' THEN
        IF OLD.status NOT IN ('missing', 'rejected', 'submitted') THEN
            RAISE EXCEPTION 'an item that is % cannot take a new document', OLD.status
                USING ERRCODE = 'check_violation';
        END IF;
        SELECT d.status, d.purpose INTO v_doc FROM {S}.documents d
         WHERE d.id = NEW.document_id AND d.tenant_id = OLD.tenant_id;
        IF NOT FOUND OR v_doc.status <> 'clean' OR v_doc.purpose <> 'kyc' THEN
            RAISE EXCEPTION 'only a clean KYC document of this client can be attached'
                USING ERRCODE = 'check_violation';
        END IF;
        NEW.submitted_by := v_user;
        NEW.submitted_at := clock_timestamp();
        NEW.decided_by := NULL;
        NEW.decided_at := NULL;
        NEW.decision_note := NULL;
        NEW.issued_on := NULL;
        NEW.expires_on := NULL;
        RETURN NEW;
    END IF;

    -- Every other change is a reviewer's decision.
    IF NOT {S}.kyc_is_reviewer(OLD.tenant_id, v_user) THEN
        RAISE EXCEPTION 'only a reviewer of this client decides on KYC documents'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.document_id IS DISTINCT FROM OLD.document_id
       OR NEW.submitted_by IS DISTINCT FROM OLD.submitted_by THEN
        RAISE EXCEPTION 'a decision does not change the document' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.status IN ('verified', 'rejected') THEN
        IF OLD.status <> 'submitted' THEN
            RAISE EXCEPTION 'only a submitted document is verified or rejected'
                USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.submitted_by = v_user THEN
            RAISE EXCEPTION 'the person who submitted a document cannot decide on it'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSIF NEW.status = 'alternative_accepted' THEN
        IF OLD.status NOT IN ('missing', 'rejected')
           OR OLD.requirement_state = 'not_applicable' THEN
            RAISE EXCEPTION 'an alternative is accepted only for an outstanding requirement'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSE
        RAISE EXCEPTION 'status % cannot become %', OLD.status, NEW.status
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.status <> 'verified' THEN
        NEW.issued_on := NULL;
        NEW.expires_on := NULL;
    END IF;
    NEW.decided_by := v_user;
    NEW.decided_at := clock_timestamp();
    RETURN NEW;
END $$
-- @@
CREATE OR REPLACE FUNCTION {S}.kyc_checklist_guard() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'checklists are kept, not deleted' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'open' THEN
            RAISE EXCEPTION 'a checklist starts open' USING ERRCODE = 'check_violation';
        END IF;
        NEW.generated_by := {S}.current_user_id();
        IF NEW.generated_by IS NULL THEN
            RAISE EXCEPTION 'a checklist is generated by a signed-in person'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN NEW;
    END IF;
    IF NOT (OLD.status = 'open' AND NEW.status = 'superseded') THEN
        RAISE EXCEPTION 'checklist status % cannot become %', OLD.status, NEW.status
            USING ERRCODE = 'check_violation';
    END IF;
    NEW.superseded_at := clock_timestamp();
    RETURN NEW;
END $$
-- @@
-- Outstanding required items of the tenant's open checklist (Step 1.3e acceptance reads this).
-- NULL when the tenant has no open checklist.
CREATE OR REPLACE FUNCTION {S}.kyc_outstanding_required(p_tenant uuid) RETURNS integer
LANGUAGE sql STABLE SECURITY INVOKER SET search_path = pg_catalog, public, app AS $$
    SELECT (SELECT count(*)::int FROM {S}.kyc_checklist_items i
             WHERE i.checklist_id = c.id AND i.requirement_state = 'required'
               AND i.status NOT IN ('verified', 'alternative_accepted'))
      FROM {S}.kyc_checklists c
     WHERE c.tenant_id = p_tenant AND c.status = 'open'
$$
"""


def upgrade() -> None:
    op.execute(
        f"""
        CREATE TABLE {S}.kyc_parties (
            id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id         uuid NOT NULL REFERENCES {S}.tenants(id) ON DELETE CASCADE,
            party_kind        text NOT NULL CHECK (party_kind IN ('person', 'organisation')),
            full_name         text NOT NULL CHECK (length(btrim(full_name)) BETWEEN 2 AND 200),
            roles             text[] NOT NULL CHECK (cardinality(roles) BETWEEN 1 AND 7
                                                     AND roles <@ ARRAY[{_in(ROLES)}]::text[]),
            ownership_percent numeric(7,4) NULL
                              CHECK (ownership_percent IS NULL
                                     OR (ownership_percent >= 0 AND ownership_percent <= 100)),
            has_control       boolean NOT NULL DEFAULT false,
            nationality       char(2) NULL
                              CHECK (nationality IS NULL OR nationality ~ '^[A-Z]{{2}}$'),
            created_by        uuid NOT NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            created_at        timestamptz NOT NULL DEFAULT now(),
            updated_at        timestamptz NOT NULL DEFAULT now(),
            removed_at        timestamptz NULL,
            CONSTRAINT uq_kyc_parties_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT ck_kyc_parties_organisation_owner_only CHECK (
                party_kind = 'person' OR (roles <@ ARRAY['partner', 'member', 'shareholder']::text[]
                                          AND NOT has_control))
        )
        """
    )
    op.execute(f"CREATE INDEX ix_kyc_parties_tenant ON {S}.kyc_parties (tenant_id)")
    op.execute(
        f"""
        CREATE TABLE {S}.kyc_checklists (
            id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id        uuid NOT NULL REFERENCES {S}.tenants(id) ON DELETE CASCADE,
            jurisdiction     char(2) NOT NULL CHECK (jurisdiction ~ '^[A-Z]{{2}}$'),
            client_type      text NOT NULL CHECK (client_type IN ({_in(CLIENT_TYPES)})),
            pack_id          text NOT NULL,
            pack_version     text NOT NULL,
            pack_sha256      char(64) NOT NULL CHECK (pack_sha256 ~ '^[0-9a-f]{{64}}$'),
            facts            jsonb NOT NULL CHECK (jsonb_typeof(facts) = 'object'),
            beneficial_owners uuid[] NOT NULL DEFAULT '{{}}',
            bo_rule          jsonb NOT NULL CHECK (jsonb_typeof(bo_rule) = 'object'),
            escalations      jsonb NOT NULL DEFAULT '[]'::jsonb
                             CHECK (jsonb_typeof(escalations) = 'array'),
            production_ready boolean NOT NULL,
            status           text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'superseded')),
            generated_by     uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            generated_at     timestamptz NOT NULL DEFAULT now(),
            superseded_at    timestamptz NULL,
            CONSTRAINT uq_kyc_checklists_tenant_id_id UNIQUE (tenant_id, id)
        )
        """
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_kyc_checklists_one_open ON {S}.kyc_checklists (tenant_id) "
        "WHERE status = 'open'"
    )
    op.execute(
        f"""
        CREATE TABLE {S}.kyc_checklist_items (
            id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id         uuid NOT NULL,
            checklist_id      uuid NOT NULL,
            requirement_code  text NOT NULL
                              CHECK (requirement_code ~ '^[A-Z]{{2}}\\.[A-Z0-9_.]{{2,40}}$'),
            title             text NOT NULL,
            party_id          uuid NULL,
            requirement_state text NOT NULL CHECK (requirement_state IN ({_in(ITEM_STATES)})),
            basis             text NOT NULL,
            recency           text NULL CHECK (recency IN
                              ('identity', 'registry_extract', 'proof_of_address')),
            accepted_forms    text[] NOT NULL DEFAULT '{{}}',
            source            text NOT NULL,
            position          int NOT NULL,
            status            text NOT NULL DEFAULT 'missing'
                              CHECK (status IN ({_in(ITEM_STATUSES)})),
            document_id       uuid NULL,
            submitted_by      uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            submitted_at      timestamptz NULL,
            decided_by        uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            decided_at        timestamptz NULL,
            decision_note     text NULL
                              CHECK (decision_note IS NULL OR length(decision_note) <= 1000),
            issued_on         date NULL,
            expires_on        date NULL,
            carried_from      uuid NULL REFERENCES {S}.kyc_checklist_items(id) ON DELETE RESTRICT,
            CONSTRAINT fk_kyc_items_checklist FOREIGN KEY (tenant_id, checklist_id)
                REFERENCES {S}.kyc_checklists (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fk_kyc_items_party FOREIGN KEY (tenant_id, party_id)
                REFERENCES {S}.kyc_parties (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT fk_kyc_items_document FOREIGN KEY (tenant_id, document_id)
                REFERENCES {S}.documents (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT uq_kyc_items_requirement UNIQUE NULLS NOT DISTINCT
                (checklist_id, requirement_code, party_id),
            CONSTRAINT ck_kyc_items_not_required CHECK (
                (requirement_state = 'not_applicable') = (status = 'not_required')),
            CONSTRAINT ck_kyc_items_document_present CHECK (
                status NOT IN ('submitted', 'verified', 'rejected')
                OR (document_id IS NOT NULL AND submitted_by IS NOT NULL)),
            CONSTRAINT ck_kyc_items_decision_recorded CHECK (
                status NOT IN ('verified', 'rejected', 'alternative_accepted')
                OR (decided_by IS NOT NULL AND decided_at IS NOT NULL)),
            CONSTRAINT ck_kyc_items_reason_given CHECK (
                status NOT IN ('rejected', 'alternative_accepted')
                OR length(btrim(coalesce(decision_note, ''))) >= 3),
            CONSTRAINT ck_kyc_items_four_eyes CHECK (
                status <> 'verified' OR decided_by <> submitted_by),
            CONSTRAINT ck_kyc_items_identity_expiry CHECK (
                status <> 'verified' OR recency IS DISTINCT FROM 'identity'
                OR (expires_on IS NOT NULL AND expires_on > (decided_at AT TIME ZONE 'UTC')::date)),
            CONSTRAINT ck_kyc_items_dated_evidence CHECK (
                status <> 'verified' OR recency IS NULL OR recency = 'identity'
                OR (issued_on IS NOT NULL AND issued_on <= (decided_at AT TIME ZONE 'UTC')::date))
        )
        """
    )
    op.execute(
        f"CREATE INDEX ix_kyc_items_checklist ON {S}.kyc_checklist_items (checklist_id, position)"
    )
    op.execute(f"CREATE INDEX ix_kyc_items_tenant ON {S}.kyc_checklist_items (tenant_id)")

    for statement in FUNCTIONS.split("\n-- @@\n"):
        op.execute(statement)
    op.execute(
        f"CREATE TRIGGER trg_kyc_items_guard BEFORE INSERT OR UPDATE OR DELETE "
        f"ON {S}.kyc_checklist_items FOR EACH ROW EXECUTE FUNCTION {S}.kyc_item_guard()"
    )
    op.execute(
        f"CREATE TRIGGER trg_kyc_checklists_guard BEFORE INSERT OR UPDATE OR DELETE "
        f"ON {S}.kyc_checklists FOR EACH ROW EXECUTE FUNCTION {S}.kyc_checklist_guard()"
    )

    # Grants: no DELETE anywhere; only the life-cycle columns can be updated.
    op.execute(f"GRANT SELECT, INSERT ON {S}.kyc_parties TO azinco_app")
    op.execute(
        f"GRANT UPDATE (full_name, roles, ownership_percent, has_control, nationality, "
        f"updated_at, removed_at) ON {S}.kyc_parties TO azinco_app"
    )
    op.execute(f"GRANT SELECT, INSERT ON {S}.kyc_checklists TO azinco_app")
    op.execute(f"GRANT UPDATE (status) ON {S}.kyc_checklists TO azinco_app")
    op.execute(f"GRANT SELECT, INSERT ON {S}.kyc_checklist_items TO azinco_app")
    op.execute(
        f"GRANT UPDATE (status, document_id, submitted_by, submitted_at, decided_by, decided_at, "
        f"decision_note, issued_on, expires_on) ON {S}.kyc_checklist_items TO azinco_app"
    )
    for table in ("kyc_parties", "kyc_checklists", "kyc_checklist_items"):
        op.execute(f"GRANT SELECT ON {S}.{table} TO azinco_worker, azinco_audit, azinco_readonly")
        op.execute(f"ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_isolation ON {S}.{table} FOR ALL "
            f"USING (tenant_id = {S}.current_tenant_id()) "
            f"WITH CHECK (tenant_id = {S}.current_tenant_id())"
        )
    op.execute(f"REVOKE ALL ON FUNCTION {S}.kyc_is_reviewer(uuid, uuid) FROM PUBLIC")
    op.execute(f"REVOKE ALL ON FUNCTION {S}.kyc_outstanding_required(uuid) FROM PUBLIC")
    op.execute(
        f"GRANT EXECUTE ON FUNCTION {S}.kyc_outstanding_required(uuid) TO azinco_app, azinco_worker"
    )


def downgrade() -> None:
    op.execute(f"DROP FUNCTION {S}.kyc_outstanding_required(uuid)")
    op.execute(f"DROP TABLE {S}.kyc_checklist_items")
    op.execute(f"DROP TABLE {S}.kyc_checklists")
    op.execute(f"DROP TABLE {S}.kyc_parties")
    op.execute(f"DROP FUNCTION {S}.kyc_checklist_guard()")
    op.execute(f"DROP FUNCTION {S}.kyc_item_guard()")
    op.execute(f"DROP FUNCTION {S}.kyc_is_reviewer(uuid, uuid)")

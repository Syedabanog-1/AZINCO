"""Tasks, completeness checklist, quotes, change requests and the task state machine.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-20

Phase 1, Step 1.5. Sources: Base Standard §4.2 (steps 2-3: task, checklist, quote and
acceptance), §4.3 (task and payment state machine, pay-on-completion variant), §5.1 (no
processing before the advance; deliverables only after the balance), §9.2 (quote states the
pricing model, what is included and what triggers a re-quote), §9.3 (credit limit for pay on
completion), §9.4 (change requests; extra scope only after acceptance), §9.5 (response period,
paused clock, completeness checklist), §8.7, §12; ADR-0026.

* `app.task_transitions`: the allowed (from, to, payment model, actor) moves. Same table as
  `azinco_api.tasks.states.TRANSITIONS`; a test keeps them equal.
* `app.tasks`, `app.task_state_history` (written only by the trigger), `app.task_checklist_items`,
  `app.task_documents`, `app.quotes`, `app.change_requests`.

The database refuses, whatever the API does:
  - a task without an engagement in force, outside its services or period;
  - any change of state not in `task_transitions` for the task's payment model, or by the wrong
    actor; moves made by a payment are refused until payments exist (Step 1.6);
  - approving work without a verified licence for the client's jurisdiction;
  - a quote not issued by a platform administrator, with figures that do not recompute, for a
    task that is no longer a draft, or accepted by anyone but a client owner, after its validity,
    for a changed scope, or above a pay-on-completion credit limit;
  - attaching a document that is not clean, or one from another client.
"""

from __future__ import annotations

from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels = None
depends_on = None

S = "app"
DEFINER = "SECURITY DEFINER SET search_path = pg_catalog, public, app"
STATES = (
    "'draft', 'pending_advance', 'engagement_confirmed', 'in_escrow', 'awaiting_client_info', "
    "'in_review', 'pending_balance_approval', 'pending_payment', 'completed_settled', 'disputed', "
    "'cancelled', 'closed', 'archived'"
)
SERVICES = (
    "'bookkeeping', 'bank_reconciliation', 'management_reports', 'financial_statements', "
    "'payroll_records', 'sales_tax_records', 'income_tax_records'"
)
CHANGE_STATES = (
    "'pending_advance', 'engagement_confirmed', 'in_escrow', 'awaiting_client_info', 'in_review'"
)
OPEN_STATES = (
    "'pending_advance', 'engagement_confirmed', 'in_escrow', 'awaiting_client_info', 'in_review', "
    "'pending_balance_approval', 'pending_payment', 'disputed'"
)
DOC_STATES = (
    "'draft', 'pending_advance', 'engagement_confirmed', 'in_escrow', 'awaiting_client_info'"
)
STAFF = "ARRAY['reviewer', 'second_reviewer', 'support_ops']"
TASK_MAKERS = "ARRAY['client_owner', 'support_ops']"
UPLOADERS = "ARRAY['client_owner', 'client_staff', 'support_ops', 'reviewer']"

# (from, to, payment model, actor, reason required): from azinco_api.tasks.states.TRANSITIONS.
TRANSITIONS = (
    ("draft", "pending_advance", "advance_balance", "quote", False),
    ("draft", "pending_advance", "retainer", "quote", False),
    ("draft", "engagement_confirmed", "pay_on_completion", "quote", False),
    ("draft", "cancelled", "advance_balance", "client_owner", True),
    ("draft", "cancelled", "pay_on_completion", "client_owner", True),
    ("draft", "cancelled", "retainer", "client_owner", True),
    ("pending_advance", "in_escrow", "advance_balance", "payment", False),
    ("pending_advance", "in_escrow", "retainer", "payment", False),
    ("pending_advance", "cancelled", "advance_balance", "client_owner", True),
    ("pending_advance", "cancelled", "retainer", "client_owner", True),
    ("engagement_confirmed", "in_escrow", "pay_on_completion", "staff", False),
    ("engagement_confirmed", "cancelled", "pay_on_completion", "client_owner", True),
    ("in_escrow", "awaiting_client_info", "advance_balance", "staff", True),
    ("in_escrow", "awaiting_client_info", "pay_on_completion", "staff", True),
    ("in_escrow", "awaiting_client_info", "retainer", "staff", True),
    ("in_escrow", "in_review", "advance_balance", "staff", False),
    ("in_escrow", "in_review", "pay_on_completion", "staff", False),
    ("in_escrow", "in_review", "retainer", "staff", False),
    ("in_escrow", "disputed", "advance_balance", "client_owner", True),
    ("in_escrow", "disputed", "pay_on_completion", "client_owner", True),
    ("in_escrow", "disputed", "retainer", "client_owner", True),
    ("awaiting_client_info", "in_escrow", "advance_balance", "staff", False),
    ("awaiting_client_info", "in_escrow", "pay_on_completion", "staff", False),
    ("awaiting_client_info", "in_escrow", "retainer", "staff", False),
    ("in_review", "pending_balance_approval", "advance_balance", "reviewer_licensed", False),
    ("in_review", "pending_balance_approval", "retainer", "reviewer_licensed", False),
    ("in_review", "pending_payment", "pay_on_completion", "reviewer_licensed", False),
    ("in_review", "in_escrow", "advance_balance", "reviewer_licensed", True),
    ("in_review", "in_escrow", "pay_on_completion", "reviewer_licensed", True),
    ("in_review", "in_escrow", "retainer", "reviewer_licensed", True),
    ("pending_balance_approval", "completed_settled", "advance_balance", "payment", False),
    ("pending_balance_approval", "completed_settled", "retainer", "payment", False),
    ("pending_balance_approval", "disputed", "advance_balance", "client_owner", True),
    ("pending_balance_approval", "disputed", "retainer", "client_owner", True),
    ("pending_payment", "completed_settled", "pay_on_completion", "payment", False),
    ("pending_payment", "disputed", "pay_on_completion", "client_owner", True),
    ("completed_settled", "archived", "advance_balance", "platform_admin", False),
    ("completed_settled", "archived", "pay_on_completion", "platform_admin", False),
    ("completed_settled", "archived", "retainer", "platform_admin", False),
    ("disputed", "closed", "advance_balance", "platform_admin", True),
    ("disputed", "closed", "pay_on_completion", "platform_admin", True),
    ("disputed", "closed", "retainer", "platform_admin", True),
    ("cancelled", "closed", "advance_balance", "platform_admin", True),
    ("cancelled", "closed", "pay_on_completion", "platform_admin", True),
    ("cancelled", "closed", "retainer", "platform_admin", True),
)

FUNCTIONS = f"""
-- Step 1.6 replaces this with the check against recorded payments. Until then nothing is paid.
CREATE OR REPLACE FUNCTION {S}.task_payment_recorded(p_task uuid, p_target text)
RETURNS boolean LANGUAGE sql STABLE {DEFINER} AS $$
    SELECT false
$$
-- @@
CREATE OR REPLACE FUNCTION {S}.task_processing_allowed(p_task uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY INVOKER SET search_path = pg_catalog, public, app AS $$
    SELECT EXISTS (SELECT 1 FROM {S}.tasks t WHERE t.id = p_task AND t.state = 'in_escrow')
$$
-- @@
CREATE OR REPLACE FUNCTION {S}.task_guard() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
DECLARE
    v_user uuid := {S}.current_user_id();
    v_e record;
    v_t record;
    v_j char(2);
    v_licence uuid;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'tasks are kept, not deleted' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF v_user IS NULL THEN
        RAISE EXCEPTION 'tasks are changed by a signed-in person'
            USING ERRCODE = 'insufficient_privilege';
    END IF;

    IF TG_OP = 'INSERT' OR NEW.services IS DISTINCT FROM OLD.services
       OR NEW.period_start IS DISTINCT FROM OLD.period_start
       OR NEW.period_end IS DISTINCT FROM OLD.period_end THEN
        SELECT e.services, e.period_start, e.period_end, e.payment_model, e.status
          INTO v_e FROM {S}.engagements e
         WHERE e.id = NEW.engagement_id AND e.tenant_id = NEW.tenant_id;
        IF NOT FOUND OR v_e.status <> 'accepted' OR NOT {S}.engagement_in_force(NEW.tenant_id) THEN
            RAISE EXCEPTION 'tasks need the engagement in force' USING ERRCODE = 'check_violation';
        END IF;
        IF NOT (NEW.services <@ v_e.services) THEN
            RAISE EXCEPTION 'the task asks for services outside the engagement'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.period_start < v_e.period_start OR NEW.period_end > v_e.period_end THEN
            RAISE EXCEPTION 'the task period is outside the engagement period'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;

    IF TG_OP = 'INSERT' THEN
        IF NOT {S}.tenant_user_has_role(NEW.tenant_id, v_user, {TASK_MAKERS}) THEN
            RAISE EXCEPTION 'only a client owner or support staff creates a task'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF NEW.state <> 'draft' THEN
            RAISE EXCEPTION 'a task starts as a draft' USING ERRCODE = 'check_violation';
        END IF;
        NEW.payment_model := v_e.payment_model;
        NEW.created_by := v_user;
        NEW.created_at := clock_timestamp();
        NEW.state_changed_at := NEW.created_at;
        NEW.scope_version := 1;
        RETURN NEW;
    END IF;

    -- UPDATE
    IF NEW.state = OLD.state THEN
        IF (NEW.title, NEW.services, NEW.period_start, NEW.period_end, NEW.deadline, NEW.priority)
           IS DISTINCT FROM
           (OLD.title, OLD.services, OLD.period_start, OLD.period_end, OLD.deadline, OLD.priority)
        THEN
            IF OLD.state <> 'draft' THEN
                RAISE EXCEPTION 'the scope changes only in a draft; raise a change request'
                    USING ERRCODE = 'check_violation';
            END IF;
            IF NOT {S}.tenant_user_has_role(NEW.tenant_id, v_user, {TASK_MAKERS}) THEN
                RAISE EXCEPTION 'only a client owner or support staff changes the scope'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            NEW.scope_version := OLD.scope_version + 1;
            NEW.updated_at := clock_timestamp();
            UPDATE {S}.quotes SET status = 'superseded'
             WHERE task_id = NEW.id AND status = 'issued' AND change_request_id IS NULL;
        END IF;
        RETURN NEW;
    END IF;
    IF (NEW.title, NEW.services, NEW.period_start, NEW.period_end, NEW.deadline, NEW.priority)
       IS DISTINCT FROM
       (OLD.title, OLD.services, OLD.period_start, OLD.period_end, OLD.deadline, OLD.priority) THEN
        RAISE EXCEPTION 'change the state and the scope separately'
            USING ERRCODE = 'check_violation';
    END IF;

    SELECT x.actor, x.reason_required INTO v_t FROM {S}.task_transitions x
     WHERE x.source = OLD.state AND x.target = NEW.state AND x.payment_model = OLD.payment_model;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'a task cannot go from % to % (Base Standard 4.3)', OLD.state, NEW.state
            USING ERRCODE = 'check_violation';
    END IF;
    IF v_t.reason_required AND length(btrim(coalesce(NEW.state_reason, ''))) < 10 THEN
        RAISE EXCEPTION 'give the reason (at least 10 characters)'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NOT v_t.reason_required AND NEW.state_reason IS NOT DISTINCT FROM OLD.state_reason THEN
        NEW.state_reason := NULL;
    END IF;

    IF v_t.actor = 'quote' THEN
        IF pg_trigger_depth() < 2 OR NOT EXISTS (
                SELECT 1 FROM {S}.quotes q WHERE q.task_id = OLD.id AND q.status = 'accepted'
                   AND q.change_request_id IS NULL AND q.scope_version = OLD.scope_version) THEN
            RAISE EXCEPTION 'this move happens when the client accepts the quote'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    ELSIF v_t.actor = 'payment' THEN
        IF NOT {S}.task_payment_recorded(OLD.id, NEW.state) THEN
            RAISE EXCEPTION 'this move happens only when the payment is recorded'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    ELSIF v_t.actor = 'client_owner' THEN
        IF NOT ({S}.tenant_user_has_role(OLD.tenant_id, v_user, ARRAY['client_owner'])
                OR {S}.is_platform_admin()) THEN
            RAISE EXCEPTION 'only a client owner or a platform administrator does this'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    ELSIF v_t.actor = 'staff' THEN
        IF NOT {S}.tenant_user_has_role(OLD.tenant_id, v_user, {STAFF}) THEN
            RAISE EXCEPTION 'only AZINCO staff assigned to this client do this'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF NEW.state = 'in_escrow' AND OLD.state = 'engagement_confirmed'
           AND NOT {S}.engagement_in_force(OLD.tenant_id) THEN
            RAISE EXCEPTION 'work starts only under an engagement in force'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSIF v_t.actor = 'reviewer_licensed' THEN
        IF NOT {S}.tenant_user_has_role(OLD.tenant_id, v_user,
                                         ARRAY['reviewer', 'second_reviewer']) THEN
            RAISE EXCEPTION 'only a reviewer of this client does this'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        SELECT t.home_jurisdiction INTO v_j FROM {S}.tenants t WHERE t.id = OLD.tenant_id;
        SELECT r.id INTO v_licence FROM {S}.reviewer_licences r
         WHERE r.user_id = v_user AND r.jurisdiction = v_j AND r.status = 'verified'
           AND r.valid_from <= current_date
           AND (r.valid_until IS NULL OR r.valid_until >= current_date)
         ORDER BY r.verified_at DESC LIMIT 1;
        IF v_licence IS NULL THEN
            RAISE EXCEPTION 'this needs your verified licence for %', v_j
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF NEW.state IN ('pending_balance_approval', 'pending_payment') THEN
            NEW.approved_by := v_user;
            SELECT u.display_name INTO NEW.approved_by_name FROM {S}.users u WHERE u.id = v_user;
            NEW.approval_licence_id := v_licence;
            NEW.approved_at := clock_timestamp();
        END IF;
    ELSIF v_t.actor = 'platform_admin' THEN
        IF NOT {S}.is_platform_admin() THEN
            RAISE EXCEPTION 'only a platform administrator does this'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    END IF;

    -- Base Standard 9.5: while waiting for the client the turnaround clock stops.
    IF NEW.state = 'awaiting_client_info' THEN
        NEW.clock_paused_at := clock_timestamp();
        SELECT NEW.clock_paused_at
               + make_interval(days => coalesce((e.terms ->> 'response_period_days')::int, 7))
          INTO NEW.response_due_at
          FROM {S}.engagements e WHERE e.id = OLD.engagement_id;
    ELSIF OLD.state = 'awaiting_client_info' THEN
        NEW.paused_seconds := OLD.paused_seconds
            + floor(extract(epoch FROM clock_timestamp() - OLD.clock_paused_at))::bigint;
        NEW.clock_paused_at := NULL;
        NEW.response_due_at := NULL;
    END IF;
    NEW.state_changed_at := clock_timestamp();
    RETURN NEW;
END $$
-- @@
CREATE OR REPLACE FUNCTION {S}.task_history() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
BEGIN
    IF TG_OP = 'INSERT' OR NEW.state IS DISTINCT FROM OLD.state THEN
        INSERT INTO {S}.task_state_history (tenant_id, task_id, from_state, to_state, actor_id,
                                            reason, changed_at)
        VALUES (NEW.tenant_id, NEW.id, CASE WHEN TG_OP = 'INSERT' THEN NULL ELSE OLD.state END,
                NEW.state, {S}.current_user_id(),
                CASE WHEN TG_OP = 'INSERT' THEN 'Task created' ELSE NEW.state_reason END,
                NEW.state_changed_at);
    END IF;
    RETURN NULL;
END $$
-- @@
CREATE OR REPLACE FUNCTION {S}.quote_guard() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
DECLARE
    v_user uuid := {S}.current_user_id();
    v_task record;
    v_cr record;
    v_line jsonb;
    v_sum numeric := 0;
    v_amount numeric;
    v_pct numeric;
    v_limit numeric;
    v_open numeric;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'quotes are kept, not deleted' USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT t.id, t.state, t.scope_version, t.payment_model, t.engagement_id, e.terms,
           e.fee_currency
      INTO v_task FROM {S}.tasks t JOIN {S}.engagements e ON e.id = t.engagement_id
     WHERE t.id = coalesce(NEW.task_id, OLD.task_id) AND t.tenant_id = NEW.tenant_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'unknown task' USING ERRCODE = 'foreign_key_violation';
    END IF;

    IF TG_OP = 'UPDATE' THEN
        IF OLD.status = 'issued' AND NEW.status = 'superseded' THEN
            IF pg_trigger_depth() < 2 AND NOT {S}.is_platform_admin() THEN
                RAISE EXCEPTION 'a quote is replaced only by a new one'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
        ELSIF OLD.status = 'issued' AND NEW.status = 'withdrawn' THEN
            IF NOT {S}.is_platform_admin() THEN
                RAISE EXCEPTION 'only a platform administrator withdraws a quote'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
        ELSIF OLD.status = 'issued' AND NEW.status IN ('accepted', 'declined') THEN
            IF v_user IS NULL OR NOT {S}.tenant_user_has_role(OLD.tenant_id, v_user,
                                                               ARRAY['client_owner']) THEN
                RAISE EXCEPTION 'only an owner of the client accepts or declines a quote'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            IF NEW.status = 'declined' AND length(btrim(coalesce(NEW.decline_reason, ''))) < 5 THEN
                RAISE EXCEPTION 'give the reason' USING ERRCODE = 'check_violation';
            END IF;
            IF NEW.status = 'accepted' THEN
                IF OLD.valid_until < current_date THEN
                    RAISE EXCEPTION 'this quote has expired' USING ERRCODE = 'check_violation';
                END IF;
                IF OLD.scope_version <> v_task.scope_version THEN
                    RAISE EXCEPTION 'the task changed after this quote; ask for a new one'
                        USING ERRCODE = 'check_violation';
                END IF;
                IF OLD.change_request_id IS NULL AND v_task.state <> 'draft' THEN
                    RAISE EXCEPTION 'the task is no longer a draft'
                        USING ERRCODE = 'check_violation';
                END IF;
                IF OLD.change_request_id IS NOT NULL AND v_task.state NOT IN ({CHANGE_STATES}) THEN
                    RAISE EXCEPTION 'extra scope is accepted only while the task is open'
                        USING ERRCODE = 'check_violation';
                END IF;
                IF v_task.payment_model = 'pay_on_completion' THEN
                    v_limit := (v_task.terms ->> 'credit_limit')::numeric;
                    SELECT coalesce(sum(q.subtotal), 0) INTO v_open FROM {S}.quotes q
                      JOIN {S}.tasks t ON t.id = q.task_id
                     WHERE q.tenant_id = OLD.tenant_id AND q.status = 'accepted'
                       AND t.state IN ({OPEN_STATES});
                    IF v_limit IS NULL OR v_open + OLD.subtotal > v_limit THEN
                        RAISE EXCEPTION 'over the pay-on-completion credit limit (BS 9.3)'
                            USING ERRCODE = 'check_violation';
                    END IF;
                END IF;
            END IF;
            NEW.decided_by := v_user;
            SELECT u.display_name INTO NEW.decided_by_name FROM {S}.users u WHERE u.id = v_user;
            NEW.decided_at := clock_timestamp();
        ELSE
            RAISE EXCEPTION 'a quote cannot go from % to %', OLD.status, NEW.status
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    -- INSERT
    IF v_user IS NULL OR NOT {S}.is_platform_admin() THEN
        RAISE EXCEPTION 'only a platform administrator issues a quote'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.status <> 'issued' THEN
        RAISE EXCEPTION 'a quote starts as issued' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.change_request_id IS NULL THEN
        IF v_task.state <> 'draft' THEN
            RAISE EXCEPTION 'a task quote is for a draft; use a change request'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSE
        SELECT c.status INTO v_cr FROM {S}.change_requests c
         WHERE c.id = NEW.change_request_id AND c.task_id = NEW.task_id FOR UPDATE;
        IF NOT FOUND OR v_cr.status NOT IN ('open', 'quoted') THEN
            RAISE EXCEPTION 'the change request is not open' USING ERRCODE = 'check_violation';
        END IF;
        IF v_task.state NOT IN ({CHANGE_STATES}) THEN
            RAISE EXCEPTION 'the task is not open for extra scope'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    IF NEW.currency <> v_task.fee_currency THEN
        RAISE EXCEPTION 'quotes are in the engagement fee currency %', v_task.fee_currency
            USING ERRCODE = 'check_violation';
    END IF;
    v_pct := CASE WHEN v_task.payment_model = 'advance_balance'
                  THEN (v_task.terms ->> 'advance_percent')::numeric END;
    IF NEW.advance_percent IS DISTINCT FROM v_pct THEN
        RAISE EXCEPTION 'the advance percentage comes from the engagement'
            USING ERRCODE = 'check_violation';
    END IF;
    FOR v_line IN SELECT * FROM jsonb_array_elements(NEW.lines) LOOP
        v_amount := round((v_line ->> 'quantity')::numeric * (v_line ->> 'unit_price')::numeric, 2);
        IF v_amount <> (v_line ->> 'amount')::numeric THEN
            RAISE EXCEPTION 'a quote line does not recompute' USING ERRCODE = 'check_violation';
        END IF;
        v_sum := v_sum + v_amount;
    END LOOP;
    IF v_sum <> NEW.subtotal THEN
        RAISE EXCEPTION 'the quote subtotal does not recompute' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.advance_amount IS DISTINCT FROM round(NEW.subtotal * v_pct / 100, 2) THEN
        RAISE EXCEPTION 'the advance does not recompute' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.subtotal <= 0 AND NOT (v_task.payment_model = 'retainer'
                                  AND NEW.pricing_model = 'retainer_volume') THEN
        RAISE EXCEPTION 'a quote above zero is needed' USING ERRCODE = 'check_violation';
    END IF;
    NEW.scope_version := v_task.scope_version;
    NEW.version := 1 + coalesce((SELECT max(q.version) FROM {S}.quotes q
                                 WHERE q.task_id = NEW.task_id), 0);
    NEW.issued_by := v_user;
    SELECT u.display_name INTO NEW.issued_by_name FROM {S}.users u WHERE u.id = v_user;
    NEW.issued_at := clock_timestamp();
    NEW.decided_by := NULL;
    NEW.decided_at := NULL;
    UPDATE {S}.quotes SET status = 'superseded'
     WHERE task_id = NEW.task_id AND status = 'issued'
       AND change_request_id IS NOT DISTINCT FROM NEW.change_request_id;
    RETURN NEW;
END $$
-- @@
CREATE OR REPLACE FUNCTION {S}.quote_after() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.change_request_id IS NOT NULL THEN
            UPDATE {S}.change_requests SET status = 'quoted', quote_id = NEW.id
             WHERE id = NEW.change_request_id;
        END IF;
        RETURN NULL;
    END IF;
    IF NEW.status = OLD.status THEN
        RETURN NULL;
    END IF;
    IF NEW.change_request_id IS NULL AND NEW.status = 'accepted' THEN
        UPDATE {S}.tasks
           SET state = CASE WHEN payment_model = 'pay_on_completion' THEN 'engagement_confirmed'
                            ELSE 'pending_advance' END,
               state_reason = 'Quote ' || NEW.version || ' accepted'
         WHERE id = NEW.task_id;
    ELSIF NEW.change_request_id IS NOT NULL AND NEW.status IN ('accepted', 'declined') THEN
        UPDATE {S}.change_requests SET status = NEW.status, decided_at = NEW.decided_at
         WHERE id = NEW.change_request_id;
    END IF;
    RETURN NULL;
END $$
-- @@
CREATE OR REPLACE FUNCTION {S}.change_request_guard() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
DECLARE
    v_user uuid := {S}.current_user_id();
    v_state text;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'change requests are kept' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF v_user IS NULL OR NOT ({S}.tenant_user_has_role(NEW.tenant_id, v_user,
                                     ARRAY['client_owner', 'support_ops', 'reviewer'])
                                  OR {S}.is_platform_admin()) THEN
            RAISE EXCEPTION 'only a client owner or AZINCO staff raises a change request'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        SELECT t.state INTO v_state FROM {S}.tasks t
         WHERE t.id = NEW.task_id AND t.tenant_id = NEW.tenant_id;
        IF v_state IS NULL OR v_state NOT IN ({CHANGE_STATES}) THEN
            RAISE EXCEPTION 'change requests are for open tasks (Base Standard 9.4)'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.status <> 'open' THEN
            RAISE EXCEPTION 'a change request starts as open' USING ERRCODE = 'check_violation';
        END IF;
        NEW.raised_by := v_user;
        NEW.raised_at := clock_timestamp();
        NEW.quote_id := NULL;
        RETURN NEW;
    END IF;
    IF OLD.status IN ('open', 'quoted') AND NEW.status = 'quoted' THEN
        IF pg_trigger_depth() < 2 THEN
            RAISE EXCEPTION 'a change request is quoted by issuing a quote'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    ELSIF OLD.status = 'quoted' AND NEW.status IN ('accepted', 'declined') THEN
        IF pg_trigger_depth() < 2 THEN
            RAISE EXCEPTION 'decide on the quote, not the request'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    ELSIF OLD.status IN ('open', 'quoted') AND NEW.status = 'withdrawn' THEN
        IF NOT (v_user = OLD.raised_by OR {S}.is_platform_admin()
                OR {S}.tenant_user_has_role(OLD.tenant_id, v_user, ARRAY['client_owner'])) THEN
            RAISE EXCEPTION 'only who raised it, an owner or an administrator withdraws it'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        UPDATE {S}.quotes SET status = 'withdrawn' WHERE change_request_id = OLD.id
           AND status = 'issued';
        NEW.decided_at := clock_timestamp();
    ELSE
        RAISE EXCEPTION 'a change request cannot go from % to %', OLD.status, NEW.status
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$
-- @@
CREATE OR REPLACE FUNCTION {S}.task_item_guard() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
DECLARE
    v_user uuid := {S}.current_user_id();
    v_state text;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'checklist items are kept' USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT t.state INTO v_state FROM {S}.tasks t WHERE t.id = NEW.task_id
       AND t.tenant_id = NEW.tenant_id;
    IF TG_OP = 'INSERT' THEN
        IF v_state IS DISTINCT FROM 'draft' THEN
            RAISE EXCEPTION 'the checklist is made with the draft task'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;
    IF pg_trigger_depth() >= 2 THEN
        RETURN NEW;  -- status follows the attached documents
    END IF;
    IF (NEW.code, NEW.title, NEW.required, NEW.services) IS DISTINCT FROM
       (OLD.code, OLD.title, OLD.required, OLD.services) THEN
        RAISE EXCEPTION 'checklist items are fixed when made' USING ERRCODE = 'check_violation';
    END IF;
    IF v_user IS NULL OR NOT {S}.tenant_user_has_role(NEW.tenant_id, v_user, {UPLOADERS}) THEN
        RAISE EXCEPTION 'only the client or AZINCO staff update the checklist'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF v_state NOT IN ({DOC_STATES}) THEN
        RAISE EXCEPTION 'the checklist is closed at this stage' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.status = 'not_applicable' THEN
        IF OLD.required THEN
            RAISE EXCEPTION 'a required item cannot be marked not applicable'
                USING ERRCODE = 'check_violation';
        END IF;
        IF length(btrim(coalesce(NEW.note, ''))) < 5 THEN
            RAISE EXCEPTION 'say why it does not apply' USING ERRCODE = 'check_violation';
        END IF;
    ELSIF NEW.status = 'provided' THEN
        RAISE EXCEPTION 'an item is provided by attaching a document'
            USING ERRCODE = 'check_violation';
    END IF;
    NEW.updated_by := v_user;
    NEW.updated_at := clock_timestamp();
    RETURN NEW;
END $$
-- @@
CREATE OR REPLACE FUNCTION {S}.task_document_guard() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
DECLARE
    v_user uuid := {S}.current_user_id();
    v_row record := CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
    v_state text;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'detach and attach again instead' USING ERRCODE = 'check_violation';
    END IF;
    IF v_user IS NULL OR NOT {S}.tenant_user_has_role(v_row.tenant_id, v_user, {UPLOADERS}) THEN
        RAISE EXCEPTION 'only the client or AZINCO staff attach documents'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT t.state INTO v_state FROM {S}.tasks t WHERE t.id = v_row.task_id
       AND t.tenant_id = v_row.tenant_id;
    IF v_state IS NULL OR v_state NOT IN ({DOC_STATES}) THEN
        RAISE EXCEPTION 'documents are attached only before review starts'
            USING ERRCODE = 'check_violation';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NOT EXISTS (SELECT 1 FROM {S}.documents d WHERE d.id = NEW.document_id
                        AND d.tenant_id = NEW.tenant_id AND d.status = 'clean') THEN
            RAISE EXCEPTION 'only a clean, scanned document of this client can be attached'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NOT EXISTS (SELECT 1 FROM {S}.task_checklist_items i WHERE i.id = NEW.item_id
                        AND i.task_id = NEW.task_id) THEN
            RAISE EXCEPTION 'the item belongs to another task' USING ERRCODE = 'check_violation';
        END IF;
        NEW.attached_by := v_user;
        NEW.attached_at := clock_timestamp();
        RETURN NEW;
    END IF;
    RETURN OLD;
END $$
-- @@
CREATE OR REPLACE FUNCTION {S}.task_document_after() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
DECLARE
    v_item uuid := CASE WHEN TG_OP = 'DELETE' THEN OLD.item_id ELSE NEW.item_id END;
BEGIN
    UPDATE {S}.task_checklist_items i
       SET status = CASE WHEN EXISTS (SELECT 1 FROM {S}.task_documents d WHERE d.item_id = i.id)
                         THEN 'provided'
                         WHEN i.status = 'provided' THEN 'needed' ELSE i.status END,
           updated_by = {S}.current_user_id(), updated_at = clock_timestamp()
     WHERE i.id = v_item;
    RETURN NULL;
END $$
"""


def upgrade() -> None:
    op.execute(
        f"""
        CREATE TABLE {S}.task_transitions (
            source          text NOT NULL CHECK (source IN ({STATES})),
            target          text NOT NULL CHECK (target IN ({STATES})),
            payment_model   text NOT NULL CHECK (payment_model IN ('advance_balance',
                                                 'pay_on_completion', 'retainer')),
            actor           text NOT NULL CHECK (actor IN ('client_owner', 'staff',
                                 'reviewer_licensed', 'platform_admin', 'quote', 'payment')),
            reason_required boolean NOT NULL,
            CONSTRAINT pk_task_transitions PRIMARY KEY (source, target, payment_model)
        )
        """
    )
    values = ", ".join(
        f"('{a}', '{b}', '{m}', '{actor}', {str(r).lower()})" for a, b, m, actor, r in TRANSITIONS
    )
    op.execute(f"INSERT INTO {S}.task_transitions VALUES {values}")

    op.execute(
        f"""
        CREATE TABLE {S}.tasks (
            id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id           uuid NOT NULL REFERENCES {S}.tenants(id) ON DELETE CASCADE,
            engagement_id       uuid NOT NULL,
            title               text NOT NULL CHECK (length(btrim(title)) BETWEEN 3 AND 200),
            services            text[] NOT NULL CHECK (cardinality(services) BETWEEN 1 AND 7
                                    AND services <@ ARRAY[{SERVICES}]::text[]),
            period_start        date NOT NULL,
            period_end          date NOT NULL,
            deadline            date NULL,
            priority            text NOT NULL DEFAULT 'normal'
                                CHECK (priority IN ('normal', 'rush')),
            payment_model       text NOT NULL DEFAULT 'advance_balance'
                                CHECK (payment_model IN ('advance_balance', 'pay_on_completion',
                                                         'retainer')),
            state               text NOT NULL DEFAULT 'draft' CHECK (state IN ({STATES})),
            state_reason        text NULL CHECK (state_reason IS NULL
                                                 OR length(state_reason) <= 2000),
            state_changed_at    timestamptz NOT NULL DEFAULT now(),
            scope_version       int NOT NULL DEFAULT 1 CHECK (scope_version >= 1),
            checklist_pack_id   text NOT NULL,
            checklist_version   text NOT NULL,
            checklist_sha256    char(64) NOT NULL CHECK (checklist_sha256 ~ '^[0-9a-f]{{64}}$'),
            clock_paused_at     timestamptz NULL,
            response_due_at     timestamptz NULL,
            paused_seconds      bigint NOT NULL DEFAULT 0 CHECK (paused_seconds >= 0),
            approved_by         uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            approved_by_name    text NULL,
            approval_licence_id uuid NULL REFERENCES {S}.reviewer_licences(id) ON DELETE RESTRICT,
            approved_at         timestamptz NULL,
            created_by          uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            created_at          timestamptz NOT NULL DEFAULT now(),
            updated_at          timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_tasks_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT fk_tasks_engagement FOREIGN KEY (tenant_id, engagement_id)
                REFERENCES {S}.engagements (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT ck_tasks_period CHECK (period_end >= period_start)
        )
        """
    )
    op.execute(f"CREATE INDEX ix_tasks_tenant_state ON {S}.tasks (tenant_id, state)")

    op.execute(
        f"""
        CREATE TABLE {S}.task_state_history (
            id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id   uuid NOT NULL,
            task_id     uuid NOT NULL,
            from_state  text NULL,
            to_state    text NOT NULL,
            actor_id    uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            reason      text NULL,
            changed_at  timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT fk_task_history_task FOREIGN KEY (tenant_id, task_id)
                REFERENCES {S}.tasks (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute(f"CREATE INDEX ix_task_state_history_task ON {S}.task_state_history (task_id)")

    op.execute(
        f"""
        CREATE TABLE {S}.task_checklist_items (
            id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id   uuid NOT NULL,
            task_id     uuid NOT NULL,
            code        text NOT NULL,
            title       text NOT NULL,
            hint        text NOT NULL DEFAULT '',
            required    boolean NOT NULL,
            services    text[] NOT NULL,
            status      text NOT NULL DEFAULT 'needed'
                        CHECK (status IN ('needed', 'provided', 'not_applicable')),
            note        text NULL CHECK (note IS NULL OR length(note) <= 1000),
            updated_by  uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            updated_at  timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_task_checklist_items_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_task_checklist_items_code UNIQUE (task_id, code),
            CONSTRAINT fk_task_checklist_items_task FOREIGN KEY (tenant_id, task_id)
                REFERENCES {S}.tasks (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE {S}.task_documents (
            id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id    uuid NOT NULL,
            task_id      uuid NOT NULL,
            item_id      uuid NOT NULL,
            document_id  uuid NOT NULL,
            attached_by  uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            attached_at  timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_task_documents_document UNIQUE (task_id, document_id),
            CONSTRAINT fk_task_documents_task FOREIGN KEY (tenant_id, task_id)
                REFERENCES {S}.tasks (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fk_task_documents_item FOREIGN KEY (tenant_id, item_id)
                REFERENCES {S}.task_checklist_items (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fk_task_documents_document FOREIGN KEY (tenant_id, document_id)
                REFERENCES {S}.documents (tenant_id, id) ON DELETE RESTRICT
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE {S}.change_requests (
            id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id    uuid NOT NULL,
            task_id      uuid NOT NULL,
            kind         text NOT NULL CHECK (kind IN ('extra_scope', 'client_rework')),
            description  text NOT NULL CHECK (length(btrim(description)) BETWEEN 10 AND 2000),
            status       text NOT NULL DEFAULT 'open'
                         CHECK (status IN ('open', 'quoted', 'accepted', 'declined',
                                           'withdrawn')),
            quote_id     uuid NULL,
            raised_by    uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            raised_at    timestamptz NOT NULL DEFAULT now(),
            decided_at   timestamptz NULL,
            CONSTRAINT uq_change_requests_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT fk_change_requests_task FOREIGN KEY (tenant_id, task_id)
                REFERENCES {S}.tasks (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE {S}.quotes (
            id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id         uuid NOT NULL,
            task_id           uuid NOT NULL,
            change_request_id uuid NULL,
            version           int NOT NULL DEFAULT 1 CHECK (version >= 1),
            status            text NOT NULL DEFAULT 'issued'
                              CHECK (status IN ('issued', 'accepted', 'declined', 'superseded',
                                                'withdrawn')),
            pricing_model     text NOT NULL CHECK (pricing_model IN ('per_document', 'fixed_fee',
                                                                     'retainer_volume')),
            lines             jsonb NOT NULL CHECK (jsonb_typeof(lines) = 'array'
                                                    AND jsonb_array_length(lines) BETWEEN 1 AND 50),
            factors           jsonb NOT NULL DEFAULT '{{}}'::jsonb
                              CHECK (jsonb_typeof(factors) = 'object'),
            includes          text NOT NULL CHECK (length(btrim(includes)) BETWEEN 10 AND 2000),
            requote_triggers  text NOT NULL
                              CHECK (length(btrim(requote_triggers)) BETWEEN 10 AND 2000),
            currency          char(3) NOT NULL CHECK (currency ~ '^[A-Z]{{3}}$'),
            subtotal          numeric(20, 4) NOT NULL CHECK (subtotal >= 0),
            advance_percent   numeric(5, 2) NULL
                              CHECK (advance_percent IS NULL OR advance_percent BETWEEN 0 AND 100),
            advance_amount    numeric(20, 4) NULL
                              CHECK (advance_amount IS NULL OR advance_amount >= 0),
            valid_until       date NOT NULL,
            scope_version     int NOT NULL DEFAULT 1,
            quote_sha256      char(64) NOT NULL CHECK (quote_sha256 ~ '^[0-9a-f]{{64}}$'),
            issued_by         uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            issued_by_name    text NULL,
            issued_at         timestamptz NOT NULL DEFAULT now(),
            decided_by        uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            decided_by_name   text NULL,
            decided_at        timestamptz NULL,
            decline_reason    text NULL CHECK (decline_reason IS NULL
                                               OR length(decline_reason) <= 2000),
            CONSTRAINT uq_quotes_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_quotes_version UNIQUE (task_id, version),
            CONSTRAINT fk_quotes_task FOREIGN KEY (tenant_id, task_id)
                REFERENCES {S}.tasks (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fk_quotes_change_request FOREIGN KEY (tenant_id, change_request_id)
                REFERENCES {S}.change_requests (tenant_id, id) ON DELETE RESTRICT
        )
        """
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_quotes_one_issued_task ON {S}.quotes (task_id) "
        "WHERE status = 'issued' AND change_request_id IS NULL"
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_quotes_one_accepted_task ON {S}.quotes (task_id) "
        "WHERE status = 'accepted' AND change_request_id IS NULL"
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_quotes_one_issued_change ON {S}.quotes (change_request_id) "
        "WHERE status = 'issued'"
    )
    op.execute(
        f"ALTER TABLE {S}.change_requests ADD CONSTRAINT fk_change_requests_quote "
        f"FOREIGN KEY (tenant_id, quote_id) REFERENCES {S}.quotes (tenant_id, id) "
        "ON DELETE RESTRICT"
    )

    for statement in FUNCTIONS.split("\n-- @@\n"):
        op.execute(statement)
    triggers = (
        ("tasks", "trg_tasks_guard", "BEFORE INSERT OR UPDATE OR DELETE", "task_guard"),
        ("tasks", "trg_tasks_history", "AFTER INSERT OR UPDATE", "task_history"),
        ("quotes", "trg_quotes_guard", "BEFORE INSERT OR UPDATE OR DELETE", "quote_guard"),
        ("quotes", "trg_quotes_after", "AFTER INSERT OR UPDATE", "quote_after"),
        (
            "change_requests",
            "trg_change_requests_guard",
            "BEFORE INSERT OR UPDATE OR DELETE",
            "change_request_guard",
        ),
        (
            "task_checklist_items",
            "trg_task_items_guard",
            "BEFORE INSERT OR UPDATE OR DELETE",
            "task_item_guard",
        ),
        (
            "task_documents",
            "trg_task_documents_guard",
            "BEFORE INSERT OR UPDATE OR DELETE",
            "task_document_guard",
        ),
        (
            "task_documents",
            "trg_task_documents_after",
            "AFTER INSERT OR DELETE",
            "task_document_after",
        ),
    )
    for table, name, when, fn in triggers:
        op.execute(
            f"CREATE TRIGGER {name} {when} ON {S}.{table} FOR EACH ROW EXECUTE FUNCTION {S}.{fn}()"
        )

    op.execute(
        f"GRANT SELECT ON {S}.task_transitions TO azinco_app, azinco_worker, "
        "azinco_audit, azinco_readonly"
    )
    op.execute(f"ALTER TABLE {S}.task_transitions ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {S}.task_transitions FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY task_transitions_read_all ON {S}.task_transitions FOR SELECT USING (true)"
    )
    grants = {
        "tasks": "SELECT, INSERT, UPDATE (title, services, period_start, period_end, deadline, "
        "priority, state, state_reason)",
        "task_state_history": "SELECT",
        "task_checklist_items": "SELECT, INSERT, UPDATE (status, note)",
        "task_documents": "SELECT, INSERT, DELETE",
        "change_requests": "SELECT, INSERT, UPDATE (status)",
        "quotes": "SELECT, INSERT, UPDATE (status, decline_reason)",
    }
    for table, grant in grants.items():
        op.execute(f"GRANT {grant} ON {S}.{table} TO azinco_app")
        op.execute(f"GRANT SELECT ON {S}.{table} TO azinco_worker, azinco_audit, azinco_readonly")
        op.execute(f"ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_isolation ON {S}.{table} FOR ALL "
            f"USING (tenant_id = {S}.current_tenant_id()) "
            f"WITH CHECK (tenant_id = {S}.current_tenant_id())"
        )
    for fn in ("task_processing_allowed(uuid)", "task_payment_recorded(uuid, text)"):
        op.execute(f"REVOKE ALL ON FUNCTION {S}.{fn} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {S}.{fn} TO azinco_app, azinco_worker")


def downgrade() -> None:
    op.execute(f"ALTER TABLE {S}.change_requests DROP CONSTRAINT fk_change_requests_quote")
    for table in (
        "quotes",
        "change_requests",
        "task_documents",
        "task_checklist_items",
        "task_state_history",
        "tasks",
        "task_transitions",
    ):
        op.execute(f"DROP TABLE {S}.{table}")
    for fn in (
        "task_document_after()",
        "task_document_guard()",
        "task_item_guard()",
        "change_request_guard()",
        "quote_after()",
        "quote_guard()",
        "task_history()",
        "task_guard()",
        "task_processing_allowed(uuid)",
        "task_payment_recorded(uuid, text)",
    ):
        op.execute(f"DROP FUNCTION {S}.{fn}")

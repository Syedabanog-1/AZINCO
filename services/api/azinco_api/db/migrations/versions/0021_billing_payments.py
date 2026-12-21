"""Invoices, payments, FX at payment time, webhooks and settlement reconciliation.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-20

Phase 1, Step 1.6 [SANDBOX]. Sources: Base Standard §5.1 (no processing before the advance;
deliverables only after the balance; FX recorded at each payment; reporting in client and platform
base currency), §5.2 (webhooks idempotent, signature-verified, reconciled daily against settlement
reports), §5.3 (Option A: "In Escrow (Work Active)" is a task status), §4.3 (payment moves), §9.3
(late payment ends pay on completion); PI §3 (Banking Channels); ADR-0009, ADR-0011, ADR-0027.

* `app.fx_rates`: PKR per unit of a currency for a date (SBP M2M READY, ADR-0009). Rows from the
  sandbox seeder carry source `SANDBOX` and are refused in production by the API.
* `app.payment_providers`: back-office provider list. Client screens show only the display group
  ("Banking Channels" or "Card"), never the provider.
* `app.invoices`: made by the database when a task reaches Pending Advance (advance), Pending
  Balance Approval (balance) or Pending Payment (full), from the accepted quotes. A zero invoice is
  settled at once.
* `app.checkouts`, `app.payments`: a payment is recorded only by the billing system user, for the
  exact amount and currency of an open invoice, with its USD and PKR amounts recomputed here.
  Recording it settles the invoice and moves the task (In Escrow / Completed & Settled).
* `app.webhook_events`, `app.settlement_runs`: platform-level, no client data beyond references.
* `app.task_payment_recorded()` now answers from paid invoices (it returned false in 0020).
* A pay-on-completion quote cannot be accepted after a late payment by the client (§9.3).
"""

from __future__ import annotations

from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels = None
depends_on = None

S = "app"
DEFINER = "SECURITY DEFINER SET search_path = pg_catalog, public, app"
SYSTEM_USER = "00000000-0000-4000-8000-00000000b111"

FUNCTIONS = f"""
CREATE OR REPLACE FUNCTION {S}.task_payment_recorded(p_task uuid, p_target text)
RETURNS boolean LANGUAGE sql STABLE {DEFINER} AS $$
    SELECT EXISTS (
        SELECT 1 FROM {S}.invoices i
         WHERE i.task_id = p_task AND i.status = 'paid'
           AND ((p_target = 'in_escrow' AND i.kind = 'advance')
                OR (p_target = 'completed_settled' AND i.kind IN ('balance', 'full'))))
$$
-- @@
CREATE OR REPLACE FUNCTION {S}.make_invoice(p_task uuid, p_kind text) RETURNS void
LANGUAGE plpgsql {DEFINER} AS $$
DECLARE
    v_t record;
    v_task_quote record;
    v_changes numeric;
    v_amount numeric;
    v_number text;
    v_due int;
BEGIN
    SELECT t.id, t.tenant_id, t.engagement_id, e.fee_currency, e.terms
      INTO v_t FROM {S}.tasks t JOIN {S}.engagements e ON e.id = t.engagement_id
     WHERE t.id = p_task;
    SELECT q.id, q.subtotal, coalesce(q.advance_amount, 0) AS advance INTO v_task_quote
      FROM {S}.quotes q
     WHERE q.task_id = p_task AND q.status = 'accepted' AND q.change_request_id IS NULL;
    SELECT coalesce(sum(q.subtotal), 0) INTO v_changes FROM {S}.quotes q
     WHERE q.task_id = p_task AND q.status = 'accepted' AND q.change_request_id IS NOT NULL;
    v_amount := CASE p_kind
        WHEN 'advance' THEN CASE WHEN v_task_quote.advance > 0 THEN v_task_quote.advance
                                 ELSE v_task_quote.subtotal END
        WHEN 'balance' THEN v_task_quote.subtotal + v_changes
                            - coalesce((SELECT sum(i.amount) FROM {S}.invoices i
                                         WHERE i.task_id = p_task AND i.kind = 'advance'
                                           AND i.status = 'paid'), 0)
        ELSE v_task_quote.subtotal + v_changes END;
    IF v_amount < 0 THEN
        RAISE EXCEPTION 'the invoice would be negative' USING ERRCODE = 'check_violation';
    END IF;
    v_due := coalesce((v_t.terms ->> 'invoice_due_days')::int, 14);
    SELECT 'INV-' || to_char(clock_timestamp(), 'YYYY') || '-'
           || lpad((count(*) + 1)::text, 5, '0')
      INTO v_number FROM {S}.invoices i WHERE i.tenant_id = v_t.tenant_id;
    INSERT INTO {S}.invoices (tenant_id, task_id, number, kind, status, currency, amount,
                              breakdown, due_at, paid_at)
    VALUES (v_t.tenant_id, p_task, v_number, p_kind,
            CASE WHEN v_amount = 0 THEN 'paid' ELSE 'issued' END,
            v_t.fee_currency, v_amount,
            jsonb_build_object('task_quote_id', v_task_quote.id,
                               'task_quote_subtotal', v_task_quote.subtotal::text,
                               'advance_in_quote', v_task_quote.advance::text,
                               'change_quotes_subtotal', v_changes::text),
            clock_timestamp() + make_interval(days => v_due),
            CASE WHEN v_amount = 0 THEN clock_timestamp() END);
END $$
-- @@
CREATE OR REPLACE FUNCTION {S}.task_billing() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
BEGIN
    IF NEW.state IS DISTINCT FROM OLD.state THEN
        IF NEW.state = 'pending_advance' THEN
            PERFORM {S}.make_invoice(NEW.id, 'advance');
        ELSIF NEW.state = 'pending_balance_approval' THEN
            PERFORM {S}.make_invoice(NEW.id, 'balance');
        ELSIF NEW.state = 'pending_payment' THEN
            PERFORM {S}.make_invoice(NEW.id, 'full');
        ELSIF NEW.state IN ('cancelled', 'closed') THEN
            UPDATE {S}.invoices SET status = 'void' WHERE task_id = NEW.id AND status = 'issued';
        END IF;
    END IF;
    RETURN NULL;
END $$
-- @@
CREATE OR REPLACE FUNCTION {S}.invoice_guard() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'invoices are kept' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF pg_trigger_depth() < 2 THEN
            RAISE EXCEPTION 'invoices are made by the billing rules, not by hand'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN NEW;
    END IF;
    IF (NEW.amount, NEW.currency, NEW.kind, NEW.task_id, NEW.number)
       IS DISTINCT FROM (OLD.amount, OLD.currency, OLD.kind, OLD.task_id, OLD.number) THEN
        RAISE EXCEPTION 'an invoice is never changed; void it and issue another'
            USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.status = 'issued' AND NEW.status = 'paid' THEN
        IF pg_trigger_depth() < 2 OR NEW.payment_id IS NULL THEN
            RAISE EXCEPTION 'an invoice is paid only by a recorded payment'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    ELSIF OLD.status = 'issued' AND NEW.status = 'void' THEN
        IF pg_trigger_depth() < 2 THEN
            RAISE EXCEPTION 'an invoice is voided with its task'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    ELSIF NEW.status IS DISTINCT FROM OLD.status THEN
        RAISE EXCEPTION 'an invoice cannot go from % to %', OLD.status, NEW.status
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$
-- @@
CREATE OR REPLACE FUNCTION {S}.payment_guard() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
DECLARE
    v_inv record;
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'payments are never changed or deleted'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF {S}.current_user_id() IS DISTINCT FROM '{SYSTEM_USER}'::uuid THEN
        RAISE EXCEPTION 'payments are recorded only from a verified provider event'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT i.status, i.amount, i.currency INTO v_inv FROM {S}.invoices i
     WHERE i.id = NEW.invoice_id AND i.tenant_id = NEW.tenant_id FOR UPDATE;
    IF NOT FOUND OR v_inv.status <> 'issued' THEN
        RAISE EXCEPTION 'the invoice is not open' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.amount <> v_inv.amount OR NEW.currency <> v_inv.currency THEN
        RAISE EXCEPTION 'the payment does not match the invoice' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.amount_base <> round(NEW.amount * NEW.fx_rate_usd, 4)
       OR NEW.amount_pkr <> round(NEW.amount * NEW.fx_rate_pkr, 4) THEN
        RAISE EXCEPTION 'the converted amounts do not recompute' USING ERRCODE = 'check_violation';
    END IF;
    IF (NEW.currency = 'USD' AND NEW.fx_rate_usd <> 1)
       OR (NEW.currency = 'PKR' AND NEW.fx_rate_pkr <> 1) THEN
        RAISE EXCEPTION 'a currency converts to itself at 1' USING ERRCODE = 'check_violation';
    END IF;
    NEW.recorded_at := clock_timestamp();
    RETURN NEW;
END $$
-- @@
CREATE OR REPLACE FUNCTION {S}.payment_after() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
DECLARE
    v_inv record;
BEGIN
    UPDATE {S}.invoices SET status = 'paid', paid_at = NEW.received_at, payment_id = NEW.id
     WHERE id = NEW.invoice_id RETURNING task_id, kind INTO v_inv;
    IF NEW.checkout_id IS NOT NULL THEN
        UPDATE {S}.checkouts SET status = 'completed' WHERE id = NEW.checkout_id;
    END IF;
    UPDATE {S}.tasks
       SET state = CASE v_inv.kind WHEN 'advance' THEN 'in_escrow' ELSE 'completed_settled' END,
           state_reason = CASE v_inv.kind WHEN 'advance' THEN 'Advance received'
                               ELSE 'Payment received' END
     WHERE id = v_inv.task_id
       AND state = CASE v_inv.kind WHEN 'advance' THEN 'pending_advance'
                       ELSE (SELECT CASE WHEN t.payment_model = 'pay_on_completion'
                                         THEN 'pending_payment' ELSE 'pending_balance_approval' END
                               FROM {S}.tasks t WHERE t.id = v_inv.task_id) END;
    RETURN NULL;
END $$
-- @@
CREATE OR REPLACE FUNCTION {S}.client_paid_late(p_tenant uuid) RETURNS boolean
LANGUAGE sql STABLE {DEFINER} AS $$
    SELECT EXISTS (SELECT 1 FROM {S}.invoices i WHERE i.tenant_id = p_tenant
                     AND ((i.status = 'paid' AND i.paid_at > i.due_at)
                          OR (i.status = 'issued' AND i.due_at < clock_timestamp())))
$$
-- @@
CREATE OR REPLACE FUNCTION {S}.quote_late_payment_guard() RETURNS trigger
LANGUAGE plpgsql {DEFINER} AS $$
BEGIN
    IF OLD.status = 'issued' AND NEW.status = 'accepted'
       AND (SELECT t.payment_model FROM {S}.tasks t WHERE t.id = OLD.task_id) = 'pay_on_completion'
       AND {S}.client_paid_late(OLD.tenant_id) THEN
        RAISE EXCEPTION 'late payment: work moves to advance and balance (BS 9.3)'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$
-- @@
CREATE OR REPLACE FUNCTION {S}.payments_for_settlement(p_provider text, p_day date)
RETURNS TABLE (payment_id uuid, tenant_id uuid, provider_ref text, amount numeric,
               currency char(3), received_at timestamptz)
LANGUAGE plpgsql STABLE {DEFINER} AS $$
BEGIN
    IF NOT ({S}.is_platform_admin()
            OR {S}.current_user_id() IS NOT DISTINCT FROM '{SYSTEM_USER}'::uuid) THEN
        RAISE EXCEPTION 'platform administrators only' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN QUERY
    SELECT p.id, p.tenant_id, p.provider_ref, p.amount, p.currency, p.received_at
      FROM {S}.payments p
     WHERE p.provider_code = p_provider
       AND (p.received_at AT TIME ZONE 'Asia/Karachi')::date = p_day;
END $$
"""


def upgrade() -> None:
    op.execute(
        f"""
        CREATE TABLE {S}.fx_rates (
            id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            rate_date         date NOT NULL,
            currency          char(3) NOT NULL CHECK (currency ~ '^[A-Z]{{3}}$'
                                                      AND currency <> 'PKR'),
            pkr_per_unit      numeric(20, 10) NOT NULL CHECK (pkr_per_unit > 0),
            source            text NOT NULL CHECK (source IN ('SBP-M2M', 'SANDBOX')),
            source_doc_url    text NULL,
            source_doc_sha256 char(64) NULL CHECK (source_doc_sha256 ~ '^[0-9a-f]{{64}}$'),
            captured_at       timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_fx_rates_day UNIQUE (rate_date, currency, source)
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE {S}.payment_providers (
            code          text PRIMARY KEY CHECK (code ~ '^[a-z][a-z0-9_]{{2,40}}$'),
            segment       text NOT NULL CHECK (segment IN ('domestic', 'international')),
            display_group text NOT NULL CHECK (display_group IN ('banking_channels', 'card')),
            enabled       boolean NOT NULL DEFAULT false,
            sandbox       boolean NOT NULL DEFAULT true,
            created_at    timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        f"INSERT INTO {S}.payment_providers (code, segment, display_group, enabled, sandbox) "
        "VALUES ('mock_banking', 'domestic', 'banking_channels', true, true), "
        "('stripe', 'international', 'card', true, true)"
    )
    op.execute(
        f"""
        CREATE TABLE {S}.invoices (
            id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id   uuid NOT NULL,
            task_id     uuid NOT NULL,
            number      text NOT NULL,
            kind        text NOT NULL CHECK (kind IN ('advance', 'balance', 'full')),
            status      text NOT NULL DEFAULT 'issued' CHECK (status IN ('issued', 'paid', 'void')),
            currency    char(3) NOT NULL CHECK (currency ~ '^[A-Z]{{3}}$'),
            amount      numeric(20, 4) NOT NULL CHECK (amount >= 0),
            breakdown   jsonb NOT NULL DEFAULT '{{}}'::jsonb,
            issued_at   timestamptz NOT NULL DEFAULT now(),
            due_at      timestamptz NOT NULL,
            paid_at     timestamptz NULL,
            payment_id  uuid NULL,
            CONSTRAINT uq_invoices_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_invoices_number UNIQUE (tenant_id, number),
            CONSTRAINT fk_invoices_task FOREIGN KEY (tenant_id, task_id)
                REFERENCES {S}.tasks (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_invoices_one_per_kind ON {S}.invoices (task_id, kind) "
        "WHERE status <> 'void'"
    )
    op.execute(
        f"""
        CREATE TABLE {S}.checkouts (
            id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       uuid NOT NULL,
            invoice_id      uuid NOT NULL,
            provider_code   text NOT NULL REFERENCES {S}.payment_providers(code),
            provider_ref    text NULL,
            redirect_url    text NULL CHECK (redirect_url IS NULL
                                             OR redirect_url ~ '^https://'),
            status          text NOT NULL DEFAULT 'open'
                            CHECK (status IN ('open', 'completed', 'expired', 'failed')),
            created_by      uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            created_at      timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_checkouts_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT fk_checkouts_invoice FOREIGN KEY (tenant_id, invoice_id)
                REFERENCES {S}.invoices (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_checkouts_provider_ref ON {S}.checkouts (provider_code, "
        "provider_ref) WHERE provider_ref IS NOT NULL"
    )
    op.execute(
        f"""
        CREATE TABLE {S}.payments (
            id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id     uuid NOT NULL,
            invoice_id    uuid NOT NULL,
            checkout_id   uuid NULL,
            provider_code text NOT NULL REFERENCES {S}.payment_providers(code),
            provider_ref  text NOT NULL,
            event_id      text NOT NULL,
            amount        numeric(20, 4) NOT NULL CHECK (amount > 0),
            currency      char(3) NOT NULL,
            fx_rate_usd   numeric(20, 10) NOT NULL CHECK (fx_rate_usd > 0),
            fx_rate_pkr   numeric(20, 10) NOT NULL CHECK (fx_rate_pkr > 0),
            fx_rate_date  date NULL,
            fx_source     text NOT NULL,
            fx_rate_ids   uuid[] NOT NULL DEFAULT '{{}}',
            amount_base   numeric(20, 4) NOT NULL,
            amount_pkr    numeric(20, 4) NOT NULL,
            received_at   timestamptz NOT NULL,
            recorded_at   timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_payments_provider_ref UNIQUE (provider_code, provider_ref),
            CONSTRAINT uq_payments_invoice UNIQUE (invoice_id),
            CONSTRAINT fk_payments_invoice FOREIGN KEY (tenant_id, invoice_id)
                REFERENCES {S}.invoices (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT fk_payments_checkout FOREIGN KEY (tenant_id, checkout_id)
                REFERENCES {S}.checkouts (tenant_id, id) ON DELETE RESTRICT
        )
        """
    )
    op.execute(
        f"ALTER TABLE {S}.invoices ADD CONSTRAINT fk_invoices_payment FOREIGN KEY (payment_id) "
        f"REFERENCES {S}.payments(id) ON DELETE RESTRICT"
    )
    op.execute(
        f"""
        CREATE TABLE {S}.webhook_events (
            id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            provider_code   text NOT NULL REFERENCES {S}.payment_providers(code),
            event_id        text NOT NULL CHECK (length(event_id) BETWEEN 1 AND 255),
            event_type      text NOT NULL,
            payload_sha256  char(64) NOT NULL,
            summary         jsonb NOT NULL DEFAULT '{{}}'::jsonb,
            status          text NOT NULL DEFAULT 'received'
                            CHECK (status IN ('received', 'processed', 'ignored', 'exception')),
            reason          text NULL,
            received_at     timestamptz NOT NULL DEFAULT now(),
            processed_at    timestamptz NULL,
            attempts        int NOT NULL DEFAULT 1,
            CONSTRAINT uq_webhook_events_event UNIQUE (provider_code, event_id)
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE {S}.settlement_runs (
            id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            provider_code   text NOT NULL REFERENCES {S}.payment_providers(code),
            settlement_date date NOT NULL,
            report_source   text NOT NULL CHECK (report_source IN ('provider', 'upload', 'mock')),
            report_sha256   char(64) NOT NULL,
            matched         int NOT NULL CHECK (matched >= 0),
            exceptions      jsonb NOT NULL DEFAULT '[]'::jsonb,
            status          text NOT NULL CHECK (status IN ('clean', 'exceptions')),
            run_by          uuid NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            run_at          timestamptz NOT NULL DEFAULT now()
        )
        """
    )

    # The billing system user: payments are recorded under it, from verified provider events.
    op.execute(f"ALTER TABLE {S}.users NO FORCE ROW LEVEL SECURITY")
    op.execute(
        f"INSERT INTO {S}.users (id, email, display_name, password_hash, user_type, status) "
        f"VALUES ('{SYSTEM_USER}', 'billing-system@azinco.invalid', 'AZINCO billing (system)', "
        "NULL, 'system', 'disabled')"
    )
    op.execute(f"ALTER TABLE {S}.users FORCE ROW LEVEL SECURITY")

    for statement in FUNCTIONS.split("\n-- @@\n"):
        op.execute(statement)
    triggers = (
        ("tasks", "trg_tasks_billing", "AFTER UPDATE", "task_billing"),
        ("invoices", "trg_invoices_guard", "BEFORE INSERT OR UPDATE OR DELETE", "invoice_guard"),
        ("payments", "trg_payments_guard", "BEFORE INSERT OR UPDATE OR DELETE", "payment_guard"),
        ("payments", "trg_payments_after", "AFTER INSERT", "payment_after"),
        ("quotes", "trg_quotes_late_payment", "BEFORE UPDATE", "quote_late_payment_guard"),
    )
    for table, name, when, fn in triggers:
        op.execute(
            f"CREATE TRIGGER {name} {when} ON {S}.{table} FOR EACH ROW EXECUTE FUNCTION {S}.{fn}()"
        )

    # Platform tables: readable by the API; written by the API through its own checks.
    platform = {
        "fx_rates": "SELECT, INSERT",
        "payment_providers": "SELECT",
        "webhook_events": "SELECT, INSERT, "
        "UPDATE (status, reason, processed_at, attempts, summary)",
        "settlement_runs": "SELECT, INSERT",
    }
    for table, grant in platform.items():
        op.execute(f"GRANT {grant} ON {S}.{table} TO azinco_app")
        op.execute(f"GRANT SELECT ON {S}.{table} TO azinco_worker, azinco_audit, azinco_readonly")
        op.execute(f"ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_platform ON {S}.{table} FOR ALL USING (true) WITH CHECK (true)"
        )
    tenant = {
        "invoices": "SELECT",
        "checkouts": "SELECT, INSERT, UPDATE (provider_ref, redirect_url, status)",
        "payments": "SELECT, INSERT",
    }
    for table, grant in tenant.items():
        op.execute(f"GRANT {grant} ON {S}.{table} TO azinco_app")
        op.execute(f"GRANT SELECT ON {S}.{table} TO azinco_worker, azinco_audit, azinco_readonly")
        op.execute(f"ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_isolation ON {S}.{table} FOR ALL "
            f"USING (tenant_id = {S}.current_tenant_id()) "
            f"WITH CHECK (tenant_id = {S}.current_tenant_id())"
        )
    op.execute(
        f"CREATE POLICY payments_platform_settlement ON {S}.payments FOR SELECT "
        "TO azinco_migrator USING (true)"
    )
    for fn in (
        "client_paid_late(uuid)",
        "payments_for_settlement(text, date)",
        "make_invoice(uuid, text)",
    ):
        op.execute(f"REVOKE ALL ON FUNCTION {S}.{fn} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {S}.client_paid_late(uuid) TO azinco_app")
    op.execute(f"GRANT EXECUTE ON FUNCTION {S}.payments_for_settlement(text, date) TO azinco_app")


def downgrade() -> None:
    op.execute(f"DROP POLICY IF EXISTS payments_platform_settlement ON {S}.payments")
    for table, name in (("tasks", "trg_tasks_billing"), ("quotes", "trg_quotes_late_payment")):
        op.execute(f"DROP TRIGGER {name} ON {S}.{table}")
    op.execute(f"ALTER TABLE {S}.invoices DROP CONSTRAINT fk_invoices_payment")
    for table in (
        "settlement_runs",
        "webhook_events",
        "payments",
        "checkouts",
        "invoices",
        "payment_providers",
        "fx_rates",
    ):
        op.execute(f"DROP TABLE {S}.{table}")
    for fn in (
        "payments_for_settlement(text, date)",
        "quote_late_payment_guard()",
        "client_paid_late(uuid)",
        "payment_after()",
        "payment_guard()",
        "invoice_guard()",
        "task_billing()",
        "make_invoice(uuid, text)",
    ):
        op.execute(f"DROP FUNCTION {S}.{fn}")
    op.execute(
        f"CREATE OR REPLACE FUNCTION {S}.task_payment_recorded(p_task uuid, p_target text) "
        f"RETURNS boolean LANGUAGE sql STABLE {DEFINER} AS $$ SELECT false $$"
    )
    op.execute(f"ALTER TABLE {S}.users NO FORCE ROW LEVEL SECURITY")
    op.execute(f"DELETE FROM {S}.users WHERE id = '{SYSTEM_USER}'")
    op.execute(f"ALTER TABLE {S}.users FORCE ROW LEVEL SECURITY")

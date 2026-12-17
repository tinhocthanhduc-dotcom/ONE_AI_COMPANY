"""ONE-177 (ADR-0008 PR 5, D9): the platform admin resets an organization's data.

- platform_org_reset(session, org, typed_slug, step): D6 confirmation in the database (slug typed back and a fresh TOTP
  step of the signed-in admin, same replay rule as sign-in), a backup of that organization begun by that admin in the
  last 30 minutes (the service always backs up first), at most 2 resets in 24 hours for the platform, never an
  organization with ledger money records (ONE's own books). Deletes the organization's rows of every table in
  platform_reset_tables() (tenant_tables.RESET: the business group minus the agents' work trail that kept tables point
  to), children before parents, and records the row counts in audit_events ('org.reset') and platform_audit_events.
- Append-only guards (forbid_mutation, case_drafts_guard, app_outbox_keep_live) let a DELETE through only for one_owner
  inside a transaction that recorded a 'platform.org_reset' event for that organization (the definer function above).
  one_owner-owned functions are the only writers of platform_audit_events, so no other role or function can open it.
"""
from alembic import op

revision = "102_platform_org_reset"
down_revision = "101_platform_backup"
branch_labels = None
depends_on = None

# tenant_tables.RESET when this migration was written (test_admin177 checks they still match).
RESET_TABLES = (
    "ad_plans", "ad_spend", "agent_reports", "app_briefs", "app_inquiries", "app_outbox", "app_results",
    "app_reviews", "app_tasks", "autonomy_sends", "bank_transactions", "biz_contracts", "biz_conversations",
    "biz_customers", "biz_equipment", "biz_ink_calls", "biz_inventory", "biz_order_fees", "biz_order_lines",
    "biz_order_recipients", "biz_orders", "biz_post_metrics", "biz_products", "biz_quotes", "biz_receipts",
    "biz_receivables", "biz_reviews", "biz_search_terms", "biz_service_tickets", "bulk_email_recipients",
    "case_drafts", "case_events", "case_quotes", "cases", "collection_subjects", "contact_consents",
    "content_plan_items", "contract_items", "contracts", "daily_briefs", "dev_tickets", "effect_assignments",
    "goals", "inquiries", "kpi_targets", "ledger_capital", "ledger_customers", "ledger_einvoice_refs",
    "ledger_expenses", "ledger_invoices", "ledger_new_customer_months", "ledger_payments", "ledger_subscriptions",
    "messenger_intake_status", "messenger_seen", "new_customer_reviews", "one_leads", "outbound_actions",
    "prospects", "recurring_plans", "review_asks", "review_replies", "sent_messages", "source_comparisons",
    "source_files", "staff_targets", "stock_moves", "support_tickets", "sync_runs", "web_form_status",
)
NEW = ("platform_org_reset(bytea, uuid, text, bigint)",)
OLD = ("platform_login_lookup(text)", "platform_login_failed(uuid)", "platform_session_issue(bytea, uuid, bigint)",
       "platform_session_lookup(bytea)", "platform_session_revoke(bytea)", "platform_org_list(bytea)",
       "platform_org_create(bytea, text, text, text, text, text, bigint, jsonb, jsonb, text[])",
       "platform_org_rename(bytea, uuid, text)", "platform_org_set_status(bytea, uuid, text, text)",
       "platform_org_owners(bytea, uuid)", "platform_owner_password_set(bytea, uuid, uuid, text, bigint, text)",
       "platform_backup_begin(bytea, uuid)", "platform_backup_rows(bytea, uuid, text)")

# Lets OLD through only for one_owner in the transaction of a platform reset of OLD's organization. Nested IFs: other
# roles (one_app deleting a closed outbox row) must never reach the query, they cannot read platform_audit_events.
WIPE = """IF current_user = 'one_owner' AND TG_OP = 'DELETE' THEN
        IF EXISTS (SELECT 1 FROM public.platform_audit_events e
            WHERE e.organization_id = (to_jsonb(OLD) ->> 'organization_id')::uuid AND e.action = 'platform.org_reset'
              AND e.metadata ->> 'txid' = txid_current()::text) THEN
          RETURN OLD;
        END IF;
      END IF;
      """

FORBID_OLD = """
    CREATE OR REPLACE FUNCTION forbid_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) THEN
        RETURN COALESCE(NEW, OLD);
      END IF;
      RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = '42501';
    END $$;"""
FORBID_NEW = f"""
    CREATE OR REPLACE FUNCTION forbid_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) THEN
        RETURN COALESCE(NEW, OLD);
      END IF;
      {WIPE}RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = '42501';
    END $$;"""

DRAFTS = """
    CREATE OR REPLACE FUNCTION case_drafts_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_OP = 'UPDATE' THEN
        IF OLD.status <> 'pending' THEN
          RAISE EXCEPTION 'case draft already decided';
        END IF;
        IF NEW.id <> OLD.id OR NEW.organization_id <> OLD.organization_id OR NEW.case_id <> OLD.case_id
            OR NEW.step_key <> OLD.step_key OR NEW.step_started_at <> OLD.step_started_at
            OR NEW.template_key <> OLD.template_key OR NEW.agent_id IS DISTINCT FROM OLD.agent_id
            OR NEW.created_at <> OLD.created_at THEN
          RAISE EXCEPTION 'case draft identity cannot change';
        END IF;
        -- ONE-148: the agent's first text is written once, from the text it replaces, and never changes after.
        IF NEW.original_body IS DISTINCT FROM OLD.original_body
            AND NOT (OLD.original_body IS NULL AND NEW.original_body = OLD.body) THEN
          RAISE EXCEPTION 'case draft original text cannot change';
        END IF;
        IF NEW.status = 'pending' THEN
          IF NEW.decided_by IS NOT NULL OR NEW.decided_at IS NOT NULL THEN
            RAISE EXCEPTION 'pending case draft cannot carry a decision';
          END IF;
        ELSIF NEW.body <> OLD.body OR NEW.original_body IS DISTINCT FROM OLD.original_body
            OR NEW.edited_by IS DISTINCT FROM OLD.edited_by OR NEW.edited_at IS DISTINCT FROM OLD.edited_at THEN
          RAISE EXCEPTION 'case draft text cannot change when it is decided';
        END IF;
        RETURN NEW;
      END IF;
      {wipe}IF OLD.status = 'pending' THEN
        RAISE EXCEPTION 'pending case draft cannot be deleted';
      END IF;
      RETURN OLD;
    END $$;"""

OUTBOX = """
    CREATE OR REPLACE FUNCTION app_outbox_keep_live() RETURNS trigger LANGUAGE plpgsql
      SET search_path = pg_catalog, public AS $$
    BEGIN
      {wipe}IF OLD.status IN ('queued', 'claimed') THEN
        RAISE EXCEPTION 'app_outbox message is still with the app';
      END IF;
      RETURN OLD;
    END $$;"""


def grant_function(functions):
    return f"""
    CREATE OR REPLACE FUNCTION grant_one_platform() RETURNS void LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
    BEGIN
      IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'one_platform') THEN
        RETURN;
      END IF;
      GRANT USAGE ON SCHEMA public TO one_platform;
      GRANT EXECUTE ON FUNCTION {", ".join(functions)} TO one_platform;
    END $$;
    REVOKE ALL ON FUNCTION grant_one_platform() FROM PUBLIC;
    SELECT grant_one_platform();
    """


def upgrade():
    tables = ", ".join(f"'{t}'" for t in RESET_TABLES)
    op.execute(f"""
    -- The tables a reset empties (tenant_tables.RESET). Internal: not granted to anyone.
    CREATE FUNCTION platform_reset_tables() RETURNS text[] LANGUAGE sql IMMUTABLE AS $$ SELECT ARRAY[{tables}]::text[] $$;
    REVOKE ALL ON FUNCTION platform_reset_tables() FROM PUBLIC;
    """)
    op.execute(FORBID_NEW)
    op.execute(DRAFTS.replace("{wipe}", WIPE))
    op.execute(OUTBOX.replace("{wipe}", WIPE))
    op.execute(r"""
    CREATE FUNCTION platform_org_reset(p_session bytea, p_org uuid, p_typed_slug text, p_step bigint)
      RETURNS bigint
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v_admin uuid := public.platform_session_admin(p_session);
      v_now bigint := floor(extract(epoch FROM clock_timestamp()) / 30)::bigint;
      v_last bigint;
      v_slug text;
      v_left text[];
      v_next text[];
      v_table text;
      v_count bigint;
      v_counts jsonb := '{}'::jsonb;
      v_total bigint := 0;
    BEGIN
      IF v_admin IS NULL THEN RAISE EXCEPTION 'platform:session'; END IF;
      SELECT totp_last_step INTO v_last FROM public.platform_admins WHERE id = v_admin FOR UPDATE;
      IF p_step IS NULL OR abs(p_step - v_now) > 1 THEN RAISE EXCEPTION 'platform:totp_step'; END IF;
      IF v_last IS NOT NULL AND p_step <= v_last THEN RAISE EXCEPTION 'platform:totp_reused'; END IF;
      UPDATE public.platform_admins SET totp_last_step = p_step, updated_at = now() WHERE id = v_admin;
      PERFORM set_config('app.organization_id', p_org::text, true);
      SELECT slug INTO v_slug FROM public.organizations WHERE id = p_org AND deleted_at IS NULL FOR UPDATE;
      IF NOT FOUND THEN RAISE EXCEPTION 'platform:not_found'; END IF;
      IF p_typed_slug IS DISTINCT FROM v_slug THEN RAISE EXCEPTION 'platform:confirm'; END IF;
      IF NOT EXISTS (SELECT 1 FROM public.platform_audit_events e WHERE e.admin_id = v_admin AND e.organization_id = p_org
          AND e.action = 'platform.backup' AND e.created_at > now() - interval '30 minutes') THEN
        RAISE EXCEPTION 'platform:backup_first';
      END IF;
      IF EXISTS (SELECT 1 FROM public.ledger_invoices WHERE organization_id = p_org)
         OR EXISTS (SELECT 1 FROM public.ledger_payments WHERE organization_id = p_org)
         OR EXISTS (SELECT 1 FROM public.ledger_expenses WHERE organization_id = p_org)
         OR EXISTS (SELECT 1 FROM public.ledger_capital WHERE organization_id = p_org) THEN
        RAISE EXCEPTION 'platform:has_ledger';
      END IF;
      IF public.platform_recent('platform.org_reset') >= 2 THEN RAISE EXCEPTION 'platform:daily_limit'; END IF;
      -- Opens the append-only guards for this organization, in this transaction only (see the triggers).
      INSERT INTO public.platform_audit_events(admin_id, action, organization_id, metadata)
        VALUES (v_admin, 'platform.org_reset', p_org, jsonb_build_object('txid', txid_current()::text));
      -- Children before parents without a fixed order: a table still referenced is retried on the next pass.
      v_left := public.platform_reset_tables();
      WHILE cardinality(v_left) > 0 LOOP
        v_next := ARRAY[]::text[];
        FOREACH v_table IN ARRAY v_left LOOP
          BEGIN
            EXECUTE format('DELETE FROM public.%I WHERE organization_id = $1', v_table) USING p_org;
            GET DIAGNOSTICS v_count = ROW_COUNT;
            v_counts := v_counts || jsonb_build_object(v_table, v_count);
            v_total := v_total + v_count;
          EXCEPTION WHEN foreign_key_violation THEN
            v_next := v_next || v_table;
          END;
        END LOOP;
        IF cardinality(v_next) = cardinality(v_left) THEN
          RAISE EXCEPTION 'platform:reset_blocked %', array_to_string(v_next, ',');
        END IF;
        v_left := v_next;
      END LOOP;
      INSERT INTO public.audit_events(id, organization_id, actor_type, action, target_type, target_id, metadata)
        VALUES (gen_random_uuid(), p_org, 'system', 'org.reset', 'organization', p_org,
                jsonb_build_object('via', 'platform_admin', 'rows', v_counts));
      RETURN v_total;
    END $$;
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {', '.join(NEW)} FROM PUBLIC;")
    op.execute(grant_function(OLD + NEW))


def downgrade():
    op.execute(grant_function(OLD))
    op.execute(f"DROP FUNCTION {', '.join(NEW)}, platform_reset_tables();")
    op.execute(FORBID_OLD)
    op.execute(DRAFTS.replace("{wipe}", ""))
    op.execute(OUTBOX.replace("{wipe}", ""))

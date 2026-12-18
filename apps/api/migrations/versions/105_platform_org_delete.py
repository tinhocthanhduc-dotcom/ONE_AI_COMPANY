"""ONE-178 (ADR-0008 PR 6, D5): delete an organization, restore it, and purge it after 30 days.

- platform_org_delete(session, org, slug, step): D6 (slug typed back + fresh TOTP step), a backup begun by that admin
  in the last 30 minutes, never an organization with ledger money records, at most 2 in 24 hours. Marks deleted_at,
  suspends, revokes every session whose active organization it is. Data stays.
- platform_org_restore(session, org, slug): clears deleted_at of an organization not purged yet; it stays suspended
  until the admin resumes it.
- platform_org_purge(session, org, slug, step): only when deleted_at is 30 days old or more (no way to shorten it);
  D6; at most 2 in 24 hours. Deletes every row with that organization_id in every public table except platform_*
  (audit_events included), children before parents; the people who belong to no other organization (users,
  user_credentials, sessions); the other members keep their account and lose this membership and the sessions that
  point to it; then the organizations row. The purge events keep the id and row counts, not the name or slug; the
  slug stays only in the 'platform.org_create' event of ONE-173 (platform_audit_events is append-only).
- ONE's own books keep a purged customer (Founder 18/12): ledger_customers.client_org_id becomes NULL on purge
  (ON DELETE SET NULL; name, tax code, invoices stay), ledger_expenses.source_org_id keeps the old id with no foreign
  key. Delete and purge refuse ('platform:client_active') while ONE still bills that organization: a subscription of a
  linked customer with no end month or one ending this month or later (Asia/Ho_Chi_Minh). To see those rows of the ONE
  organization, one_owner gets SELECT policies limited to linked customers and their subscriptions.
- platform_wipe_allowed(org): what the append-only guards ask before letting a DELETE through: only one_owner, only in
  the transaction of a 'platform.org_reset' (ONE-177) or of a 'platform.org_purge' of that organization, and for a
  purge only when the organization's deleted_at is 30 days old. autonomy_rules_guard now asks it too (purge only:
  autonomy rules are kept on reset).
"""
import importlib.util
from pathlib import Path

from alembic import op

revision = "105_platform_org_delete"
down_revision = "104_stock_items"
branch_labels = None
depends_on = None

_spec = importlib.util.spec_from_file_location("m102", Path(__file__).with_name("102_platform_org_reset.py"))
m102 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m102)

NEW = ("platform_org_delete(bytea, uuid, text, bigint)", "platform_org_restore(bytea, uuid, text)",
       "platform_org_purge(bytea, uuid, text, bigint)")
OLD = (*m102.OLD, *m102.NEW)

WIPE = """IF TG_OP = 'DELETE' AND public.platform_wipe_allowed((to_jsonb(OLD) ->> 'organization_id')::uuid) THEN
        RETURN OLD;
      END IF;
      """
FORBID = """
    CREATE OR REPLACE FUNCTION forbid_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) THEN
        RETURN COALESCE(NEW, OLD);
      END IF;
      {wipe}RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = '42501';
    END $$;"""
AUTONOMY = """
    CREATE OR REPLACE FUNCTION autonomy_rules_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_OP = 'DELETE' THEN
        {wipe}RAISE EXCEPTION 'autonomy rules are kept';
      END IF;
      IF NEW.status = OLD.status THEN
        IF NEW.approved_by IS DISTINCT FROM OLD.approved_by OR NEW.approved_at IS DISTINCT FROM OLD.approved_at
            OR NEW.valid_until IS DISTINCT FROM OLD.valid_until OR NEW.stopped_reason IS DISTINCT FROM OLD.stopped_reason
            OR NEW.stopped_at IS DISTINCT FROM OLD.stopped_at THEN
          RAISE EXCEPTION 'autonomy rule cannot change';
        END IF;
        RETURN NEW;
      END IF;
      IF NOT ((OLD.status = 'pending' AND NEW.status IN ('active', 'rejected'))
              OR (OLD.status = 'active' AND NEW.status IN ('paused', 'expired'))) THEN
        RAISE EXCEPTION 'autonomy rule cannot go from % to %', OLD.status, NEW.status;
      END IF;
      -- Review #316 I2: a rule runs only behind the owner's own approved decision on its exact hash.
      IF NEW.status = 'active' AND NOT EXISTS (
          SELECT 1 FROM approvals a JOIN memberships m
            ON m.organization_id = a.organization_id AND m.user_id = a.decided_by
          WHERE a.id = NEW.approval_id AND a.organization_id = NEW.organization_id
            AND a.action_type = 'autonomy.rule' AND a.status = 'approved' AND a.action_hash = NEW.rule_hash
            AND a.decided_by = NEW.approved_by AND m.role = 'owner'
            AND NEW.valid_until <= now() + make_interval(days => NEW.valid_days)) THEN
        RAISE EXCEPTION 'autonomy rule needs the owner approval';
      END IF;
      IF OLD.status = 'active' AND (NEW.approved_by IS DISTINCT FROM OLD.approved_by
          OR NEW.approved_at IS DISTINCT FROM OLD.approved_at OR NEW.valid_until IS DISTINCT FROM OLD.valid_until) THEN
        RAISE EXCEPTION 'autonomy rule approval cannot change';
      END IF;
      RETURN NEW;
    END $$;"""
# Autonomy rules are kept on reset: only a purge may delete them.
AUTONOMY_WIPE = """IF current_user = 'one_owner' AND public.platform_wipe_allowed(OLD.organization_id)
          AND NOT EXISTS (SELECT 1 FROM public.platform_audit_events e WHERE e.organization_id = OLD.organization_id
            AND e.action = 'platform.org_reset' AND e.metadata ->> 'txid' = txid_current()::text) THEN
          RETURN OLD;
        END IF;
        """

PREAMBLE = """
      IF v_admin IS NULL THEN RAISE EXCEPTION 'platform:session'; END IF;
      SELECT totp_last_step INTO v_last FROM public.platform_admins WHERE id = v_admin FOR UPDATE;
      IF p_step IS NULL OR abs(p_step - v_now) > 1 THEN RAISE EXCEPTION 'platform:totp_step'; END IF;
      IF v_last IS NOT NULL AND p_step <= v_last THEN RAISE EXCEPTION 'platform:totp_reused'; END IF;
      UPDATE public.platform_admins SET totp_last_step = p_step, updated_at = now() WHERE id = v_admin;
      PERFORM set_config('app.organization_id', p_org::text, true);"""
CLIENT_ACTIVE = """
      IF EXISTS (SELECT 1 FROM public.ledger_subscriptions s JOIN public.ledger_customers c
          ON c.organization_id = s.organization_id AND c.id = s.customer_id
          WHERE c.client_org_id = p_org AND (s.end_month IS NULL
            OR s.end_month >= date_trunc('month', now() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date)) THEN
        RAISE EXCEPTION 'platform:client_active';
      END IF;"""
LEDGER_LINKS = """
    ALTER TABLE ledger_customers DROP CONSTRAINT ledger_customers_client_org_id_fkey,
      ADD CONSTRAINT ledger_customers_client_org_id_fkey FOREIGN KEY (client_org_id)
        REFERENCES organizations(id) ON DELETE SET NULL;
    ALTER TABLE ledger_expenses DROP CONSTRAINT ledger_expenses_source_org_id_fkey;
    CREATE POLICY platform_linked_customer ON ledger_customers FOR SELECT TO one_owner USING (client_org_id IS NOT NULL);
    CREATE POLICY platform_linked_subscription ON ledger_subscriptions FOR SELECT TO one_owner
      USING (EXISTS (SELECT 1 FROM ledger_customers c WHERE c.organization_id = ledger_subscriptions.organization_id
        AND c.id = ledger_subscriptions.customer_id AND c.client_org_id IS NOT NULL));
    """
LEDGER_LINKS_DOWN = """
    DROP POLICY platform_linked_subscription ON ledger_subscriptions;
    DROP POLICY platform_linked_customer ON ledger_customers;
    ALTER TABLE ledger_expenses ADD CONSTRAINT ledger_expenses_source_org_id_fkey FOREIGN KEY (source_org_id)
      REFERENCES organizations(id) NOT VALID;
    ALTER TABLE ledger_customers DROP CONSTRAINT ledger_customers_client_org_id_fkey,
      ADD CONSTRAINT ledger_customers_client_org_id_fkey FOREIGN KEY (client_org_id) REFERENCES organizations(id);
    """
DECLARE = """
      v_admin uuid := public.platform_session_admin(p_session);
      v_now bigint := floor(extract(epoch FROM clock_timestamp()) / 30)::bigint;
      v_last bigint;"""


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
    op.execute(r"""
    -- Called by the append-only guards as the deleting role. Any role may call it: it answers false to everyone but
    -- one_owner, and one_owner only inside a platform reset or purge of that organization (see the docstring).
    CREATE FUNCTION platform_wipe_allowed(p_org uuid) RETURNS boolean LANGUAGE plpgsql STABLE
      SET search_path = pg_catalog, public AS $$
    BEGIN
      IF current_user <> 'one_owner' OR p_org IS NULL THEN
        RETURN false;
      END IF;
      IF EXISTS (SELECT 1 FROM public.platform_audit_events e WHERE e.organization_id = p_org
          AND e.action = 'platform.org_reset' AND e.metadata ->> 'txid' = txid_current()::text) THEN
        RETURN true;
      END IF;
      RETURN EXISTS (SELECT 1 FROM public.platform_audit_events e WHERE e.organization_id = p_org
          AND e.action = 'platform.org_purge' AND e.metadata ->> 'txid' = txid_current()::text)
        AND EXISTS (SELECT 1 FROM public.organizations o WHERE o.id = p_org
          AND o.deleted_at IS NOT NULL AND o.deleted_at <= now() - interval '30 days');
    END $$;
    """)
    op.execute(LEDGER_LINKS)
    op.execute(FORBID.replace("{wipe}", WIPE))
    op.execute(m102.DRAFTS.replace("{wipe}", WIPE))
    op.execute(m102.OUTBOX.replace("{wipe}", WIPE))
    op.execute(AUTONOMY.replace("{wipe}", AUTONOMY_WIPE))
    op.execute(rf"""
    CREATE FUNCTION platform_org_delete(p_session bytea, p_org uuid, p_typed_slug text, p_step bigint) RETURNS void
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE{DECLARE}
      v_slug text;
      v_sessions bigint;
    BEGIN{PREAMBLE}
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
      END IF;{CLIENT_ACTIVE}
      IF public.platform_recent('platform.org_delete') >= 2 THEN RAISE EXCEPTION 'platform:daily_limit'; END IF;
      UPDATE public.organizations SET status = 'suspended', deleted_at = now(), updated_at = now() WHERE id = p_org;
      UPDATE public.sessions SET revoked_at = now() WHERE active_organization_id = p_org AND revoked_at IS NULL;
      GET DIAGNOSTICS v_sessions = ROW_COUNT;
      INSERT INTO public.audit_events(id, organization_id, actor_type, action, target_type, target_id, metadata)
        VALUES (gen_random_uuid(), p_org, 'system', 'org.delete', 'organization', p_org,
                jsonb_build_object('via', 'platform_admin', 'sessions_revoked', v_sessions));
      INSERT INTO public.platform_audit_events(admin_id, action, organization_id)
        VALUES (v_admin, 'platform.org_delete', p_org);
    END $$;

    CREATE FUNCTION platform_org_restore(p_session bytea, p_org uuid, p_typed_slug text) RETURNS void
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v_admin uuid := public.platform_session_admin(p_session);
      v_slug text;
    BEGIN
      IF v_admin IS NULL THEN RAISE EXCEPTION 'platform:session'; END IF;
      PERFORM set_config('app.organization_id', p_org::text, true);
      SELECT slug INTO v_slug FROM public.organizations WHERE id = p_org AND deleted_at IS NOT NULL FOR UPDATE;
      IF NOT FOUND THEN RAISE EXCEPTION 'platform:not_found'; END IF;
      IF p_typed_slug IS DISTINCT FROM v_slug THEN RAISE EXCEPTION 'platform:confirm'; END IF;
      UPDATE public.organizations SET deleted_at = NULL, updated_at = now() WHERE id = p_org;
      INSERT INTO public.audit_events(id, organization_id, actor_type, action, target_type, target_id, metadata)
        VALUES (gen_random_uuid(), p_org, 'system', 'org.restore', 'organization', p_org,
                jsonb_build_object('via', 'platform_admin'));
      INSERT INTO public.platform_audit_events(admin_id, action, organization_id)
        VALUES (v_admin, 'platform.org_restore', p_org);
    END $$;

    CREATE FUNCTION platform_org_purge(p_session bytea, p_org uuid, p_typed_slug text, p_step bigint) RETURNS bigint
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE{DECLARE}
      v_slug text;
      v_deleted timestamptz;
      v_people uuid[];
      v_left text[];
      v_next text[];
      v_table text;
      v_count bigint;
      v_total bigint := 0;
      v_users bigint;
    BEGIN{PREAMBLE}
      SELECT slug, deleted_at INTO v_slug, v_deleted FROM public.organizations WHERE id = p_org FOR UPDATE;
      IF NOT FOUND OR v_deleted IS NULL THEN RAISE EXCEPTION 'platform:not_found'; END IF;
      IF p_typed_slug IS DISTINCT FROM v_slug THEN RAISE EXCEPTION 'platform:confirm'; END IF;
      IF v_deleted > now() - interval '30 days' THEN RAISE EXCEPTION 'platform:purge_wait'; END IF;{CLIENT_ACTIVE}
      IF public.platform_recent('platform.org_purge') >= 2 THEN RAISE EXCEPTION 'platform:daily_limit'; END IF;
      -- Opens the append-only guards for this organization, in this transaction only (platform_wipe_allowed).
      INSERT INTO public.platform_audit_events(admin_id, action, organization_id, metadata)
        VALUES (v_admin, 'platform.org_purge', p_org, jsonb_build_object('txid', txid_current()::text));
      -- People who belong to this organization only: their account goes with it.
      SELECT coalesce(array_agg(DISTINCT m.user_id), ARRAY[]::uuid[]) INTO v_people FROM public.memberships m
        WHERE m.organization_id = p_org AND NOT EXISTS (SELECT 1 FROM public.memberships o
          WHERE o.user_id = m.user_id AND o.organization_id <> p_org);
      DELETE FROM public.sessions WHERE active_organization_id = p_org OR user_id = ANY(v_people);
      SELECT coalesce(array_agg(c.relname::text ORDER BY c.relname), ARRAY[]::text[]) INTO v_left
        FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND c.relname NOT LIKE 'platform\_%'
          AND EXISTS (SELECT 1 FROM pg_catalog.pg_attribute a WHERE a.attrelid = c.oid
            AND a.attname = 'organization_id' AND NOT a.attisdropped);
      WHILE cardinality(v_left) > 0 LOOP
        v_next := ARRAY[]::text[];
        FOREACH v_table IN ARRAY v_left LOOP
          BEGIN
            EXECUTE format('DELETE FROM public.%I WHERE organization_id = $1', v_table) USING p_org;
            GET DIAGNOSTICS v_count = ROW_COUNT;
            v_total := v_total + v_count;
          EXCEPTION WHEN foreign_key_violation THEN
            v_next := v_next || v_table;
          END;
        END LOOP;
        IF cardinality(v_next) = cardinality(v_left) THEN
          RAISE EXCEPTION 'platform:purge_blocked %', array_to_string(v_next, ',');
        END IF;
        v_left := v_next;
      END LOOP;
      DELETE FROM public.users WHERE id = ANY(v_people);  -- user_credentials go with them (ON DELETE CASCADE)
      GET DIAGNOSTICS v_users = ROW_COUNT;
      DELETE FROM public.organizations WHERE id = p_org;
      INSERT INTO public.platform_audit_events(admin_id, action, organization_id, metadata)
        VALUES (v_admin, 'platform.org_purged', p_org, jsonb_build_object('rows', v_total, 'users', v_users));
      RETURN v_total;
    END $$;
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {', '.join(NEW)} FROM PUBLIC;")
    op.execute(grant_function(OLD + NEW))


def downgrade():
    op.execute(grant_function(OLD))
    op.execute(f"DROP FUNCTION {', '.join(NEW)};")
    op.execute(m102.FORBID_NEW)
    op.execute(m102.DRAFTS.replace("{wipe}", m102.WIPE))
    op.execute(m102.OUTBOX.replace("{wipe}", m102.WIPE))
    op.execute(AUTONOMY.replace("{wipe}", ""))
    op.execute("DROP FUNCTION platform_wipe_allowed(uuid);")
    op.execute(LEDGER_LINKS_DOWN)

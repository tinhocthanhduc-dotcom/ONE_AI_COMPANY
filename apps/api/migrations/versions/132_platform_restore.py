"""ONE-233: put an organization back from its encrypted backup, as a new suspended organization (DATA-CONTRACT §157).

One transaction of the admin page: platform_restore_begin (session, fresh TOTP, slug) creates the organization, then
platform_restore_user and platform_restore_rows fill it. The filling functions work only in the transaction that began
the restore and only for that organization.
The guards on INSERT (a task starts as a draft, a run starts running...) would refuse finished work, so they are off
while the rows of such a table go in. That locks the table against other writers until the end of the restore, hence
the lock_timeout: a busy database refuses the restore instead of standing still. Foreign keys, CHECK and unique
constraints always hold.
"""
import importlib.util
from pathlib import Path

from alembic import op

revision = "132_platform_restore"
down_revision = "131_plan_limits"
branch_labels = None
depends_on = None

_spec = importlib.util.spec_from_file_location("m131", Path(__file__).with_name("131_plan_limits.py"))
m131 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m131)
m105 = m131.m105

NEW = ("platform_restore_begin(bytea, uuid, bigint, text, jsonb, uuid, uuid)", "platform_restore_user(bytea, uuid, jsonb)",
       "platform_restore_rows(bytea, uuid, text, jsonb)")
OLD = (*m131.OLD, *m131.NEW)
# The restore began in this very transaction, by this admin, for this organization.
STARTED = """
      IF v_admin IS NULL THEN RAISE EXCEPTION 'platform:session'; END IF;
      IF NOT EXISTS (SELECT 1 FROM public.platform_audit_events e WHERE e.admin_id = v_admin AND e.organization_id = p_org
          AND e.action = 'platform.org_from_backup' AND e.metadata ->> 'txid' = txid_current()::text) THEN
        RAISE EXCEPTION 'platform:restore_not_started';
      END IF;
      PERFORM set_config('app.organization_id', p_org::text, true);"""


def upgrade():
    op.execute(f"""
    CREATE FUNCTION platform_restore_begin(p_session bytea, p_org uuid, p_step bigint, p_slug text, p_row jsonb,
        p_from uuid, p_backup uuid) RETURNS void
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE{m105.DECLARE}
    BEGIN{m105.PREAMBLE}
      IF p_slug IS NULL OR p_slug !~ '^[a-z0-9](?:[a-z0-9-]{{1,38}}[a-z0-9])$' THEN RAISE EXCEPTION 'platform:invalid slug'; END IF;
      PERFORM set_config('lock_timeout', '10s', true);
      PERFORM pg_advisory_xact_lock(hashtext('one.onboard'));
      IF public.platform_recent('platform.org_from_backup') >= 3 THEN RAISE EXCEPTION 'platform:daily_limit'; END IF;
      IF EXISTS (SELECT 1 FROM public.organizations WHERE slug = p_slug) THEN RAISE EXCEPTION 'platform:slug_taken'; END IF;
      -- Suspended: nobody signs in and nothing runs until the admin has looked and opens it.
      INSERT INTO public.organizations(id, name, slug, status, created_at)
        VALUES (p_org, p_row ->> 'name', p_slug, 'suspended', (p_row ->> 'created_at')::timestamptz);
      INSERT INTO public.platform_audit_events(admin_id, action, organization_id, metadata)
        VALUES (v_admin, 'platform.org_from_backup', p_org,
                jsonb_build_object('from', p_from, 'backup_id', p_backup, 'txid', txid_current()::text));
      INSERT INTO public.audit_events(id, organization_id, actor_type, action, target_type, target_id, metadata)
        VALUES (gen_random_uuid(), p_org, 'system', 'org.from_backup', 'organization', p_org,
                jsonb_build_object('via', 'platform_admin', 'backup_id', p_backup));
    END $$;

    -- The person of a backup: the account that is still here (same id, else same e-mail), or a new one without a password.
    CREATE FUNCTION platform_restore_user(p_session bytea, p_org uuid, p_row jsonb) RETURNS uuid
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v_admin uuid := public.platform_session_admin(p_session);
      v_id uuid;
    BEGIN{STARTED}
      SELECT id INTO v_id FROM public.users WHERE id = (p_row ->> 'id')::uuid;
      IF NOT FOUND THEN
        SELECT id INTO v_id FROM public.users WHERE lower(email) = lower(p_row ->> 'email');
      END IF;
      IF v_id IS NULL THEN
        v_id := gen_random_uuid();
        INSERT INTO public.users(id, email, display_name, status, created_at)
          VALUES (v_id, p_row ->> 'email', p_row ->> 'display_name', p_row ->> 'status', (p_row ->> 'created_at')::timestamptz);
      END IF;
      RETURN v_id;
    END $$;

    -- p_rows: objects of one table with the same keys. Keys that are not columns are refused: the caller drops them
    -- first, so nothing is lost without a word.
    CREATE FUNCTION platform_restore_rows(p_session bytea, p_org uuid, p_table text, p_rows jsonb) RETURNS bigint
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v_admin uuid := public.platform_session_admin(p_session);
      v_table regclass;
      v_columns text;
      v_guarded boolean;
      v_count bigint;
    BEGIN{STARTED}
      SELECT c.oid INTO v_table FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
          JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid
        WHERE n.nspname = 'public' AND c.relname = p_table AND c.relkind IN ('r', 'p') AND c.relname NOT LIKE 'platform\\_%'
          AND a.attname = 'organization_id' AND NOT a.attisdropped;
      IF v_table IS NULL THEN RAISE EXCEPTION 'platform:invalid table'; END IF;
      IF p_rows IS NULL OR jsonb_typeof(p_rows) <> 'array' OR EXISTS (SELECT 1 FROM jsonb_array_elements(p_rows) r
          WHERE (r ->> 'organization_id')::uuid IS DISTINCT FROM p_org) THEN
        RAISE EXCEPTION 'platform:invalid rows';
      END IF;
      SELECT string_agg(quote_ident(k), ', ') INTO v_columns FROM jsonb_object_keys(p_rows -> 0) k;
      IF v_columns IS NULL THEN RETURN 0; END IF;
      v_guarded := EXISTS (SELECT 1 FROM pg_catalog.pg_trigger t WHERE t.tgrelid = v_table AND NOT t.tgisinternal
        AND t.tgenabled <> 'D' AND (t.tgtype & 4) = 4);  -- 4 = fires on INSERT
      IF v_guarded THEN EXECUTE format('ALTER TABLE public.%I DISABLE TRIGGER USER', p_table); END IF;
      EXECUTE format('INSERT INTO public.%I (%s) SELECT %s FROM jsonb_populate_recordset(NULL::public.%I, $1)',
                     p_table, v_columns, v_columns, p_table) USING p_rows;
      GET DIAGNOSTICS v_count = ROW_COUNT;
      IF v_guarded THEN EXECUTE format('ALTER TABLE public.%I ENABLE TRIGGER USER', p_table); END IF;
      RETURN v_count;
    END $$;
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {', '.join(NEW)} FROM PUBLIC;")
    op.execute(m105.grant_function(OLD + NEW))


def downgrade():
    op.execute(m105.grant_function(OLD))
    op.execute(f"DROP FUNCTION {', '.join(NEW)};")

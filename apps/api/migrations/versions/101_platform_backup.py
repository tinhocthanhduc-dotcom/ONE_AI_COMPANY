"""ONE-176 (ADR-0008 PR 4, D8): encrypted backup of one organization.

- platform_backup_begin(session, org): the admin starts a backup; at most 20 in 24 hours for the platform. Recorded in
  platform_audit_events ('platform.backup', metadata {backup_id}) and in the organization's audit_events.
- platform_backup_rows(session, org, table): the rows of one table of that organization as jsonb, only for an admin
  who began a backup of that organization in the last 15 minutes. Tables: every public table with organization_id except
  platform_* and biz_order_recipients (review #355: an erased recipient must not come back from an older backup), plus
  the organization row itself and, for `users`, the members' id / email / name / status. Never user_credentials,
  sessions, TOTP or platform tables (D8). The service encrypts the stream with ONE_BACKUP_PUBLIC_KEY; the database and
  the server never hold the private key.
"""
from alembic import op

revision = "101_platform_backup"
down_revision = "100_user_password_change"
branch_labels = None
depends_on = None

NEW = ("platform_backup_begin(bytea, uuid)", "platform_backup_rows(bytea, uuid, text)")
OLD = ("platform_login_lookup(text)", "platform_login_failed(uuid)", "platform_session_issue(bytea, uuid, bigint)",
       "platform_session_lookup(bytea)", "platform_session_revoke(bytea)", "platform_org_list(bytea)",
       "platform_org_create(bytea, text, text, text, text, text, bigint, jsonb, jsonb, text[])",
       "platform_org_rename(bytea, uuid, text)", "platform_org_set_status(bytea, uuid, text, text)",
       "platform_org_owners(bytea, uuid)", "platform_owner_password_set(bytea, uuid, uuid, text, bigint, text)")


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
    CREATE FUNCTION platform_backup_begin(p_session bytea, p_org uuid) RETURNS TABLE(slug text, backup_id uuid)
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v_admin uuid := public.platform_session_admin(p_session);
      v_slug text;
      v_id uuid := gen_random_uuid();
    BEGIN
      IF v_admin IS NULL THEN RAISE EXCEPTION 'platform:session'; END IF;
      PERFORM set_config('app.organization_id', p_org::text, true);
      -- A backup of an organization marked deleted is allowed: it is the last copy before purge.
      SELECT o.slug INTO v_slug FROM public.organizations o WHERE o.id = p_org;
      IF NOT FOUND THEN RAISE EXCEPTION 'platform:not_found'; END IF;
      IF public.platform_recent('platform.backup') >= 20 THEN RAISE EXCEPTION 'platform:daily_limit'; END IF;
      INSERT INTO public.platform_audit_events(admin_id, action, organization_id, metadata)
        VALUES (v_admin, 'platform.backup', p_org, jsonb_build_object('backup_id', v_id));
      INSERT INTO public.audit_events(id, organization_id, actor_type, action, target_type, target_id, metadata)
        VALUES (gen_random_uuid(), p_org, 'system', 'org.backup', 'organization', p_org,
                jsonb_build_object('via', 'platform_admin', 'backup_id', v_id));
      RETURN QUERY SELECT v_slug, v_id;
    END $$;

    CREATE FUNCTION platform_backup_rows(p_session bytea, p_org uuid, p_table text) RETURNS SETOF jsonb
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v_admin uuid := public.platform_session_admin(p_session);
    BEGIN
      IF v_admin IS NULL THEN RAISE EXCEPTION 'platform:session'; END IF;
      IF NOT EXISTS (SELECT 1 FROM public.platform_audit_events e WHERE e.admin_id = v_admin AND e.organization_id = p_org
          AND e.action = 'platform.backup' AND e.created_at > now() - interval '15 minutes') THEN
        RAISE EXCEPTION 'platform:backup_not_started';
      END IF;
      PERFORM set_config('app.organization_id', p_org::text, true);
      IF p_table = 'organizations' THEN
        RETURN QUERY SELECT to_jsonb(o) FROM public.organizations o WHERE o.id = p_org;
        RETURN;
      END IF;
      IF p_table = 'users' THEN
        RETURN QUERY SELECT jsonb_build_object('id', u.id, 'email', u.email, 'display_name', u.display_name,
            'status', u.status, 'created_at', u.created_at)
          FROM public.users u WHERE u.id IN (SELECT m.user_id FROM public.memberships m WHERE m.organization_id = p_org)
          ORDER BY u.id;
        RETURN;
      END IF;
      IF p_table IS NULL OR p_table LIKE 'platform\_%' OR p_table = 'biz_order_recipients' OR NOT EXISTS (
          SELECT 1 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid
          WHERE n.nspname = 'public' AND c.relname = p_table AND c.relkind IN ('r', 'p')
            AND a.attname = 'organization_id' AND NOT a.attisdropped) THEN
        RAISE EXCEPTION 'platform:invalid table';
      END IF;
      RETURN QUERY EXECUTE format('SELECT to_jsonb(t) FROM public.%I t WHERE t.organization_id = $1', p_table) USING p_org;
    END $$;
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {', '.join(NEW)} FROM PUBLIC;")
    op.execute(grant_function(OLD + NEW))


def downgrade():
    op.execute(grant_function(OLD))
    op.execute(f"DROP FUNCTION {', '.join(NEW)};")

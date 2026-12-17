"""ONE-174 (ADR-0008 PR 3c): the platform admin resets an organization owner's password (D6/D7).

- platform_org_owners: the active owners of one organization, with how many other organizations each belongs to.
- platform_owner_password_set: D6 confirmation in the database: the slug typed back AND a fresh TOTP step of the
  signed-in admin (the same replay rule as sign-in: newer than the last step used, within one step of the clock), so a
  code opens either a session or one reset, never both. The service checks the code against the admin's secret
  before calling. Only an active owner of that organization, and only one who belongs to no other organization (a
  shared account would hand over another tenant, as in ONE-106). The hash is argon2id from the service (D7: the
  password is generated there, shown once, never stored in clear or logged). Every tenant session of that user is
  revoked. At most 5 resets in 24 hours for the whole platform.
- platform_org_rename gets a cap too (30 in 24 hours, review #361 Info).
"""
from alembic import op

revision = "099_platform_owner_password"
down_revision = "096_platform_org_manage"
branch_labels = None
depends_on = None

NEW = ("platform_org_owners(bytea, uuid)", "platform_owner_password_set(bytea, uuid, uuid, text, bigint, text)")
OLD = ("platform_login_lookup(text)", "platform_login_failed(uuid)", "platform_session_issue(bytea, uuid, bigint)",
       "platform_session_lookup(bytea)", "platform_session_revoke(bytea)", "platform_org_list(bytea)",
       "platform_org_create(bytea, text, text, text, text, text, bigint, jsonb, jsonb, text[])",
       "platform_org_rename(bytea, uuid, text)", "platform_org_set_status(bytea, uuid, text, text)")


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


RENAME = r"""
    CREATE OR REPLACE FUNCTION platform_org_rename(p_session bytea, p_org uuid, p_name text) RETURNS void
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v_admin uuid := public.platform_session_admin(p_session);
      v_old text;
    BEGIN
      IF v_admin IS NULL THEN RAISE EXCEPTION 'platform:session'; END IF;
      IF p_name IS NULL OR length(p_name) NOT BETWEEN 1 AND 200 OR p_name <> btrim(p_name) THEN
        RAISE EXCEPTION 'platform:invalid name';
      END IF;
      PERFORM set_config('app.organization_id', p_org::text, true);
      SELECT name INTO v_old FROM public.organizations WHERE id = p_org AND deleted_at IS NULL FOR UPDATE;
      IF NOT FOUND THEN RAISE EXCEPTION 'platform:not_found'; END IF;
      IF v_old = p_name THEN RETURN; END IF;
      {cap}
      UPDATE public.organizations SET name = p_name, updated_at = now() WHERE id = p_org;
      INSERT INTO public.audit_events(id, organization_id, actor_type, action, target_type, target_id, metadata)
        VALUES (gen_random_uuid(), p_org, 'system', 'org.rename', 'organization', p_org,
                jsonb_build_object('via', 'platform_admin'));
      INSERT INTO public.platform_audit_events(admin_id, action, organization_id)
        VALUES (v_admin, 'platform.org_rename', p_org);
    END $$;
"""
RENAME_CAP = "IF public.platform_recent('platform.org_rename') >= 30 THEN RAISE EXCEPTION 'platform:daily_limit'; END IF;"


def upgrade():
    op.execute(r"""
    CREATE FUNCTION platform_org_owners(p_session bytea, p_org uuid)
      RETURNS TABLE(user_id uuid, email text, display_name text, other_orgs bigint)
      LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    BEGIN
      IF public.platform_session_admin(p_session) IS NULL THEN RAISE EXCEPTION 'platform:session'; END IF;
      RETURN QUERY SELECT u.id, u.email, u.display_name,
          (SELECT count(*) FROM public.memberships o WHERE o.user_id = u.id AND o.organization_id <> p_org
             AND o.deleted_at IS NULL)
        FROM public.memberships m JOIN public.users u ON u.id = m.user_id
        WHERE m.organization_id = p_org AND m.role = 'owner' AND m.status = 'active' AND m.deleted_at IS NULL
          AND u.status = 'active' AND u.deleted_at IS NULL
        ORDER BY u.email;
    END $$;

    CREATE FUNCTION platform_owner_password_set(p_session bytea, p_org uuid, p_user uuid, p_typed_slug text,
        p_step bigint, p_hash text) RETURNS void
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v_admin uuid := public.platform_session_admin(p_session);
      v_now bigint := floor(extract(epoch FROM clock_timestamp()) / 30)::bigint;
      v_last bigint;
      v_slug text;
    BEGIN
      IF v_admin IS NULL THEN RAISE EXCEPTION 'platform:session'; END IF;
      IF p_hash IS NULL OR p_hash !~ '^\$argon2id\$' OR length(p_hash) > 512 THEN RAISE EXCEPTION 'platform:invalid password_hash'; END IF;
      SELECT totp_last_step INTO v_last FROM public.platform_admins WHERE id = v_admin FOR UPDATE;
      IF p_step IS NULL OR abs(p_step - v_now) > 1 THEN RAISE EXCEPTION 'platform:totp_step'; END IF;
      IF v_last IS NOT NULL AND p_step <= v_last THEN RAISE EXCEPTION 'platform:totp_reused'; END IF;
      UPDATE public.platform_admins SET totp_last_step = p_step, updated_at = now() WHERE id = v_admin;
      PERFORM set_config('app.organization_id', p_org::text, true);
      SELECT slug INTO v_slug FROM public.organizations WHERE id = p_org AND deleted_at IS NULL;
      IF NOT FOUND THEN RAISE EXCEPTION 'platform:not_found'; END IF;
      IF p_typed_slug IS DISTINCT FROM v_slug THEN RAISE EXCEPTION 'platform:confirm'; END IF;
      IF NOT EXISTS (SELECT 1 FROM public.memberships m JOIN public.users u ON u.id = m.user_id
          WHERE m.organization_id = p_org AND m.user_id = p_user AND m.role = 'owner' AND m.status = 'active'
            AND m.deleted_at IS NULL AND u.status = 'active' AND u.deleted_at IS NULL) THEN
        RAISE EXCEPTION 'platform:not_owner';
      END IF;
      IF EXISTS (SELECT 1 FROM public.memberships o WHERE o.user_id = p_user AND o.organization_id <> p_org
          AND o.deleted_at IS NULL) THEN
        RAISE EXCEPTION 'platform:shared_user';
      END IF;
      IF public.platform_recent('platform.owner_password') >= 5 THEN RAISE EXCEPTION 'platform:daily_limit'; END IF;
      UPDATE public.user_credentials SET password_hash = p_hash, updated_at = now() WHERE user_id = p_user;
      IF NOT FOUND THEN
        INSERT INTO public.user_credentials(user_id, password_hash) VALUES (p_user, p_hash);
      END IF;
      UPDATE public.sessions SET revoked_at = now() WHERE user_id = p_user AND revoked_at IS NULL;
      INSERT INTO public.audit_events(id, organization_id, actor_type, action, target_type, target_id, metadata)
        VALUES (gen_random_uuid(), p_org, 'system', 'org.owner_password_reset', 'user', p_user,
                jsonb_build_object('via', 'platform_admin'));
      INSERT INTO public.platform_audit_events(admin_id, action, organization_id, metadata)
        VALUES (v_admin, 'platform.owner_password', p_org, jsonb_build_object('user_id', p_user));
    END $$;
    """)
    op.execute(RENAME.replace("{cap}", RENAME_CAP))
    op.execute(f"REVOKE ALL ON FUNCTION {', '.join(NEW)} FROM PUBLIC;")
    op.execute(grant_function(OLD + NEW))


def downgrade():
    op.execute(RENAME.replace("{cap}", ""))
    op.execute(grant_function(OLD))
    op.execute(f"DROP FUNCTION {', '.join(NEW)};")

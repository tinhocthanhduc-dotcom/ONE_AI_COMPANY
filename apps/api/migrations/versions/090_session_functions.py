"""ONE-108 (#237): sessions are issued and changed only through SECURITY DEFINER functions.

Before: one_app had SELECT/INSERT/UPDATE on `sessions` (no RLS), so a hijacked one_app connection (e.g. SQL injection
in any tenant route) could insert a session for the owner of any organization and sign in without a password. The
staff functions of 062 trusted a `p_actor` uuid for the same reason.

After:
- one_app has no privilege on `sessions` and can no longer call `auth_login_lookup` (password hashes).
- A new login role `one_auth` (created outside migrations: infra/init-roles.sh or `python -m provision_auth`) is the only
  role that reads password hashes and issues sessions (`session_issue`). The API uses it only in the login route,
  through its own connection string (AUTH_DATABASE_URL), so an injection in another route runs as one_app and cannot.
- one_app may only touch / revoke / switch a session whose raw token hash it already holds (from the request cookie),
  and revoke the sessions of a member it has just suspended in the current tenant.
- The 062 staff functions take the caller's session token hash instead of an actor id: the actor is the session's
  user, checked in the database to be an active owner of the current tenant.
"""
from alembic import op

revision = "090_session_functions"
down_revision = "089_zns_followups"
branch_labels = None
depends_on = None

TENANT = "NULLIF(current_setting('app.organization_id', true), '')::uuid"


def staff_functions(by_session):
    """The three 062 functions; by_session=True takes the caller's session hash (090), False the old actor id (062)."""
    arg = "p_actor_session bytea" if by_session else "p_actor uuid"
    actor = ("v_actor uuid := public.auth_session_actor(p_actor_session);" if by_session
             else "v_actor uuid := p_actor;")
    owner_check = """
      IF v_org IS NULL THEN RAISE EXCEPTION 'staff:tenant'; END IF;
      IF v_actor IS NULL OR NOT EXISTS (SELECT 1 FROM public.memberships m JOIN public.users u ON u.id = m.user_id
          JOIN public.organizations o ON o.id = m.organization_id
          WHERE m.organization_id = v_org AND m.user_id = v_actor AND m.role = 'owner' AND m.status = 'active'
            AND m.deleted_at IS NULL AND u.status = 'active' AND u.deleted_at IS NULL
            AND o.status = 'active' AND o.deleted_at IS NULL) THEN
        RAISE EXCEPTION 'staff:forbidden';
      END IF;
    """
    hash_check = "IF p_hash IS NULL OR length(p_hash) > 512 OR p_hash !~ '^\\$argon2id\\$' THEN RAISE EXCEPTION 'staff:hash'; END IF;"
    return f"""
    CREATE FUNCTION staff_account_create({arg}, p_email text, p_name text, p_hash text, p_role text)
      RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v_org uuid := {TENANT};
      {actor}
      v_user uuid := gen_random_uuid();
      v_name text := btrim(regexp_replace(coalesce(p_name, ''), '\\s+', ' ', 'g'));
    BEGIN
      {owner_check}
      IF p_role IS NULL OR p_role NOT IN ('operator', 'admin') THEN RAISE EXCEPTION 'staff:role'; END IF;
      IF p_email IS NULL OR p_email <> lower(p_email) OR length(p_email) > 254
         OR p_email !~ '^[^@[:space:]]{{1,64}}@[a-z0-9-]+(\\.[a-z0-9-]+)+$' THEN
        RAISE EXCEPTION 'staff:email_format';
      END IF;
      IF length(v_name) NOT BETWEEN 1 AND 200 THEN RAISE EXCEPTION 'staff:name'; END IF;
      {hash_check}
      PERFORM pg_advisory_xact_lock(hashtext('one.onboard'));
      IF EXISTS (SELECT 1 FROM public.users WHERE lower(email) = p_email) THEN RAISE EXCEPTION 'staff:email_taken'; END IF;
      INSERT INTO public.users(id, email, display_name, status) VALUES (v_user, p_email, v_name, 'active');
      INSERT INTO public.user_credentials(user_id, password_hash) VALUES (v_user, p_hash);
      INSERT INTO public.memberships(id, organization_id, user_id, role, status)
        VALUES (gen_random_uuid(), v_org, v_user, p_role, 'active');
      RETURN v_user;
    END $$;

    CREATE FUNCTION staff_password_set({arg}, p_user uuid, p_hash text)
      RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v_org uuid := {TENANT};
      {actor}
    BEGIN
      {owner_check}
      IF p_user IS NULL OR p_user = v_actor THEN RAISE EXCEPTION 'staff:self'; END IF;
      IF NOT EXISTS (SELECT 1 FROM public.memberships WHERE organization_id = v_org AND user_id = p_user
          AND role IN ('operator', 'admin') AND deleted_at IS NULL) THEN
        RAISE EXCEPTION 'staff:member';
      END IF;
      IF EXISTS (SELECT 1 FROM public.memberships WHERE user_id = p_user AND organization_id <> v_org) THEN
        RAISE EXCEPTION 'staff:shared';
      END IF;
      {hash_check}
      INSERT INTO public.user_credentials(user_id, password_hash) VALUES (p_user, p_hash)
        ON CONFLICT (user_id) DO UPDATE SET password_hash = EXCLUDED.password_hash, updated_at = now();
      UPDATE public.sessions SET revoked_at = now() WHERE user_id = p_user AND revoked_at IS NULL;
    END $$;

    CREATE FUNCTION staff_account_emails({arg}) RETURNS TABLE(user_id uuid, email text)
      LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v_org uuid := {TENANT};
      {actor}
    BEGIN
      {owner_check}
      RETURN QUERY SELECT m.user_id, u.email FROM public.memberships m JOIN public.users u ON u.id = m.user_id
        WHERE m.organization_id = v_org AND m.deleted_at IS NULL;
    END $$;
    """


def staff_signatures(by_session):
    a = "bytea" if by_session else "uuid"
    return (f"staff_account_create({a}, text, text, text, text), staff_password_set({a}, uuid, text), "
            f"staff_account_emails({a})")


def upgrade():
    op.execute(f"""
    -- The user of a live session whose active organization is the current tenant; NULL otherwise. Not granted to
    -- anyone: only the SECURITY DEFINER functions below (same owner) call it.
    CREATE FUNCTION auth_session_actor(p_hash bytea) RETURNS uuid
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT s.user_id FROM public.sessions s JOIN public.users u ON u.id = s.user_id
      WHERE s.token_hash = p_hash AND s.revoked_at IS NULL AND s.expires_at > now()
        AND u.status = 'active' AND u.deleted_at IS NULL
        AND s.active_organization_id = {TENANT}
    $$;
    REVOKE ALL ON FUNCTION auth_session_actor(bytea) FROM PUBLIC;

    -- Login only (one_auth), after the API verified the password read through auth_login_lookup.
    CREATE FUNCTION session_issue(p_hash bytea, p_user uuid, p_org uuid, p_hours integer) RETURNS uuid
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v_id uuid := gen_random_uuid();
    BEGIN
      IF p_hash IS NULL OR length(p_hash) <> 32 THEN RAISE EXCEPTION 'session:hash'; END IF;
      IF p_hours IS NULL OR p_hours NOT BETWEEN 1 AND 168 THEN RAISE EXCEPTION 'session:hours'; END IF;
      IF NOT EXISTS (SELECT 1 FROM public.users u JOIN public.memberships m ON m.user_id = u.id
          JOIN public.organizations o ON o.id = m.organization_id
          WHERE u.id = p_user AND u.status = 'active' AND u.deleted_at IS NULL AND m.organization_id = p_org
            AND m.status = 'active' AND m.deleted_at IS NULL AND o.deleted_at IS NULL) THEN
        RAISE EXCEPTION 'session:member';
      END IF;
      INSERT INTO public.sessions(id, user_id, active_organization_id, token_hash, expires_at)
        VALUES (v_id, p_user, p_org, p_hash, now() + make_interval(hours => p_hours));
      RETURN v_id;
    END $$;

    CREATE FUNCTION session_touch(p_hash bytea) RETURNS void
      LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      UPDATE public.sessions SET last_seen_at = now()
      WHERE token_hash = p_hash AND revoked_at IS NULL AND expires_at > now()
    $$;

    CREATE FUNCTION session_revoke(p_hash bytea) RETURNS boolean
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    BEGIN
      UPDATE public.sessions SET revoked_at = now() WHERE token_hash = p_hash AND revoked_at IS NULL;
      RETURN FOUND;
    END $$;

    -- Move a live session to another organization where its user has an active membership.
    CREATE FUNCTION session_switch_org(p_hash bytea, p_org uuid) RETURNS boolean
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    BEGIN
      UPDATE public.sessions s SET active_organization_id = p_org
      WHERE s.token_hash = p_hash AND s.revoked_at IS NULL AND s.expires_at > now()
        AND EXISTS (SELECT 1 FROM public.memberships m JOIN public.organizations o ON o.id = m.organization_id
          WHERE m.user_id = s.user_id AND m.organization_id = p_org AND m.status = 'active'
            AND m.deleted_at IS NULL AND o.deleted_at IS NULL);
      RETURN FOUND;
    END $$;

    -- After a lock (membership suspended in the current tenant): end that person's sessions in this tenant.
    CREATE FUNCTION session_revoke_member(p_user uuid) RETURNS integer
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v_org uuid := {TENANT};
      v_count integer;
    BEGIN
      IF v_org IS NULL THEN RAISE EXCEPTION 'session:tenant'; END IF;
      IF NOT EXISTS (SELECT 1 FROM public.memberships WHERE organization_id = v_org AND user_id = p_user
          AND status = 'suspended') THEN
        RAISE EXCEPTION 'session:not_suspended';
      END IF;
      UPDATE public.sessions SET revoked_at = now()
      WHERE user_id = p_user AND active_organization_id = v_org AND revoked_at IS NULL;
      GET DIAGNOSTICS v_count = ROW_COUNT;
      RETURN v_count;
    END $$;

    REVOKE ALL ON FUNCTION session_issue(bytea, uuid, uuid, integer), session_touch(bytea), session_revoke(bytea),
      session_switch_org(bytea, uuid), session_revoke_member(uuid) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION session_touch(bytea), session_revoke(bytea), session_switch_org(bytea, uuid),
      session_revoke_member(uuid) TO one_app;

    REVOKE ALL ON sessions FROM one_app;
    REVOKE EXECUTE ON FUNCTION auth_login_lookup(text) FROM one_app;

    DROP FUNCTION staff_account_create(uuid, text, text, text, text);
    DROP FUNCTION staff_password_set(uuid, uuid, text);
    DROP FUNCTION staff_account_emails(uuid);
    """)
    op.execute(staff_functions(True))
    op.execute(f"""
    REVOKE ALL ON FUNCTION {staff_signatures(True)} FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION {staff_signatures(True)} TO one_app;

    -- one_auth exists only where infra/init-roles.sh or provision_auth created it; grants are re-applied by both.
    CREATE FUNCTION grant_one_auth() RETURNS void LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
    BEGIN
      IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'one_auth') THEN
        RETURN;
      END IF;
      GRANT USAGE ON SCHEMA public TO one_auth;
      GRANT EXECUTE ON FUNCTION auth_login_lookup(text), session_issue(bytea, uuid, uuid, integer) TO one_auth;
    END $$;
    REVOKE ALL ON FUNCTION grant_one_auth() FROM PUBLIC;
    SELECT grant_one_auth();
    """)


def downgrade():
    op.execute(f"""
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'one_auth') THEN
        REVOKE EXECUTE ON FUNCTION auth_login_lookup(text) FROM one_auth;
      END IF;
    END $$;
    DROP FUNCTION grant_one_auth();
    DROP FUNCTION staff_account_create(bytea, text, text, text, text);
    DROP FUNCTION staff_password_set(bytea, uuid, text);
    DROP FUNCTION staff_account_emails(bytea);
    {staff_functions(False)}
    REVOKE ALL ON FUNCTION {staff_signatures(False)} FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION {staff_signatures(False)} TO one_app;
    GRANT EXECUTE ON FUNCTION auth_login_lookup(text) TO one_app;
    GRANT SELECT, INSERT, UPDATE ON sessions TO one_app;
    DROP FUNCTION session_revoke_member(uuid);
    DROP FUNCTION session_switch_org(bytea, uuid);
    DROP FUNCTION session_revoke(bytea);
    DROP FUNCTION session_touch(bytea);
    DROP FUNCTION session_issue(bytea, uuid, uuid, integer);
    DROP FUNCTION auth_session_actor(bytea);
    """)

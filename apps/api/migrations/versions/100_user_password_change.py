"""ONE-175 (ADR-0008 PR 3d): a signed-in person changes their own password.

Both functions are granted to one_auth only, the role that already reads password hashes for login (ONE-108); one_app
still never reads or writes user_credentials.
- auth_password_lookup(session): the user and current hash of a live session whose user and membership in the session's
  active organization are active. The API verifies the current password against it (argon2, in the service).
- auth_password_change(session, expected_hash, new_hash): same session rules; the hash must still be the one the API
  verified (two concurrent changes cannot both win), the new one is argon2id. Every other session of that person ends,
  the current one stays. The change is audited in the session's active organization ('auth.password_change'), with no
  hash in the metadata.
"""
from alembic import op

revision = "100_user_password_change"
down_revision = "099_platform_owner_password"
branch_labels = None
depends_on = None

SESSION_USER = """
      SELECT s.user_id, s.active_organization_id FROM public.sessions s
        JOIN public.users u ON u.id = s.user_id
        JOIN public.memberships m ON m.user_id = s.user_id AND m.organization_id = s.active_organization_id
        JOIN public.organizations o ON o.id = s.active_organization_id
      WHERE s.token_hash = p_session AND s.revoked_at IS NULL AND s.expires_at > now()
        AND u.status = 'active' AND u.deleted_at IS NULL
        AND m.status = 'active' AND m.deleted_at IS NULL AND o.deleted_at IS NULL"""


def grant_function(new):
    extra = ", auth_password_lookup(bytea), auth_password_change(bytea, text, text)" if new else ""
    return f"""
    CREATE OR REPLACE FUNCTION grant_one_auth() RETURNS void LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
    BEGIN
      IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'one_auth') THEN
        RETURN;
      END IF;
      GRANT USAGE ON SCHEMA public TO one_auth;
      GRANT EXECUTE ON FUNCTION auth_login_lookup(text), session_issue(bytea, uuid, uuid, integer){extra} TO one_auth;
    END $$;
    REVOKE ALL ON FUNCTION grant_one_auth() FROM PUBLIC;
    SELECT grant_one_auth();
    """


def upgrade():
    op.execute(f"""
    CREATE FUNCTION auth_password_lookup(p_session bytea) RETURNS TABLE(user_id uuid, password_hash text)
      LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v record;
    BEGIN
      IF p_session IS NULL OR length(p_session) <> 32 THEN RAISE EXCEPTION 'password:session'; END IF;
      {SESSION_USER} INTO v;
      IF NOT FOUND THEN RAISE EXCEPTION 'password:session'; END IF;
      RETURN QUERY SELECT v.user_id, c.password_hash FROM public.user_credentials c WHERE c.user_id = v.user_id;
    END $$;

    CREATE FUNCTION auth_password_change(p_session bytea, p_expected text, p_hash text) RETURNS void
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v record;
    BEGIN
      IF p_session IS NULL OR length(p_session) <> 32 THEN RAISE EXCEPTION 'password:session'; END IF;
      IF p_hash IS NULL OR p_hash !~ '^\\$argon2id\\$' OR length(p_hash) > 512 THEN RAISE EXCEPTION 'password:hash'; END IF;
      {SESSION_USER} INTO v;
      IF NOT FOUND THEN RAISE EXCEPTION 'password:session'; END IF;
      UPDATE public.user_credentials SET password_hash = p_hash, updated_at = now()
        WHERE user_id = v.user_id AND password_hash = p_expected;
      IF NOT FOUND THEN RAISE EXCEPTION 'password:changed'; END IF;
      UPDATE public.sessions SET revoked_at = now()
        WHERE user_id = v.user_id AND revoked_at IS NULL AND token_hash <> p_session;
      PERFORM set_config('app.organization_id', v.active_organization_id::text, true);
      INSERT INTO public.audit_events(id, organization_id, actor_type, actor_id, action, target_type, target_id, metadata)
        VALUES (gen_random_uuid(), v.active_organization_id, 'user', v.user_id, 'auth.password_change', 'user',
                v.user_id, '{{}}'::jsonb);
    END $$;

    REVOKE ALL ON FUNCTION auth_password_lookup(bytea), auth_password_change(bytea, text, text) FROM PUBLIC;
    """)
    op.execute(grant_function(True))


def downgrade():
    op.execute(grant_function(False))
    op.execute("DROP FUNCTION auth_password_lookup(bytea), auth_password_change(bytea, text, text);")

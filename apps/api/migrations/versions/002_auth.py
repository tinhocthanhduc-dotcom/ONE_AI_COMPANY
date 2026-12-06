"""Authentication credentials and sessions."""
from alembic import op

revision = "002_auth"
down_revision = "001_core"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE TABLE user_credentials (
      user_id uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
      password_hash text NOT NULL, updated_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE TABLE sessions (
      id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id),
      active_organization_id uuid NOT NULL REFERENCES organizations(id),
      token_hash bytea NOT NULL UNIQUE, created_at timestamptz NOT NULL DEFAULT now(),
      expires_at timestamptz NOT NULL, revoked_at timestamptz, last_seen_at timestamptz
    );
    REVOKE ALL ON user_credentials, sessions FROM PUBLIC, one_app;
    GRANT SELECT, INSERT, UPDATE ON sessions TO one_app;
    -- The owner is subject to FORCE RLS. These policies allow only the owner
    -- to read (never write) rows for the SECURITY DEFINER authentication lookups.
    CREATE POLICY auth_owner ON memberships FOR SELECT TO one_owner USING (true);
    CREATE POLICY auth_owner ON organizations FOR SELECT TO one_owner USING (true);
    CREATE FUNCTION auth_login_lookup(p_email text)
      RETURNS TABLE(user_id uuid, password_hash text, organization_id uuid)
      LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT u.id, c.password_hash, m.organization_id
      FROM public.users u JOIN public.user_credentials c ON c.user_id=u.id
      JOIN public.memberships m ON m.user_id=u.id
      JOIN public.organizations o ON o.id=m.organization_id
      WHERE lower(u.email)=lower(p_email) AND u.status='active' AND u.deleted_at IS NULL
        AND m.status='active' AND m.deleted_at IS NULL AND o.deleted_at IS NULL
      ORDER BY m.created_at, m.id LIMIT 1
    $$;
    CREATE FUNCTION auth_session_lookup(p_hash bytea)
      RETURNS TABLE(session_id uuid, user_id uuid, organization_id uuid,
                    role text, organization_status text, membership_active boolean)
      LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT s.id, s.user_id, s.active_organization_id, m.role, o.status,
             coalesce(m.status='active' AND m.deleted_at IS NULL, false)
      FROM public.sessions s JOIN public.users u ON u.id=s.user_id
      JOIN public.organizations o ON o.id=s.active_organization_id
      LEFT JOIN public.memberships m ON m.user_id=s.user_id AND m.organization_id=o.id
      WHERE s.token_hash=p_hash AND s.revoked_at IS NULL AND s.expires_at>now()
        AND u.status='active' AND u.deleted_at IS NULL AND o.deleted_at IS NULL
    $$;
    REVOKE ALL ON FUNCTION auth_login_lookup(text), auth_session_lookup(bytea) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION auth_login_lookup(text), auth_session_lookup(bytea) TO one_app;
    """)


def downgrade():
    op.execute("""
    DROP FUNCTION auth_session_lookup(bytea), auth_login_lookup(text);
    DROP POLICY auth_owner ON memberships;
    DROP POLICY auth_owner ON organizations;
    DROP TABLE sessions, user_credentials;
    """)

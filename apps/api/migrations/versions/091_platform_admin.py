"""ONE-168 (ADR-0008 PR 2): platform administrators of ONE itself, separate from every organization's accounts.

- platform_admins / platform_sessions / platform_audit_events: no organization_id, no RLS; no application role
  (one_app, one_sync, one_auth) has any privilege on them. They are read and written only by the SECURITY DEFINER
  functions below.
- one_platform (login role of the admin service, created outside migrations: infra/init-roles.sh or
  `python -m provision_platform`) has NO table privilege anywhere; it may only EXECUTE the platform_* functions.
- The functions belong to one_owner (the migration role), which RLS binds like any role: a function that must act inside
  one organization sets app.organization_id for that organization only (ADR-0008 D2, without BYPASSRLS).
- platform_audit_events is append-only for every role, like audit_events.

Administrators are created by `python -m platform_admin add` with the bootstrap role (ADR-0008 D1). The password hash
and TOTP check happen in the admin service; the database keeps the hash, the sealed TOTP secret and the sessions.
"""
from alembic import op

revision = "091_platform_admin"
down_revision = "090_session_functions"
branch_labels = None
depends_on = None

FUNCTIONS = ("platform_login_lookup(text)", "platform_login_failed(uuid)", "platform_session_issue(bytea, uuid)",
             "platform_session_lookup(bytea)", "platform_session_revoke(bytea)", "platform_org_list(bytea)")


def upgrade():
    op.execute(r"""
    CREATE TABLE platform_admins (
      id uuid PRIMARY KEY,
      email text NOT NULL CHECK (email = lower(email) AND length(email) BETWEEN 3 AND 254),
      display_name text NOT NULL CHECK (length(display_name) BETWEEN 1 AND 200),
      password_hash text NOT NULL CHECK (password_hash ~ '^\$argon2id\$' AND length(password_hash) <= 512),
      totp_ciphertext bytea NOT NULL CHECK (length(totp_ciphertext) BETWEEN 40 AND 200),
      status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended')),
      failed_logins integer NOT NULL DEFAULT 0 CHECK (failed_logins >= 0),
      locked_until timestamptz,
      last_login_at timestamptz,
      created_at timestamptz NOT NULL DEFAULT now(),
      updated_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE UNIQUE INDEX platform_admins_email ON platform_admins (email);

    CREATE TABLE platform_sessions (
      id uuid PRIMARY KEY,
      admin_id uuid NOT NULL REFERENCES platform_admins(id),
      token_hash bytea NOT NULL UNIQUE CHECK (length(token_hash) = 32),
      created_at timestamptz NOT NULL DEFAULT now(),
      expires_at timestamptz NOT NULL,
      revoked_at timestamptz,
      last_seen_at timestamptz,
      CHECK (expires_at <= created_at + interval '1 hour')
    );

    -- Never purged; organization_id is a plain uuid (no foreign key), so the record of a purged organization stays.
    CREATE TABLE platform_audit_events (
      id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
      admin_id uuid REFERENCES platform_admins(id),
      action text NOT NULL CHECK (action ~ '^platform\.[a-z_.]{1,60}$'),
      organization_id uuid,
      metadata jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (length(metadata::text) <= 4096),
      created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX platform_audit_events_created ON platform_audit_events (created_at);
    CREATE FUNCTION platform_audit_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      RAISE EXCEPTION 'platform_audit_events is append-only';
    END $$;
    CREATE TRIGGER platform_audit_events_append_only BEFORE UPDATE OR DELETE ON platform_audit_events
      FOR EACH ROW EXECUTE FUNCTION platform_audit_append_only();
    CREATE TRIGGER platform_audit_events_no_truncate BEFORE TRUNCATE ON platform_audit_events
      FOR EACH STATEMENT EXECUTE FUNCTION platform_audit_append_only();

    REVOKE ALL ON platform_admins, platform_sessions, platform_audit_events FROM PUBLIC;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'one_app') THEN
        REVOKE ALL ON platform_admins, platform_sessions, platform_audit_events FROM one_app;
      END IF;
    END $$;

    -- The admin of a live session, or NULL. Internal (not granted).
    CREATE FUNCTION platform_session_admin(p_hash bytea) RETURNS uuid
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT s.admin_id FROM public.platform_sessions s JOIN public.platform_admins a ON a.id = s.admin_id
      WHERE s.token_hash = p_hash AND s.revoked_at IS NULL AND s.expires_at > now() AND a.status = 'active'
    $$;
    REVOKE ALL ON FUNCTION platform_session_admin(bytea) FROM PUBLIC;

    -- Login step 1: the service verifies the argon2id hash and the TOTP code itself. A locked or suspended admin gets no
    -- row, so the service answers the same as for an unknown e-mail.
    CREATE FUNCTION platform_login_lookup(p_email text)
      RETURNS TABLE(admin_id uuid, password_hash text, totp_ciphertext bytea)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT a.id, a.password_hash, a.totp_ciphertext FROM public.platform_admins a
      WHERE a.email = lower(btrim(p_email)) AND a.status = 'active'
        AND (a.locked_until IS NULL OR a.locked_until <= now())
    $$;

    -- A wrong password or code: 5 in a row lock the account for 15 minutes (ADR-0008 D1).
    CREATE FUNCTION platform_login_failed(p_admin uuid) RETURNS void
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    BEGIN
      UPDATE public.platform_admins SET failed_logins = failed_logins + 1,
        locked_until = CASE WHEN failed_logins + 1 >= 5 THEN now() + interval '15 minutes' ELSE locked_until END,
        updated_at = now()
      WHERE id = p_admin;
      INSERT INTO public.platform_audit_events(admin_id, action) VALUES (p_admin, 'platform.login_failed');
    END $$;

    -- Login step 2, after both checks passed: a one-hour session.
    CREATE FUNCTION platform_session_issue(p_hash bytea, p_admin uuid) RETURNS uuid
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v_id uuid := gen_random_uuid();
    BEGIN
      IF p_hash IS NULL OR length(p_hash) <> 32 THEN RAISE EXCEPTION 'platform:hash'; END IF;
      IF NOT EXISTS (SELECT 1 FROM public.platform_admins WHERE id = p_admin AND status = 'active'
          AND (locked_until IS NULL OR locked_until <= now())) THEN
        RAISE EXCEPTION 'platform:admin';
      END IF;
      INSERT INTO public.platform_sessions(id, admin_id, token_hash, expires_at)
        VALUES (v_id, p_admin, p_hash, now() + interval '1 hour');
      UPDATE public.platform_admins SET failed_logins = 0, locked_until = NULL, last_login_at = now(), updated_at = now()
        WHERE id = p_admin;
      INSERT INTO public.platform_audit_events(admin_id, action) VALUES (p_admin, 'platform.login');
      RETURN v_id;
    END $$;

    CREATE FUNCTION platform_session_lookup(p_hash bytea)
      RETURNS TABLE(admin_id uuid, email text, display_name text, expires_at timestamptz)
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    BEGIN
      UPDATE public.platform_sessions SET last_seen_at = now()
        WHERE token_hash = p_hash AND revoked_at IS NULL AND platform_sessions.expires_at > now();
      RETURN QUERY SELECT a.id, a.email, a.display_name, s.expires_at
        FROM public.platform_sessions s JOIN public.platform_admins a ON a.id = s.admin_id
        WHERE s.token_hash = p_hash AND s.revoked_at IS NULL AND s.expires_at > now() AND a.status = 'active';
    END $$;

    CREATE FUNCTION platform_session_revoke(p_hash bytea) RETURNS boolean
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v_admin uuid;
    BEGIN
      UPDATE public.platform_sessions SET revoked_at = now() WHERE token_hash = p_hash AND revoked_at IS NULL
        RETURNING admin_id INTO v_admin;
      IF v_admin IS NULL THEN RETURN false; END IF;
      INSERT INTO public.platform_audit_events(admin_id, action) VALUES (v_admin, 'platform.logout');
      RETURN true;
    END $$;

    -- The organization list (ADR-0008 D4): counts only, never business data. one_owner reads organizations and
    -- memberships through the auth_owner policies (002); sessions has no RLS.
    CREATE FUNCTION platform_org_list(p_session bytea)
      RETURNS TABLE(id uuid, name text, slug text, status text, created_at timestamptz, deleted_at timestamptz,
                    members bigint, owners bigint, last_login_at timestamptz)
      LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    BEGIN
      IF public.platform_session_admin(p_session) IS NULL THEN RAISE EXCEPTION 'platform:session'; END IF;
      RETURN QUERY SELECT o.id, o.name, o.slug, o.status, o.created_at, o.deleted_at,
          (SELECT count(*) FROM public.memberships m WHERE m.organization_id = o.id AND m.deleted_at IS NULL),
          (SELECT count(*) FROM public.memberships m WHERE m.organization_id = o.id AND m.deleted_at IS NULL
             AND m.role = 'owner' AND m.status = 'active'),
          (SELECT max(s.created_at) FROM public.sessions s WHERE s.active_organization_id = o.id)
        FROM public.organizations o ORDER BY o.created_at, o.id;
    END $$;
    """)
    op.execute(f"""
    REVOKE ALL ON FUNCTION {", ".join(FUNCTIONS)} FROM PUBLIC;

    -- one_platform exists only where infra/init-roles.sh or provision_platform created it; both re-apply these grants.
    CREATE FUNCTION grant_one_platform() RETURNS void LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
    BEGIN
      IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'one_platform') THEN
        RETURN;
      END IF;
      GRANT USAGE ON SCHEMA public TO one_platform;
      GRANT EXECUTE ON FUNCTION {", ".join(FUNCTIONS)} TO one_platform;
    END $$;
    REVOKE ALL ON FUNCTION grant_one_platform() FROM PUBLIC;
    SELECT grant_one_platform();
    """)


def downgrade():
    op.execute(f"""
    DROP FUNCTION grant_one_platform();
    DROP FUNCTION {", ".join(FUNCTIONS)}, platform_session_admin(bytea);
    DROP TABLE platform_audit_events, platform_sessions, platform_admins;
    DROP FUNCTION platform_audit_append_only();
    """)

"""ONE-169 (ADR-0008 PR 3a): a TOTP code opens at most one platform session (review #355 Low).

The admin service checks the 6-digit code (the database never holds the TOTP secret in clear), then passes the 30-second
step that matched. platform_session_issue now refuses a step that is not newer than the last one used by that admin, and
a step more than one step away from the database clock. A code seen over someone's shoulder or replayed from a captured
form cannot open a second session within its 90-second window.

grant_one_platform() is replaced so it grants the new signature; the old two-argument function is dropped.
"""
from alembic import op

revision = "095_platform_totp_step"
down_revision = "092_platform_admin"
branch_labels = None
depends_on = None

FUNCTIONS = ("platform_login_lookup(text)", "platform_login_failed(uuid)", "platform_session_issue(bytea, uuid, bigint)",
             "platform_session_lookup(bytea)", "platform_session_revoke(bytea)", "platform_org_list(bytea)")
OLD_FUNCTIONS = tuple(f.replace("platform_session_issue(bytea, uuid, bigint)", "platform_session_issue(bytea, uuid)")
                      for f in FUNCTIONS)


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
    ALTER TABLE platform_admins ADD COLUMN totp_last_step bigint CHECK (totp_last_step >= 0);
    DROP FUNCTION platform_session_issue(bytea, uuid);

    -- Login step 2, after the service verified the password and the TOTP code of step p_step: a one-hour session.
    CREATE FUNCTION platform_session_issue(p_hash bytea, p_admin uuid, p_step bigint) RETURNS uuid
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v_id uuid := gen_random_uuid();
      v_now bigint := floor(extract(epoch FROM clock_timestamp()) / 30)::bigint;
      v_last bigint;
    BEGIN
      IF p_hash IS NULL OR length(p_hash) <> 32 THEN RAISE EXCEPTION 'platform:hash'; END IF;
      SELECT totp_last_step INTO v_last FROM public.platform_admins
        WHERE id = p_admin AND status = 'active' AND (locked_until IS NULL OR locked_until <= now())
        FOR UPDATE;
      IF NOT FOUND THEN RAISE EXCEPTION 'platform:admin'; END IF;
      IF p_step IS NULL OR abs(p_step - v_now) > 1 THEN RAISE EXCEPTION 'platform:totp_step'; END IF;
      IF v_last IS NOT NULL AND p_step <= v_last THEN RAISE EXCEPTION 'platform:totp_reused'; END IF;
      INSERT INTO public.platform_sessions(id, admin_id, token_hash, expires_at)
        VALUES (v_id, p_admin, p_hash, now() + interval '1 hour');
      UPDATE public.platform_admins SET failed_logins = 0, locked_until = NULL, last_login_at = now(),
        totp_last_step = p_step, updated_at = now()
        WHERE id = p_admin;
      INSERT INTO public.platform_audit_events(admin_id, action) VALUES (p_admin, 'platform.login');
      RETURN v_id;
    END $$;
    REVOKE ALL ON FUNCTION platform_session_issue(bytea, uuid, bigint) FROM PUBLIC;
    """)
    op.execute(grant_function(FUNCTIONS))


def downgrade():
    op.execute(r"""
    DROP FUNCTION platform_session_issue(bytea, uuid, bigint);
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
    REVOKE ALL ON FUNCTION platform_session_issue(bytea, uuid) FROM PUBLIC;
    ALTER TABLE platform_admins DROP COLUMN totp_last_step;
    """)
    op.execute(grant_function(OLD_FUNCTIONS))

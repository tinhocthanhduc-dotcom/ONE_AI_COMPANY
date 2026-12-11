"""ONE-106: the owner adds, locks and resets staff accounts on the web (Founder, 11/12/2026).

one_app cannot write `users` or `user_credentials` (002_auth). These SECURITY DEFINER functions let it do exactly
three things inside the tenant set for the transaction, and only for an actor who is an active owner there:
- staff_account_create: a NEW user (e-mail never used before) with a password hash and an active operator/admin
  membership. Never an owner: raising someone to owner stays a server command.
- staff_password_set: a new password hash for an operator/admin of this organization who belongs to no other
  organization (an owner must not take over an account another tenant also uses); every session of that user is
  revoked.
- staff_account_emails: the e-mails of this organization's members, for the owner's staff page only.
Locking/unlocking is a membership status change, which one_app could already make (001_core); the API limits it.
"""
from alembic import op

revision = "062_staff_accounts"
down_revision = "061_review_auto_approve"
branch_labels = None
depends_on = None

OWNER_CHECK = """
  IF v_org IS NULL THEN RAISE EXCEPTION 'staff:tenant'; END IF;
  IF NOT EXISTS (SELECT 1 FROM public.memberships m JOIN public.users u ON u.id = m.user_id
      JOIN public.organizations o ON o.id = m.organization_id
      WHERE m.organization_id = v_org AND m.user_id = p_actor AND m.role = 'owner' AND m.status = 'active'
        AND m.deleted_at IS NULL AND u.status = 'active' AND u.deleted_at IS NULL
        AND o.status = 'active' AND o.deleted_at IS NULL) THEN
    RAISE EXCEPTION 'staff:forbidden';
  END IF;
"""


def upgrade():
    op.execute(f"""
    CREATE FUNCTION staff_account_create(p_actor uuid, p_email text, p_name text, p_hash text, p_role text)
      RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v_org uuid := NULLIF(current_setting('app.organization_id', true), '')::uuid;
      v_user uuid := gen_random_uuid();
      v_name text := btrim(regexp_replace(coalesce(p_name, ''), '\\s+', ' ', 'g'));
    BEGIN
      {OWNER_CHECK}
      IF p_role IS NULL OR p_role NOT IN ('operator', 'admin') THEN RAISE EXCEPTION 'staff:role'; END IF;
      IF p_email IS NULL OR p_email <> lower(p_email) OR length(p_email) > 254
         OR p_email !~ '^[^@[:space:]]{{1,64}}@[a-z0-9-]+(\\.[a-z0-9-]+)+$' THEN
        RAISE EXCEPTION 'staff:email_format';
      END IF;
      IF length(v_name) NOT BETWEEN 1 AND 200 THEN RAISE EXCEPTION 'staff:name'; END IF;
      IF p_hash IS NULL OR length(p_hash) > 512 OR p_hash !~ '^\\$argon2id\\$' THEN RAISE EXCEPTION 'staff:hash'; END IF;
      -- Same lock as onboarding and staff_cli: one account per e-mail, never reused.
      PERFORM pg_advisory_xact_lock(hashtext('one.onboard'));
      IF EXISTS (SELECT 1 FROM public.users WHERE lower(email) = p_email) THEN RAISE EXCEPTION 'staff:email_taken'; END IF;
      INSERT INTO public.users(id, email, display_name, status) VALUES (v_user, p_email, v_name, 'active');
      INSERT INTO public.user_credentials(user_id, password_hash) VALUES (v_user, p_hash);
      INSERT INTO public.memberships(id, organization_id, user_id, role, status)
        VALUES (gen_random_uuid(), v_org, v_user, p_role, 'active');
      RETURN v_user;
    END $$;

    CREATE FUNCTION staff_password_set(p_actor uuid, p_user uuid, p_hash text)
      RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v_org uuid := NULLIF(current_setting('app.organization_id', true), '')::uuid;
    BEGIN
      {OWNER_CHECK}
      IF p_user IS NULL OR p_user = p_actor THEN RAISE EXCEPTION 'staff:self'; END IF;
      IF NOT EXISTS (SELECT 1 FROM public.memberships WHERE organization_id = v_org AND user_id = p_user
          AND role IN ('operator', 'admin') AND deleted_at IS NULL) THEN
        RAISE EXCEPTION 'staff:member';
      END IF;
      IF EXISTS (SELECT 1 FROM public.memberships WHERE user_id = p_user AND organization_id <> v_org) THEN
        RAISE EXCEPTION 'staff:shared';
      END IF;
      IF p_hash IS NULL OR length(p_hash) > 512 OR p_hash !~ '^\\$argon2id\\$' THEN RAISE EXCEPTION 'staff:hash'; END IF;
      INSERT INTO public.user_credentials(user_id, password_hash) VALUES (p_user, p_hash)
        ON CONFLICT (user_id) DO UPDATE SET password_hash = EXCLUDED.password_hash, updated_at = now();
      UPDATE public.sessions SET revoked_at = now() WHERE user_id = p_user AND revoked_at IS NULL;
    END $$;

    CREATE FUNCTION staff_account_emails(p_actor uuid) RETURNS TABLE(user_id uuid, email text)
      LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v_org uuid := NULLIF(current_setting('app.organization_id', true), '')::uuid;
    BEGIN
      {OWNER_CHECK}
      RETURN QUERY SELECT m.user_id, u.email FROM public.memberships m JOIN public.users u ON u.id = m.user_id
        WHERE m.organization_id = v_org AND m.deleted_at IS NULL;
    END $$;

    REVOKE ALL ON FUNCTION staff_account_create(uuid, text, text, text, text), staff_password_set(uuid, uuid, text),
      staff_account_emails(uuid) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION staff_account_create(uuid, text, text, text, text), staff_password_set(uuid, uuid, text),
      staff_account_emails(uuid) TO one_app;
    """)


def downgrade():
    op.execute("""
    DROP FUNCTION staff_account_emails(uuid);
    DROP FUNCTION staff_password_set(uuid, uuid, text);
    DROP FUNCTION staff_account_create(uuid, text, text, text, text);
    """)

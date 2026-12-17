"""ONE-172 (ADR-0008 PR 3b): the platform admin creates, renames, suspends and resumes customer organizations.

All three are SECURITY DEFINER functions owned by one_owner, granted to one_platform only, each checking the platform
session first and writing platform_audit_events (with the organization id) and the organization's own audit_events.

- platform_org_create: the same rows as `python -m onboard` (organization, owner user + argon2id hash computed by the
  service, owner membership, policy v1, business profile v1, the agents, monthly budgets, audit org.onboard). Tenant
  rows are written with app.organization_id set to the new organization only, so RLS binds them. An existing e-mail or
  slug is refused. At most 10 creations a day for the whole platform (ADR-0008 "Rủi ro còn lại": caps live in the DB).
- platform_org_rename: name only (the slug never changes).
- platform_org_set_status: active <-> suspended; the slug must be typed back. Suspended = the tenant API refuses every
  write (main.py), every *_due_organizations function skips it (NC-168-08). At most 20 status changes a day.
A deleted organization (deleted_at set, PR 6) cannot be renamed or resumed here.
"""
from alembic import op

revision = "096_platform_org_manage"
down_revision = "095_platform_totp_step"
branch_labels = None
depends_on = None

NEW = ("platform_org_create(bytea, text, text, text, text, text, bigint, jsonb, jsonb, text[])",
       "platform_org_rename(bytea, uuid, text)",
       "platform_org_set_status(bytea, uuid, text, text)")
OLD = ("platform_login_lookup(text)", "platform_login_failed(uuid)", "platform_session_issue(bytea, uuid, bigint)",
       "platform_session_lookup(bytea)", "platform_session_revoke(bytea)", "platform_org_list(bytea)")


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
    -- Number of platform actions of this kind in the last 24 hours (caps, ADR-0008 "Rủi ro còn lại").
    CREATE FUNCTION platform_recent(p_action text) RETURNS bigint
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT count(*) FROM public.platform_audit_events WHERE action = p_action AND created_at > now() - interval '24 hours'
    $$;
    REVOKE ALL ON FUNCTION platform_recent(text) FROM PUBLIC;

    CREATE FUNCTION platform_org_create(p_session bytea, p_name text, p_slug text, p_owner_email text,
        p_owner_name text, p_password_hash text, p_monthly_minor bigint, p_policy jsonb, p_profile jsonb,
        p_roles text[])
      RETURNS TABLE(new_organization_id uuid, owner_user_id uuid)
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v_admin uuid := public.platform_session_admin(p_session);
      v_org uuid := gen_random_uuid();
      v_user uuid := gen_random_uuid();
      v_agent uuid;
      v_role text;
      v_month date := date_trunc('month', now() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date;
    BEGIN
      IF v_admin IS NULL THEN RAISE EXCEPTION 'platform:session'; END IF;
      IF p_name IS NULL OR length(p_name) NOT BETWEEN 1 AND 200 OR p_name <> btrim(p_name) THEN
        RAISE EXCEPTION 'platform:invalid name';
      END IF;
      IF p_slug IS NULL OR p_slug !~ '^[a-z0-9](?:[a-z0-9-]{1,38}[a-z0-9])$' THEN RAISE EXCEPTION 'platform:invalid slug'; END IF;
      IF p_owner_email IS NULL OR p_owner_email <> lower(btrim(p_owner_email)) OR length(p_owner_email) > 254
          OR p_owner_email !~ '^[^@\s]{1,64}@[a-z0-9-]+(\.[a-z0-9-]+)+$' THEN
        RAISE EXCEPTION 'platform:invalid email';
      END IF;
      IF p_owner_name IS NULL OR length(p_owner_name) NOT BETWEEN 1 AND 200 THEN RAISE EXCEPTION 'platform:invalid owner_name'; END IF;
      IF p_password_hash IS NULL OR p_password_hash !~ '^\$argon2id\$' OR length(p_password_hash) > 512 THEN
        RAISE EXCEPTION 'platform:invalid password_hash';
      END IF;
      IF p_monthly_minor IS NULL OR p_monthly_minor NOT BETWEEN 0 AND 1000000000 THEN RAISE EXCEPTION 'platform:invalid budget'; END IF;
      IF p_policy IS NULL OR jsonb_typeof(p_policy) <> 'object' OR length(p_policy::text) > 4096
          OR p_profile IS NULL OR jsonb_typeof(p_profile) <> 'object' OR length(p_profile::text) > 16384 THEN
        RAISE EXCEPTION 'platform:invalid document';
      END IF;
      IF p_roles IS NULL OR cardinality(p_roles) NOT BETWEEN 1 AND 20 THEN RAISE EXCEPTION 'platform:invalid roles'; END IF;
      PERFORM pg_advisory_xact_lock(hashtext('one.onboard'));  -- same lock as python -m onboard
      IF public.platform_recent('platform.org_create') >= 10 THEN RAISE EXCEPTION 'platform:daily_limit'; END IF;
      IF EXISTS (SELECT 1 FROM public.users WHERE lower(email) = p_owner_email) THEN RAISE EXCEPTION 'platform:email_taken'; END IF;
      IF EXISTS (SELECT 1 FROM public.organizations WHERE slug = p_slug) THEN RAISE EXCEPTION 'platform:slug_taken'; END IF;

      PERFORM set_config('app.organization_id', v_org::text, true);
      INSERT INTO public.organizations(id, name, slug, status) VALUES (v_org, p_name, p_slug, 'active');
      INSERT INTO public.users(id, email, display_name, status) VALUES (v_user, p_owner_email, p_owner_name, 'active');
      INSERT INTO public.user_credentials(user_id, password_hash) VALUES (v_user, p_password_hash);
      INSERT INTO public.memberships(id, organization_id, user_id, role, status)
        VALUES (gen_random_uuid(), v_org, v_user, 'owner', 'active');
      INSERT INTO public.policy_versions(id, organization_id, version, document, created_by)
        VALUES (gen_random_uuid(), v_org, 1, p_policy, v_user);
      INSERT INTO public.business_profiles(id, organization_id, version, document, created_by)
        VALUES (gen_random_uuid(), v_org, 1, p_profile, v_user);
      INSERT INTO public.budget_accounts(id, organization_id, scope, scope_id, period, period_start, limit_minor)
        VALUES (gen_random_uuid(), v_org, 'org', v_org, 'month', v_month, p_monthly_minor);
      FOREACH v_role IN ARRAY p_roles LOOP
        v_agent := gen_random_uuid();
        INSERT INTO public.agents(id, organization_id, role_key, status) VALUES (v_agent, v_org, v_role, 'active');
        INSERT INTO public.budget_accounts(id, organization_id, scope, scope_id, period, period_start, limit_minor)
          VALUES (gen_random_uuid(), v_org, 'agent', v_agent, 'month', v_month, p_monthly_minor);
      END LOOP;
      INSERT INTO public.audit_events(id, organization_id, actor_type, action, target_type, target_id, metadata)
        VALUES (gen_random_uuid(), v_org, 'system', 'org.onboard', 'organization', v_org,
                jsonb_build_object('via', 'platform_admin', 'policy_version', 1, 'profile_version', 1,
                                   'roles', to_jsonb(p_roles), 'budget_month', v_month::text,
                                   'monthly_limit_minor', p_monthly_minor));
      INSERT INTO public.platform_audit_events(admin_id, action, organization_id, metadata)
        VALUES (v_admin, 'platform.org_create', v_org, jsonb_build_object('slug', p_slug));
      RETURN QUERY SELECT v_org, v_user;
    END $$;

    CREATE FUNCTION platform_org_rename(p_session bytea, p_org uuid, p_name text) RETURNS void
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
      UPDATE public.organizations SET name = p_name, updated_at = now() WHERE id = p_org;
      INSERT INTO public.audit_events(id, organization_id, actor_type, action, target_type, target_id, metadata)
        VALUES (gen_random_uuid(), p_org, 'system', 'org.rename', 'organization', p_org,
                jsonb_build_object('via', 'platform_admin'));
      INSERT INTO public.platform_audit_events(admin_id, action, organization_id)
        VALUES (v_admin, 'platform.org_rename', p_org);
    END $$;

    CREATE FUNCTION platform_org_set_status(p_session bytea, p_org uuid, p_status text, p_typed_slug text) RETURNS void
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v_admin uuid := public.platform_session_admin(p_session);
      v_slug text;
      v_status text;
    BEGIN
      IF v_admin IS NULL THEN RAISE EXCEPTION 'platform:session'; END IF;
      IF p_status IS NULL OR p_status NOT IN ('active', 'suspended') THEN RAISE EXCEPTION 'platform:invalid status'; END IF;
      PERFORM set_config('app.organization_id', p_org::text, true);
      SELECT slug, status INTO v_slug, v_status FROM public.organizations WHERE id = p_org AND deleted_at IS NULL FOR UPDATE;
      IF NOT FOUND THEN RAISE EXCEPTION 'platform:not_found'; END IF;
      IF p_typed_slug IS DISTINCT FROM v_slug THEN RAISE EXCEPTION 'platform:confirm'; END IF;
      IF v_status = p_status THEN RETURN; END IF;
      IF public.platform_recent('platform.org_suspend') + public.platform_recent('platform.org_resume') >= 20 THEN
        RAISE EXCEPTION 'platform:daily_limit';
      END IF;
      UPDATE public.organizations SET status = p_status, updated_at = now() WHERE id = p_org;
      INSERT INTO public.audit_events(id, organization_id, actor_type, action, target_type, target_id, metadata)
        VALUES (gen_random_uuid(), p_org, 'system', CASE p_status WHEN 'suspended' THEN 'org.suspend' ELSE 'org.resume' END,
                'organization', p_org, jsonb_build_object('via', 'platform_admin'));
      INSERT INTO public.platform_audit_events(admin_id, action, organization_id)
        VALUES (v_admin, CASE p_status WHEN 'suspended' THEN 'platform.org_suspend' ELSE 'platform.org_resume' END, p_org);
    END $$;
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {', '.join(NEW)} FROM PUBLIC;")
    op.execute(grant_function(OLD + NEW))


def downgrade():
    op.execute(grant_function(OLD))
    op.execute(f"DROP FUNCTION {', '.join(NEW)}, platform_recent(text);")

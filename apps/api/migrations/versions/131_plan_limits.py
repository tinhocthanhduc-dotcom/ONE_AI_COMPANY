"""ONE-232: the plan of an organization and what it includes (plans.py, docs/PRICING.md).

- `plan_limits`: at most one row per organization, written only by platform_org_set_plan; one_app reads its own row.
  No row = no limit, which is every organization at the time of this migration: nothing changes for them.
- platform_org_plan / platform_org_set_plan for the platform admin page (session checked first, both audits written).
"""
import importlib.util
from pathlib import Path

from alembic import op

revision = "131_plan_limits"
down_revision = "130_process_switches"
branch_labels = None
depends_on = None

_spec = importlib.util.spec_from_file_location("m105", Path(__file__).with_name("105_platform_org_delete.py"))
m105 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m105)

NEW = ("platform_org_plan(bytea, uuid)", "platform_org_set_plan(bytea, uuid, text, integer, integer)")
OLD = (*m105.OLD, *m105.NEW)
TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    CREATE TABLE plan_limits (
      organization_id uuid PRIMARY KEY REFERENCES organizations(id),
      plan_code varchar(20) NOT NULL CHECK (plan_code IN ('KHOIDAU', 'TANGTRUONG', 'DOANHNGHIEP')),
      extra_runs integer NOT NULL DEFAULT 0 CHECK (extra_runs BETWEEN 0 AND 100000),
      extra_sources integer NOT NULL DEFAULT 0 CHECK (extra_sources BETWEEN 0 AND 100),
      updated_at timestamptz NOT NULL DEFAULT now()
    );
    REVOKE ALL ON plan_limits FROM PUBLIC, one_app;
    GRANT SELECT ON plan_limits TO one_app;
    ALTER TABLE plan_limits ENABLE ROW LEVEL SECURITY;
    ALTER TABLE plan_limits FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON plan_limits USING ({TENANT}) WITH CHECK ({TENANT});
    """)
    op.execute(r"""
    CREATE FUNCTION platform_org_plan(p_session bytea, p_org uuid)
      RETURNS TABLE(plan text, more_runs integer, more_sources integer, active_agents bigint)
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    BEGIN
      IF public.platform_session_admin(p_session) IS NULL THEN RAISE EXCEPTION 'platform:session'; END IF;
      PERFORM set_config('app.organization_id', p_org::text, true);
      RETURN QUERY SELECT (SELECT l.plan_code::text FROM public.plan_limits l WHERE l.organization_id = p_org),
        coalesce((SELECT l.extra_runs FROM public.plan_limits l WHERE l.organization_id = p_org), 0),
        coalesce((SELECT l.extra_sources FROM public.plan_limits l WHERE l.organization_id = p_org), 0),
        (SELECT count(*) FROM public.agents a WHERE a.organization_id = p_org AND a.status = 'active');
    END $$;

    -- p_plan NULL takes the organization off any plan (no limits).
    CREATE FUNCTION platform_org_set_plan(p_session bytea, p_org uuid, p_plan text, p_runs integer, p_sources integer)
      RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v_admin uuid := public.platform_session_admin(p_session);
    BEGIN
      IF v_admin IS NULL THEN RAISE EXCEPTION 'platform:session'; END IF;
      IF p_plan IS NOT NULL AND p_plan NOT IN ('KHOIDAU', 'TANGTRUONG', 'DOANHNGHIEP')
          OR p_runs IS NULL OR p_runs NOT BETWEEN 0 AND 100000 OR p_sources IS NULL OR p_sources NOT BETWEEN 0 AND 100 THEN
        RAISE EXCEPTION 'platform:invalid plan';
      END IF;
      PERFORM set_config('app.organization_id', p_org::text, true);
      PERFORM 1 FROM public.organizations WHERE id = p_org AND deleted_at IS NULL FOR UPDATE;
      IF NOT FOUND THEN RAISE EXCEPTION 'platform:not_found'; END IF;
      IF p_plan IS NULL THEN
        DELETE FROM public.plan_limits WHERE organization_id = p_org;
      ELSE
        INSERT INTO public.plan_limits(organization_id, plan_code, extra_runs, extra_sources)
          VALUES (p_org, p_plan, p_runs, p_sources)
          ON CONFLICT (organization_id) DO UPDATE SET plan_code = p_plan, extra_runs = p_runs, extra_sources = p_sources,
            updated_at = now();
      END IF;
      INSERT INTO public.audit_events(id, organization_id, actor_type, action, target_type, target_id, metadata)
        VALUES (gen_random_uuid(), p_org, 'system', 'org.plan', 'organization', p_org,
                jsonb_build_object('via', 'platform_admin', 'plan', p_plan, 'extra_runs', p_runs, 'extra_sources', p_sources));
      INSERT INTO public.platform_audit_events(admin_id, action, organization_id, metadata)
        VALUES (v_admin, 'platform.org_plan', p_org, jsonb_build_object('plan', p_plan));
    END $$;
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {', '.join(NEW)} FROM PUBLIC;")
    op.execute(m105.grant_function(OLD + NEW))


def downgrade():
    op.execute(m105.grant_function(OLD))
    op.execute(f"""
    ALTER TABLE plan_limits NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM plan_limits) THEN
        RAISE EXCEPTION 'organizations are on a plan: take them off first';
      END IF;
    END $$;
    DROP FUNCTION {', '.join(NEW)};
    DROP TABLE plan_limits;
    """)

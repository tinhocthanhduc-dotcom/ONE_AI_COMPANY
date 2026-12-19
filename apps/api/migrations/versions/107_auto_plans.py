"""ONE-183: plans ONE makes by itself, once per period (DATA-CONTRACT §118).

Founder 19/12/2026: at the start of each month ONE draws up the plan, each Monday it breaks the month into the week's
work, each morning it lists today's work. This table records that a period's plan was made (one row per organization,
kind and period), what it did (summary: figures and counts only, no customer data) and the case it opened for the
owner. Rows are written by the worker and never changed or deleted.

- auto_plan_organizations(): active organizations with an active owner, for the worker's pass (the plan's steps then
  run in each organization's own transaction).
"""
import migration_sql
from alembic import op

revision = "107_auto_plans"
down_revision = "106_brief_outcome"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    CREATE TABLE auto_plans (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      kind varchar(10) NOT NULL CHECK (kind IN ('month', 'week')),
      period_start date NOT NULL,
      summary jsonb NOT NULL CHECK (jsonb_typeof(summary) = 'object'),
      case_id uuid,
      created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, kind, period_start),
      CHECK (kind <> 'month' OR extract(day FROM period_start) = 1),
      CHECK (kind <> 'week' OR extract(isodow FROM period_start) = 1)
    );
    ALTER TABLE auto_plans ENABLE ROW LEVEL SECURITY;
    ALTER TABLE auto_plans FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON auto_plans USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER auto_plans_no_change BEFORE UPDATE OR DELETE ON auto_plans FOR EACH ROW
      EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER auto_plans_no_truncate BEFORE TRUNCATE ON auto_plans
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    REVOKE ALL ON auto_plans FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON auto_plans TO one_app;

    CREATE FUNCTION auto_plan_organizations() RETURNS TABLE(organization_id uuid)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT o.id FROM public.organizations o
      WHERE o.status = 'active' AND o.deleted_at IS NULL
        AND EXISTS (SELECT 1 FROM public.memberships m WHERE m.organization_id = o.id AND m.role = 'owner'
          AND m.status = 'active' AND m.deleted_at IS NULL)
    $$;
    REVOKE ALL ON FUNCTION auto_plan_organizations() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION auto_plan_organizations() TO one_app;
    """)
    # A platform reset empties auto_plans too (tenant_tables.RESET, migration 102's platform_reset_tables).
    migration_sql.change_reset_tables(op, add={"auto_plans"})


def downgrade():
    migration_sql.change_reset_tables(op, drop={"auto_plans"})
    op.execute("""
    ALTER TABLE auto_plans NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM auto_plans) THEN
        RAISE EXCEPTION 'auto plans would be lost';
      END IF;
    END $$;
    DROP FUNCTION auto_plan_organizations();
    DROP TABLE auto_plans;
    """)

"""ONE-211: agents do the Việc the CEO gives them and another agent checks the result.

Founder 24/12/2026 ("Làm cả 3, thẻ tiền trước", part 2). Internal work only: reports and drafts inside ONE. Sending to
customers and spending money still wait for the owner.

- agent_work: one row per Việc an agent took. working -> checking -> passed | to_owner | dropped; round 1 or 2 (the
  work is redone at most once). A finished row never changes.
- agent_reports may hold `work_check`, the checker's verdict.
- agent_work_due_organizations(): active organizations with unfinished agent work, for the worker's pass.
"""
import migration_sql
from alembic import op

revision = "120_agent_work"
down_revision = "119_app_task_decisions"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
ROLES = "'finance', 'sales', 'customer_care', 'marketing', 'operations'"
KINDS_OLD = ("'research','ceo_plan','finance','audit','sales','marketing','operations','strategy','product',"
             "'engineering','customer_care','ceo_brief','request_plan'")


def upgrade():
    op.execute(f"""
    ALTER TABLE agent_reports DROP CONSTRAINT agent_reports_kind_check;
    ALTER TABLE agent_reports ADD CONSTRAINT agent_reports_kind_check CHECK (kind IN ({KINDS_OLD}, 'work_check'));

    CREATE TABLE agent_work (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      case_id uuid NOT NULL,
      role_key varchar(30) NOT NULL CHECK (role_key IN ({ROLES})),
      worker_agent_id uuid NOT NULL,
      checker_agent_id uuid NOT NULL,
      brief varchar(500) NOT NULL CHECK (length(brief) > 0),
      round smallint NOT NULL DEFAULT 1 CHECK (round IN (1, 2)),
      status varchar(10) NOT NULL DEFAULT 'working'
        CHECK (status IN ('working', 'checking', 'passed', 'to_owner', 'dropped')),
      work_task_id uuid,
      check_task_id uuid,
      feedback varchar(300) NOT NULL DEFAULT '',
      reason varchar(20) CHECK (reason ~ '^[a-z][a-z_]{{0,19}}$'),
      created_at timestamptz NOT NULL DEFAULT now(),
      updated_at timestamptz NOT NULL DEFAULT now(),
      finished_at timestamptz,
      UNIQUE (organization_id, id),
      UNIQUE (organization_id, case_id),
      CHECK (worker_agent_id <> checker_agent_id),
      CHECK ((status IN ('passed', 'to_owner', 'dropped')) = (finished_at IS NOT NULL)),
      CHECK ((status IN ('to_owner', 'dropped')) = (reason IS NOT NULL)),
      CHECK (status NOT IN ('checking', 'passed') OR (work_task_id IS NOT NULL AND check_task_id IS NOT NULL)),
      FOREIGN KEY (organization_id, case_id) REFERENCES cases(organization_id, id),
      FOREIGN KEY (organization_id, worker_agent_id) REFERENCES agents(organization_id, id),
      FOREIGN KEY (organization_id, checker_agent_id) REFERENCES agents(organization_id, id),
      FOREIGN KEY (organization_id, work_task_id) REFERENCES tasks(organization_id, id),
      FOREIGN KEY (organization_id, check_task_id) REFERENCES tasks(organization_id, id)
    );
    CREATE INDEX agent_work_open ON agent_work (organization_id, created_at) WHERE finished_at IS NULL;
    ALTER TABLE agent_work ENABLE ROW LEVEL SECURITY;
    ALTER TABLE agent_work FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON agent_work USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE POLICY agent_work_discovery ON agent_work FOR SELECT TO one_owner USING (true);
    REVOKE ALL ON agent_work FROM PUBLIC, one_app;
    GRANT SELECT ON agent_work TO one_app;
    GRANT INSERT (id, organization_id, case_id, role_key, worker_agent_id, checker_agent_id, brief) ON agent_work TO one_app;
    GRANT UPDATE (round, status, work_task_id, check_task_id, feedback, reason, updated_at, finished_at)
      ON agent_work TO one_app;

    CREATE FUNCTION agent_work_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF OLD.finished_at IS NOT NULL THEN
        RAISE EXCEPTION 'agent work already finished';
      END IF;
      IF NEW.round < OLD.round THEN
        RAISE EXCEPTION 'agent work round cannot go back';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER agent_work_once BEFORE UPDATE ON agent_work FOR EACH ROW EXECUTE FUNCTION agent_work_guard();

    CREATE FUNCTION agent_work_due_organizations() RETURNS TABLE(organization_id uuid)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT o.id FROM public.organizations o WHERE o.status = 'active' AND o.deleted_at IS NULL
        AND EXISTS (SELECT 1 FROM public.agent_work w WHERE w.organization_id = o.id AND w.finished_at IS NULL)
    $$;
    REVOKE ALL ON FUNCTION agent_work_due_organizations() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION agent_work_due_organizations() TO one_app;
    """)
    # A platform reset empties it too (tenant_tables.RESET, migration 102's platform_reset_tables).
    migration_sql.change_reset_tables(op, add={"agent_work"})


def downgrade():
    op.execute("""
    ALTER TABLE agent_reports NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE agent_work NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM agent_work) OR EXISTS (SELECT 1 FROM agent_reports WHERE kind = 'work_check') THEN
        RAISE EXCEPTION 'agent work or its checks would be lost';
      END IF;
    END $$;
    ALTER TABLE agent_reports FORCE ROW LEVEL SECURITY;
    """)
    migration_sql.change_reset_tables(op, drop={"agent_work"})
    op.execute(f"""
    DROP FUNCTION agent_work_due_organizations();
    DROP TABLE agent_work;
    DROP FUNCTION agent_work_guard();
    ALTER TABLE agent_reports DROP CONSTRAINT agent_reports_kind_check;
    ALTER TABLE agent_reports ADD CONSTRAINT agent_reports_kind_check CHECK (kind IN ({KINDS_OLD}));
    """)

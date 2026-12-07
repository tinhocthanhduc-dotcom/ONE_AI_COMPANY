"""Append-only agent reports (ONE-015): one report per task run, tenant-isolated."""
from alembic import op

revision = "011_agent_reports"
down_revision = "010_dev_cancel"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(r"""
    CREATE TABLE agent_reports (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      task_id uuid NOT NULL, task_run_id uuid NOT NULL, agent_id uuid NOT NULL,
      kind text NOT NULL CHECK (kind IN ('research')),
      report jsonb NOT NULL CHECK (jsonb_typeof(report) = 'object' AND pg_column_size(report) <= 65536),
      actual_minor bigint NOT NULL CHECK (actual_minor >= 0),
      created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, id), UNIQUE (organization_id, task_run_id),
      FOREIGN KEY (organization_id, task_id) REFERENCES tasks(organization_id, id),
      FOREIGN KEY (organization_id, task_run_id) REFERENCES task_runs(organization_id, id),
      FOREIGN KEY (organization_id, agent_id) REFERENCES agents(organization_id, id)
    );
    CREATE INDEX agent_reports_task ON agent_reports (organization_id, task_id, created_at);
    CREATE FUNCTION check_agent_report() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      -- A report belongs to the running attempt of the same task and agent.
      IF NOT EXISTS (SELECT 1 FROM task_runs r JOIN agents a
             ON a.organization_id = r.organization_id AND a.id = r.agent_id
           WHERE r.organization_id = NEW.organization_id AND r.id = NEW.task_run_id
             AND r.task_id = NEW.task_id AND r.agent_id = NEW.agent_id
             AND r.status = 'running' AND a.status = 'active') THEN
        RAISE EXCEPTION 'report must match an active run of its task and agent' USING ERRCODE = '23514';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER agent_report_check BEFORE INSERT ON agent_reports
      FOR EACH ROW EXECUTE FUNCTION check_agent_report();
    CREATE TRIGGER agent_reports_immutable BEFORE UPDATE OR DELETE ON agent_reports
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER agent_reports_no_truncate BEFORE TRUNCATE ON agent_reports
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    REVOKE ALL ON agent_reports FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON agent_reports TO one_app;
    ALTER TABLE agent_reports ENABLE ROW LEVEL SECURITY;
    ALTER TABLE agent_reports FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON agent_reports
      USING (organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid)
      WITH CHECK (organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid);
    """)


def downgrade():
    # Refuse to drop stored reports: they are agent outputs that cannot be regenerated identically.
    op.execute("""
    ALTER TABLE agent_reports NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM agent_reports) THEN
        RAISE EXCEPTION 'agent reports would be lost';
      END IF;
    END $$;
    DROP TABLE agent_reports;
    DROP FUNCTION check_agent_report();
    """)

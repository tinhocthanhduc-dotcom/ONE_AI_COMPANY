"""Tenant tasks and task runs."""
from alembic import op
from task_states import TRANSITIONS_003

revision = "003_tasks"
down_revision = "002_auth"
branch_labels = None
depends_on = None


def upgrade():
    states = ", ".join(f"'{state}'" for state in TRANSITIONS_003)
    pairs = ", ".join(f"('{source}','{target}')"
                      for source, targets in TRANSITIONS_003.items() for target in targets)
    op.execute(f"""
    CREATE TABLE tasks (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      business_unit_id uuid, title text NOT NULL, input jsonb NOT NULL,
      state text NOT NULL DEFAULT 'draft' CHECK (state IN ({states})),
      assignee_type text NOT NULL CHECK (assignee_type IN ('user','agent')),
      assignee_id uuid, user_assignee_id uuid GENERATED ALWAYS AS (CASE WHEN assignee_type='user' THEN assignee_id END) STORED,
      CHECK (assignee_type <> 'agent' OR assignee_id IS NULL),
      created_by uuid NOT NULL, idempotency_key varchar(128) NOT NULL,
      priority integer NOT NULL DEFAULT 0, due_at timestamptz,
      version integer NOT NULL DEFAULT 1 CHECK (version > 0),
      created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id,id), UNIQUE (organization_id,idempotency_key),
      FOREIGN KEY (organization_id,business_unit_id) REFERENCES business_units(organization_id,id),
      FOREIGN KEY (organization_id,created_by) REFERENCES memberships(organization_id,user_id),
      FOREIGN KEY (organization_id,user_assignee_id) REFERENCES memberships(organization_id,user_id)
    );
    CREATE TABLE task_runs (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      task_id uuid NOT NULL, attempt integer NOT NULL CHECK (attempt > 0), worker_id uuid NOT NULL,
      status text NOT NULL CHECK (status IN ('running','done','failed','cancelled')),
      started_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz, error_code text,
      UNIQUE (organization_id,id), UNIQUE (task_id,attempt),
      FOREIGN KEY (organization_id,task_id) REFERENCES tasks(organization_id,id)
    );
    CREATE UNIQUE INDEX task_one_running ON task_runs(task_id) WHERE status='running';
    CREATE FUNCTION check_task_transition() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF NEW.state <> OLD.state AND ((OLD.state,NEW.state) NOT IN ({pairs}) OR (OLD.state='running' AND NEW.state='ready')) THEN
        RAISE EXCEPTION 'invalid task transition' USING ERRCODE = '23514';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER task_transition BEFORE UPDATE OF state ON tasks
      FOR EACH ROW EXECUTE FUNCTION check_task_transition();
    REVOKE ALL ON tasks, task_runs FROM PUBLIC, one_app;
    GRANT SELECT, INSERT, UPDATE ON tasks, task_runs TO one_app;
    """)
    for table in ("tasks", "task_runs"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        predicate = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
        op.execute(f"CREATE POLICY tenant_isolation ON {table} USING ({predicate}) WITH CHECK ({predicate})")


def downgrade():
    op.execute("DROP TABLE task_runs, tasks; DROP FUNCTION check_task_transition()")

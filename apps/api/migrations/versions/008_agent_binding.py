"""Bind agent tasks and preserve the claimed agent on each run."""
from alembic import op

revision = "008_agent_binding"
down_revision = "007_outbound"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    -- Existing active agent runs cannot be safely assigned or stopped by guessing.
    -- Abort atomically until an operator has resolved them; do not hide tenants.
    ALTER TABLE tasks NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM tasks WHERE assignee_type='agent' AND state='running') THEN
        RAISE EXCEPTION 'resolve running legacy agent tasks before migration';
      END IF;
    END $$;
    ALTER TABLE tasks FORCE ROW LEVEL SECURITY;
    ALTER TABLE tasks ADD COLUMN agent_id uuid;
    ALTER TABLE tasks ADD CONSTRAINT tasks_agent_fk FOREIGN KEY (organization_id,agent_id)
      REFERENCES agents(organization_id,id);
    -- Legacy agent tasks have no identifiable agent. Keep them unchanged but
    -- reject future writes until corrected; claim paths also explicitly skip them.
    ALTER TABLE tasks ADD CONSTRAINT tasks_agent_assignment CHECK
      ((assignee_type='agent') = (agent_id IS NOT NULL)) NOT VALID;
    CREATE FUNCTION check_task_agent_active() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF NEW.agent_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM agents
        WHERE organization_id=NEW.organization_id AND id=NEW.agent_id AND status='active') THEN
        RAISE EXCEPTION 'agent is not active in organization' USING ERRCODE='23514';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER task_agent_active BEFORE INSERT OR UPDATE OF agent_id,assignee_type ON tasks
      FOR EACH ROW EXECUTE FUNCTION check_task_agent_active();
    ALTER TABLE task_runs ADD COLUMN agent_id uuid;
    ALTER TABLE task_runs ADD CONSTRAINT task_runs_agent_fk FOREIGN KEY (organization_id,agent_id)
      REFERENCES agents(organization_id,id);
    CREATE FUNCTION check_run_agent_snapshot() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE expected uuid; assignment text;
    BEGIN
      IF TG_OP='UPDATE' THEN
        IF NEW.agent_id IS DISTINCT FROM OLD.agent_id THEN
          RAISE EXCEPTION 'run agent snapshot is immutable' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
      END IF;
      SELECT agent_id,assignee_type INTO expected,assignment FROM tasks
        WHERE organization_id=NEW.organization_id AND id=NEW.task_id FOR UPDATE;
      IF NOT FOUND OR NEW.agent_id IS DISTINCT FROM expected
         OR (assignment='agent' AND (expected IS NULL OR NOT EXISTS
            (SELECT 1 FROM agents WHERE organization_id=NEW.organization_id AND id=expected AND status='active'))) THEN
        RAISE EXCEPTION 'invalid run agent snapshot' USING ERRCODE='23514';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER run_agent_snapshot BEFORE INSERT OR UPDATE OF agent_id ON task_runs
      FOR EACH ROW EXECUTE FUNCTION check_run_agent_snapshot();
    """)


def downgrade():
    op.execute("""
    -- The migration owner must see every tenant before dropping bindings.
    ALTER TABLE tasks NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE task_runs NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM tasks WHERE agent_id IS NOT NULL)
         OR EXISTS (SELECT 1 FROM task_runs WHERE agent_id IS NOT NULL) THEN
        RAISE EXCEPTION 'cannot downgrade: agent bindings would be lost';
      END IF;
    END $$;
    ALTER TABLE tasks FORCE ROW LEVEL SECURITY;
    ALTER TABLE task_runs FORCE ROW LEVEL SECURITY;
    DROP TRIGGER task_agent_active ON tasks;
    DROP FUNCTION check_task_agent_active();
    DROP TRIGGER run_agent_snapshot ON task_runs;
    DROP FUNCTION check_run_agent_snapshot();
    ALTER TABLE task_runs DROP CONSTRAINT task_runs_agent_fk, DROP COLUMN agent_id;
    ALTER TABLE tasks DROP CONSTRAINT tasks_agent_assignment, DROP CONSTRAINT tasks_agent_fk, DROP COLUMN agent_id;
    """)

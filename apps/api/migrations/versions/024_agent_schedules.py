"""ONE-039: schedules that create agent tasks (or reminders for a person) at a set local time.

A schedule only creates internal tasks; it never sends anything out, spends money or requests an approval.
The worker finds organizations with a due schedule through a SECURITY DEFINER function, then handles each
schedule inside that organization's own RLS transaction.
"""
from alembic import op

revision = "024_agent_schedules"
down_revision = "023_ledger_ai_cost_guard"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    CREATE TABLE agent_schedules (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      kind text NOT NULL CHECK (kind IN ('agent', 'reminder')),
      agent_id uuid,
      title varchar(200) NOT NULL CHECK (length(btrim(title)) > 0),
      input jsonb NOT NULL DEFAULT '{{}}'::jsonb
        CHECK (jsonb_typeof(input) = 'object' AND octet_length(input::text) <= 8192),
      period text CHECK (period IN ('yesterday', 'last_7_days', 'previous_month', 'month_to_date')),
      cadence text NOT NULL CHECK (cadence IN ('daily', 'weekly', 'monthly')),
      weekday smallint CHECK (weekday BETWEEN 1 AND 7),
      month_day smallint CHECK (month_day BETWEEN 1 AND 28),
      hour smallint NOT NULL CHECK (hour BETWEEN 0 AND 23),
      minute smallint NOT NULL CHECK (minute BETWEEN 0 AND 59),
      status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paused', 'deleted')),
      next_run_at timestamptz,
      last_run_at timestamptz, last_task_id uuid,
      last_outcome text CHECK (last_outcome IN ('created', 'missed', 'creator_inactive', 'agent_inactive',
        'previous_open', 'budget', 'invalid_input', 'conflict')),
      created_by uuid NOT NULL,
      version integer NOT NULL DEFAULT 1 CHECK (version > 0),
      created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
      CHECK ((kind = 'agent') = (agent_id IS NOT NULL)),
      CHECK (kind = 'agent' OR (period IS NULL AND input = '{{}}'::jsonb)),
      CHECK ((cadence = 'weekly') = (weekday IS NOT NULL)),
      CHECK ((cadence = 'monthly') = (month_day IS NOT NULL)),
      CHECK ((status = 'active') = (next_run_at IS NOT NULL)),
      UNIQUE (organization_id, id),
      FOREIGN KEY (organization_id, agent_id) REFERENCES agents(organization_id, id),
      FOREIGN KEY (organization_id, created_by) REFERENCES memberships(organization_id, user_id),
      FOREIGN KEY (organization_id, last_task_id) REFERENCES tasks(organization_id, id)
    );
    CREATE INDEX agent_schedules_due ON agent_schedules (next_run_at) WHERE status = 'active';
    ALTER TABLE agent_schedules ENABLE ROW LEVEL SECURITY;
    ALTER TABLE agent_schedules FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON agent_schedules USING ({TENANT}) WITH CHECK ({TENANT});
    -- Like worker_discovery (006): lets the SECURITY DEFINER function below see every organization's schedules.
    CREATE POLICY schedule_discovery ON agent_schedules FOR SELECT TO one_owner USING (true);
    -- Deleting is a status change, so the history of what a schedule created stays.
    CREATE TRIGGER agent_schedules_no_delete BEFORE DELETE ON agent_schedules
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER agent_schedules_no_truncate BEFORE TRUNCATE ON agent_schedules
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    REVOKE ALL ON agent_schedules FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON agent_schedules TO one_app;
    -- The definition (agent, input, cadence, creator) is fixed once created; only the state moves.
    GRANT UPDATE (status, next_run_at, last_run_at, last_task_id, last_outcome, version, updated_at)
      ON agent_schedules TO one_app;

    CREATE FUNCTION schedule_due_organizations() RETURNS TABLE(organization_id uuid)
      LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT DISTINCT s.organization_id FROM public.agent_schedules s
      JOIN public.organizations o ON o.id = s.organization_id
      WHERE o.status = 'active' AND o.deleted_at IS NULL AND s.status = 'active' AND s.next_run_at <= clock_timestamp()
    $$;
    REVOKE ALL ON FUNCTION schedule_due_organizations() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION schedule_due_organizations() TO one_app;
    """)


def downgrade():
    # Refuse to drop schedules an admin configured; RLS would hide other tenants' rows from the check.
    op.execute("""
    ALTER TABLE agent_schedules NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM agent_schedules WHERE status <> 'deleted') THEN
        RAISE EXCEPTION 'agent schedules would be lost';
      END IF;
    END $$;
    DROP FUNCTION schedule_due_organizations();
    DROP TABLE agent_schedules;
    """)

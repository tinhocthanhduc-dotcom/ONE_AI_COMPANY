"""ONE-073 (ADR-0007 D2, D3, C01): "Việc" (cases) that follow a process defined in code, and their timeline.

- cases: one piece of business work with a start and an end (collect invoice X, repair ticket Y). It sits on
  one step of a process (`processes.py`) with a step deadline, a department and an assignee (agent or person).
  At most one open case per process and subject (when a subject is given). Status open -> done|cancelled,
  never back. Process, subject and creator never change. Rows are never deleted.
- case_events: append-only timeline (created, step, note, assign, reminder, escalate, exception, closed,
  cancelled, check). Notes are stored with contacts already masked by the API.
- org_member_directory(): names and roles of the current tenant's members (never e-mail), for showing assignees.
- case_due_organizations(): active organizations with an overdue open step (not yet at the owner) or a data
  check due, for the worker's case tick (same pattern as schedule_due_organizations).
"""
from alembic import op

revision = "045_cases"
down_revision = "044_postgres_source"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    CREATE TABLE cases (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      process_key varchar(40) NOT NULL CHECK (process_key ~ '^[a-z][a-z0-9_]*$'),
      process_version smallint NOT NULL CHECK (process_version >= 1),
      title varchar(200) NOT NULL CHECK (length(btrim(title)) > 0),
      status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done', 'cancelled')),
      step_key varchar(40) NOT NULL CHECK (step_key ~ '^[a-z][a-z0-9_]*$'),
      step_started_at timestamptz NOT NULL DEFAULT now(),
      step_due_at timestamptz,
      next_check_at timestamptz,
      due_at timestamptz,
      department varchar(30) NOT NULL CHECK (department ~ '^[a-z][a-z_]*$'),
      assignee_type text CHECK (assignee_type IN ('agent', 'user')),
      assignee_id uuid,
      subject_type varchar(30) NOT NULL DEFAULT 'none' CHECK (subject_type ~ '^[a-z][a-z_]*$'),
      subject_ref varchar(120) NOT NULL DEFAULT '',
      escalation smallint NOT NULL DEFAULT 0 CHECK (escalation BETWEEN 0 AND 3),
      outcome_code varchar(40) CHECK (outcome_code ~ '^[a-z][a-z0-9_]*$'),
      outcome_amount_minor bigint CHECK (outcome_amount_minor >= 0),
      created_by uuid, created_at timestamptz NOT NULL DEFAULT now(),
      updated_at timestamptz NOT NULL DEFAULT now(),
      closed_at timestamptz, closed_by uuid,
      version integer NOT NULL DEFAULT 1,
      UNIQUE (organization_id, id),
      FOREIGN KEY (organization_id, created_by) REFERENCES memberships(organization_id, user_id),
      FOREIGN KEY (organization_id, closed_by) REFERENCES memberships(organization_id, user_id),
      CHECK ((assignee_type IS NULL) = (assignee_id IS NULL)),
      CHECK ((status = 'open') = (closed_at IS NULL)),
      CHECK (status = 'open' OR (step_due_at IS NULL AND next_check_at IS NULL))
    );
    CREATE UNIQUE INDEX cases_one_open_per_subject ON cases (organization_id, process_key, subject_type, subject_ref)
      WHERE status = 'open' AND subject_ref <> '';
    CREATE INDEX cases_open_due ON cases (organization_id, step_due_at) WHERE status = 'open';
    CREATE INDEX cases_open_check ON cases (organization_id, next_check_at) WHERE status = 'open';
    CREATE INDEX cases_list ON cases (organization_id, status, updated_at DESC);
    ALTER TABLE cases ENABLE ROW LEVEL SECURITY;
    ALTER TABLE cases FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON cases USING ({TENANT}) WITH CHECK ({TENANT});
    -- Like schedule_discovery (024): lets the SECURITY DEFINER function below see every organization's open cases.
    CREATE POLICY case_discovery ON cases FOR SELECT TO one_owner USING (true);
    CREATE TRIGGER cases_no_delete BEFORE DELETE ON cases FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER cases_no_truncate BEFORE TRUNCATE ON cases FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    REVOKE ALL ON cases FROM PUBLIC, one_app;
    GRANT SELECT ON cases TO one_app;
    GRANT INSERT (id, organization_id, process_key, process_version, title, step_key, step_due_at, next_check_at, due_at,
      department, assignee_type, assignee_id, subject_type, subject_ref, created_by) ON cases TO one_app;
    GRANT UPDATE (title, status, step_key, step_started_at, step_due_at, next_check_at, due_at, department, assignee_type,
      assignee_id, escalation, outcome_code, outcome_amount_minor, updated_at, closed_at, closed_by, version)
      ON cases TO one_app;

    CREATE FUNCTION case_transition() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF OLD.status <> 'open' THEN
        RAISE EXCEPTION 'closed cases are final' USING ERRCODE = '42501';
      END IF;
      IF NEW.status IS DISTINCT FROM OLD.status AND NEW.status NOT IN ('done', 'cancelled') THEN
        RAISE EXCEPTION 'case status only moves forward' USING ERRCODE = '42501';
      END IF;
      IF NEW.version <> OLD.version + 1 THEN
        RAISE EXCEPTION 'case version must increase by one' USING ERRCODE = '42501';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER cases_transition BEFORE UPDATE ON cases FOR EACH ROW EXECUTE FUNCTION case_transition();

    CREATE TABLE case_events (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      case_id uuid NOT NULL,
      kind text NOT NULL CHECK (kind IN ('created', 'step', 'note', 'assign', 'reminder', 'escalate', 'exception',
        'closed', 'cancelled', 'check')),
      from_step varchar(40), to_step varchar(40),
      actor_type text NOT NULL CHECK (actor_type IN ('user', 'agent', 'system')),
      actor_id uuid,
      note varchar(1000) NOT NULL DEFAULT '',
      created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
      FOREIGN KEY (organization_id, case_id) REFERENCES cases(organization_id, id),
      CHECK ((actor_type = 'system') = (actor_id IS NULL))
    );
    CREATE INDEX case_events_case ON case_events (organization_id, case_id, created_at);
    ALTER TABLE case_events ENABLE ROW LEVEL SECURITY;
    ALTER TABLE case_events FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON case_events USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER case_events_no_update BEFORE UPDATE ON case_events FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER case_events_no_delete BEFORE DELETE ON case_events FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER case_events_no_truncate BEFORE TRUNCATE ON case_events
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    REVOKE ALL ON case_events FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON case_events TO one_app;

    CREATE FUNCTION case_due_organizations() RETURNS TABLE(organization_id uuid)
      LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT DISTINCT c.organization_id FROM public.cases c
      JOIN public.organizations o ON o.id = c.organization_id
      WHERE o.status = 'active' AND o.deleted_at IS NULL AND c.status = 'open'
        AND ((c.step_due_at <= clock_timestamp() AND c.escalation < 3) OR c.next_check_at <= clock_timestamp())
    $$;
    REVOKE ALL ON FUNCTION case_due_organizations() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION case_due_organizations() TO one_app;

    -- Names of the current tenant's members (no e-mail), so a case shows who it is assigned to. one_app cannot
    -- read users; this returns only people who share the organization set for the transaction.
    CREATE FUNCTION org_member_directory() RETURNS TABLE(user_id uuid, display_name text, role text, active boolean)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT m.user_id, u.display_name, m.role, (m.status = 'active' AND m.deleted_at IS NULL AND u.deleted_at IS NULL)
      FROM public.memberships m JOIN public.users u ON u.id = m.user_id
      WHERE m.organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid
    $$;
    REVOKE ALL ON FUNCTION org_member_directory() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION org_member_directory() TO one_app;
    """)


def downgrade():
    # Refuse to drop recorded work; RLS would hide other tenants' rows from the check.
    op.execute("""
    ALTER TABLE cases NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM cases) THEN
        RAISE EXCEPTION 'cases would be lost';
      END IF;
    END $$;
    DROP FUNCTION org_member_directory();
    DROP FUNCTION case_due_organizations();
    DROP TABLE case_events;
    DROP TABLE cases;
    DROP FUNCTION case_transition();
    """)

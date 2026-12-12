"""ONE-139: AI does the staff work of a department (Founder 12/12/2026: a one-person company, AI instead of staff).

- `agent_departments`: departments where the owner turned on "AI làm thay". Open cases there that nobody has go to
  the department's agent when the step is a message with a template, otherwise to the owner (calls, deliveries,
  decisions stay with a person).
- `case_drafts`: the message an agent prepared for the step a case is on, from a fixed template filled by code (no
  model). ONE sends nothing: the owner copies it, sends it by phone/Zalo, then marks it sent, which moves the case.
  The body names the customer and the amount (level R): owner only, deleted 90 days after it was decided or became
  stale. A draft is decided once (pending -> sent | skipped | stale).
- agent_staff_due_organizations(): active organizations with an enabled department or an open case that "AI làm
  thay" handed to an agent (not one an admin gave an agent by hand), for the worker's pass.
"""
from alembic import op

revision = "075_agent_staff"
down_revision = "074_app_inquiries"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
DEPARTMENTS = "'finance', 'sales', 'customer_care', 'marketing', 'operations'"


def upgrade():
    op.execute(f"""
    CREATE TABLE agent_departments (
      organization_id uuid NOT NULL REFERENCES organizations(id),
      department varchar(30) NOT NULL CHECK (department IN ({DEPARTMENTS})),
      enabled_by uuid NOT NULL,
      created_at timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY (organization_id, department)
    );
    REVOKE ALL ON agent_departments FROM PUBLIC, one_app;
    GRANT SELECT, INSERT, DELETE ON agent_departments TO one_app;
    ALTER TABLE agent_departments ENABLE ROW LEVEL SECURITY;
    ALTER TABLE agent_departments FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON agent_departments USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE POLICY agent_staff_discovery ON agent_departments FOR SELECT TO one_owner USING (true);

    CREATE TABLE case_drafts (
      id uuid PRIMARY KEY,
      organization_id uuid NOT NULL REFERENCES organizations(id),
      case_id uuid NOT NULL,
      step_key varchar(50) NOT NULL,
      step_started_at timestamptz NOT NULL,
      template_key varchar(60) NOT NULL CHECK (template_key ~ '^[a-z0-9_.]{{1,60}}$'),
      body text NOT NULL CHECK (length(body) BETWEEN 1 AND 1500),
      agent_id uuid NOT NULL,
      status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'sent', 'skipped', 'stale')),
      decided_by uuid,
      decided_at timestamptz,
      created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, id),
      UNIQUE (case_id, step_key, step_started_at),
      FOREIGN KEY (organization_id, case_id) REFERENCES cases(organization_id, id),
      FOREIGN KEY (organization_id, agent_id) REFERENCES agents(organization_id, id),
      CHECK ((status IN ('sent', 'skipped')) = (decided_by IS NOT NULL)),
      CHECK ((status = 'pending') = (decided_at IS NULL))
    );
    CREATE INDEX case_drafts_pending ON case_drafts (organization_id, created_at) WHERE status = 'pending';
    CREATE INDEX case_drafts_case ON case_drafts (organization_id, case_id);
    REVOKE ALL ON case_drafts FROM PUBLIC, one_app;
    GRANT SELECT, DELETE ON case_drafts TO one_app;
    GRANT INSERT (id, organization_id, case_id, step_key, step_started_at, template_key, body, agent_id)
      ON case_drafts TO one_app;
    GRANT UPDATE (status, decided_by, decided_at) ON case_drafts TO one_app;
    ALTER TABLE case_drafts ENABLE ROW LEVEL SECURITY;
    ALTER TABLE case_drafts FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON case_drafts USING ({TENANT}) WITH CHECK ({TENANT});

    -- A draft is decided once; only a decided or stale draft may be deleted (retention).
    CREATE FUNCTION case_drafts_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_OP = 'UPDATE' THEN
        IF OLD.status <> 'pending' OR NEW.status = 'pending' THEN
          RAISE EXCEPTION 'case draft already decided';
        END IF;
        RETURN NEW;
      END IF;
      IF OLD.status = 'pending' THEN
        RAISE EXCEPTION 'pending case draft cannot be deleted';
      END IF;
      RETURN OLD;
    END $$;
    CREATE TRIGGER case_drafts_once BEFORE UPDATE OR DELETE ON case_drafts
      FOR EACH ROW EXECUTE FUNCTION case_drafts_guard();

    CREATE POLICY agent_staff_discovery ON case_events FOR SELECT TO one_owner USING (true);
    CREATE FUNCTION agent_staff_due_organizations() RETURNS TABLE(organization_id uuid)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT o.id FROM public.organizations o
      WHERE o.status = 'active' AND o.deleted_at IS NULL
        AND (EXISTS (SELECT 1 FROM public.agent_departments a WHERE a.organization_id = o.id)
          OR EXISTS (SELECT 1 FROM public.cases c WHERE c.organization_id = o.id AND c.status = 'open'
            AND c.assignee_type = 'agent' AND EXISTS (SELECT 1 FROM public.case_events e
              WHERE e.case_id = c.id AND e.kind = 'assign' AND e.actor_type = 'system'
                AND e.note = 'AI làm thay: AI soạn tin, chủ gửi')))
    $$;
    REVOKE ALL ON FUNCTION agent_staff_due_organizations() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION agent_staff_due_organizations() TO one_app;
    """)


def downgrade():
    op.execute("""
    ALTER TABLE agent_departments NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE case_drafts NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM agent_departments) OR EXISTS (SELECT 1 FROM case_drafts) THEN
        RAISE EXCEPTION 'AI departments or case drafts would be lost';
      END IF;
    END $$;
    DROP FUNCTION agent_staff_due_organizations();
    DROP POLICY agent_staff_discovery ON case_events;
    DROP TABLE case_drafts;
    DROP FUNCTION case_drafts_guard();
    DROP TABLE agent_departments;
    """)

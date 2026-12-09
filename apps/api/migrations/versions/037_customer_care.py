"""ONE-054: Customer Care agent (12th), support inbox and owner-approved answer templates (ADR-0006 D7).

- agent_reports may hold `customer_care` reports.
- support_tickets: customer questions and complaints recorded by staff (any channel). The message is
  stored with e-mail addresses and phone numbers already masked by the API; the customer's name or
  nickname (`customer_label`) is level R and never reaches a model. Status open -> answered -> closed
  (or open -> closed), never back; received time and message never change; rows are never deleted.
- support_templates: answers the owner approved in advance (opening hours, address, return policy…).
  The agent may quote them verbatim; it never invents such facts. Retired templates stay for history.
"""
from alembic import op

revision = "037_customer_care"
down_revision = "036_bulk_email"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
KINDS_OLD = ("'research','ceo_plan','finance','audit','sales','marketing','operations','strategy','product',"
             "'engineering'")


def upgrade():
    op.execute(f"""
    ALTER TABLE agent_reports DROP CONSTRAINT agent_reports_kind_check;
    ALTER TABLE agent_reports ADD CONSTRAINT agent_reports_kind_check CHECK (kind IN ({KINDS_OLD}, 'customer_care'));

    CREATE TABLE support_tickets (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      channel text NOT NULL CHECK (channel IN ('zalo', 'facebook', 'email', 'phone', 'in_person', 'website', 'other')),
      customer_label varchar(100) NOT NULL DEFAULT '',
      message varchar(2000) NOT NULL CHECK (length(btrim(message)) > 0),
      received_at timestamptz NOT NULL,
      category text CHECK (category IN ('price', 'order', 'technical', 'complaint', 'warranty', 'other')),
      priority text CHECK (priority IN ('high', 'normal', 'low')),
      due_at timestamptz,
      status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'answered', 'closed')),
      reply varchar(2000),
      answered_at timestamptz, answered_by uuid,
      closed_at timestamptz, closed_by uuid,
      created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, id),
      FOREIGN KEY (organization_id, created_by) REFERENCES memberships(organization_id, user_id),
      FOREIGN KEY (organization_id, answered_by) REFERENCES memberships(organization_id, user_id),
      FOREIGN KEY (organization_id, closed_by) REFERENCES memberships(organization_id, user_id),
      CHECK ((answered_at IS NULL) = (answered_by IS NULL)),
      CHECK ((closed_at IS NULL) = (closed_by IS NULL)),
      CHECK (status <> 'answered' OR answered_at IS NOT NULL),
      CHECK ((status = 'closed') = (closed_at IS NOT NULL)),
      CHECK (status <> 'open' OR answered_at IS NULL)
    );
    CREATE INDEX support_tickets_open ON support_tickets (organization_id, status, received_at);
    ALTER TABLE support_tickets ENABLE ROW LEVEL SECURITY;
    ALTER TABLE support_tickets FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON support_tickets USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER support_tickets_no_delete BEFORE DELETE ON support_tickets
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER support_tickets_no_truncate BEFORE TRUNCATE ON support_tickets
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    REVOKE ALL ON support_tickets FROM PUBLIC, one_app;
    GRANT SELECT ON support_tickets TO one_app;
    GRANT INSERT (id, organization_id, channel, customer_label, message, received_at, category, priority, due_at,
      created_by) ON support_tickets TO one_app;
    GRANT UPDATE (category, priority, due_at, status, reply, answered_at, answered_by, closed_at, closed_by)
      ON support_tickets TO one_app;

    CREATE FUNCTION support_ticket_transition() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF OLD.status = 'closed' THEN
        RAISE EXCEPTION 'closed tickets are final' USING ERRCODE = '42501';
      END IF;
      IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
           (OLD.status = 'open' AND NEW.status IN ('answered', 'closed'))
        OR (OLD.status = 'answered' AND NEW.status = 'closed')) THEN
        RAISE EXCEPTION 'ticket status only moves forward' USING ERRCODE = '42501';
      END IF;
      IF OLD.answered_at IS NOT NULL AND (NEW.answered_at IS DISTINCT FROM OLD.answered_at
         OR NEW.answered_by IS DISTINCT FROM OLD.answered_by OR NEW.reply IS DISTINCT FROM OLD.reply) THEN
        RAISE EXCEPTION 'the first answer is kept as recorded' USING ERRCODE = '42501';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER support_tickets_transition BEFORE UPDATE ON support_tickets
      FOR EACH ROW EXECUTE FUNCTION support_ticket_transition();

    CREATE TABLE support_templates (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      topic varchar(80) NOT NULL CHECK (length(btrim(topic)) > 0),
      question varchar(300) NOT NULL CHECK (length(btrim(question)) > 0),
      answer varchar(1500) NOT NULL CHECK (length(btrim(answer)) > 0),
      status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'retired')),
      approved_by uuid NOT NULL, approved_at timestamptz NOT NULL DEFAULT now(),
      retired_at timestamptz, retired_by uuid,
      UNIQUE (organization_id, id),
      FOREIGN KEY (organization_id, approved_by) REFERENCES memberships(organization_id, user_id),
      FOREIGN KEY (organization_id, retired_by) REFERENCES memberships(organization_id, user_id),
      CHECK ((status = 'retired') = (retired_at IS NOT NULL)),
      CHECK ((retired_at IS NULL) = (retired_by IS NULL))
    );
    ALTER TABLE support_templates ENABLE ROW LEVEL SECURITY;
    ALTER TABLE support_templates FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON support_templates USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER support_templates_no_delete BEFORE DELETE ON support_templates
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER support_templates_no_truncate BEFORE TRUNCATE ON support_templates
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    REVOKE ALL ON support_templates FROM PUBLIC, one_app;
    GRANT SELECT ON support_templates TO one_app;
    GRANT INSERT (id, organization_id, topic, question, answer, approved_by) ON support_templates TO one_app;
    -- A template's text never changes: retire it and approve a new one.
    GRANT UPDATE (status, retired_at, retired_by) ON support_templates TO one_app;
    CREATE FUNCTION support_template_transition() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF OLD.status = 'retired' THEN
        RAISE EXCEPTION 'retired templates are final' USING ERRCODE = '42501';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER support_templates_transition BEFORE UPDATE ON support_templates
      FOR EACH ROW EXECUTE FUNCTION support_template_transition();
    """)


def downgrade():
    op.execute(f"""
    ALTER TABLE agent_reports NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE support_tickets NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE support_templates NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM agent_reports WHERE kind = 'customer_care') OR EXISTS (SELECT 1 FROM support_tickets)
         OR EXISTS (SELECT 1 FROM support_templates) THEN
        RAISE EXCEPTION 'customer care records would be lost';
      END IF;
    END $$;
    ALTER TABLE agent_reports FORCE ROW LEVEL SECURITY;
    ALTER TABLE agent_reports DROP CONSTRAINT agent_reports_kind_check;
    ALTER TABLE agent_reports ADD CONSTRAINT agent_reports_kind_check CHECK (kind IN ({KINDS_OLD}));
    DROP TABLE support_templates;
    DROP FUNCTION support_template_transition();
    DROP TABLE support_tickets;
    DROP FUNCTION support_ticket_transition();
    """)

"""ONE's own lead funnel (ONE-057 PR1, ADR-0006 D9 wave 5, ADR-0004 D1).

`one_leads`: businesses that might buy ONE, from the public contact form or entered by staff. Only the
ONE organization (ONE_HOUSE_ORG_ID) uses it; the API answers 404 elsewhere. The contact address is
level R: admin+ only, never sent to a model. The stage only moves forward (new -> contacted -> qualified
-> proposal -> won), `lost` from any open stage, won and lost are final. No DELETE: a lead keeps its
history (who, when, why lost). Nothing here sends anything.
"""
from alembic import op

revision = "039_one_leads"
down_revision = "038_google_reviews"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
STAGES = "'new', 'contacted', 'qualified', 'proposal', 'won', 'lost'"


def upgrade():
    op.execute(f"""
    CREATE TABLE one_leads (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      business_name varchar(200) NOT NULL CHECK (length(btrim(business_name)) > 0),
      contact_name varchar(100) NOT NULL DEFAULT '',
      contact_channel text NOT NULL CHECK (contact_channel IN ('email', 'phone')),
      contact varchar(254) NOT NULL CHECK (length(contact) > 0),
      source text NOT NULL CHECK (source IN ('website_form', 'referral', 'event', 'inbound_call', 'outbound_research', 'other')),
      industry varchar(100) NOT NULL DEFAULT '',
      -- What the business asked for; e-mail addresses and phone numbers are masked before storing.
      need varchar(1000) NOT NULL DEFAULT '',
      marketing_opt_in boolean NOT NULL DEFAULT false,
      stage text NOT NULL DEFAULT 'new' CHECK (stage IN ({STAGES})),
      stage_at timestamptz NOT NULL DEFAULT now(),
      lost_reason varchar(300) CHECK (lost_reason IS NULL OR length(btrim(lost_reason)) > 0),
      next_action_on date,
      note varchar(1000) NOT NULL DEFAULT '',
      ledger_customer_id uuid,
      consent_id uuid,
      received_at timestamptz NOT NULL DEFAULT now(),
      created_by uuid,
      updated_by uuid,
      UNIQUE (organization_id, id),
      CHECK ((stage = 'lost') = (lost_reason IS NOT NULL)),
      CHECK (ledger_customer_id IS NULL OR stage = 'won'),
      CHECK (created_by IS NOT NULL OR source = 'website_form'),
      FOREIGN KEY (organization_id, created_by) REFERENCES memberships(organization_id, user_id),
      FOREIGN KEY (organization_id, updated_by) REFERENCES memberships(organization_id, user_id),
      FOREIGN KEY (organization_id, ledger_customer_id) REFERENCES ledger_customers(organization_id, id),
      FOREIGN KEY (organization_id, consent_id) REFERENCES contact_consents(organization_id, id)
    );
    CREATE INDEX one_leads_stage ON one_leads (organization_id, stage, received_at DESC);
    ALTER TABLE one_leads ENABLE ROW LEVEL SECURITY;
    ALTER TABLE one_leads FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON one_leads USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER one_leads_no_delete BEFORE DELETE ON one_leads FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER one_leads_no_truncate BEFORE TRUNCATE ON one_leads FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    REVOKE ALL ON one_leads FROM PUBLIC, one_app;
    GRANT SELECT ON one_leads TO one_app;
    -- A new lead always starts at 'new' (no stage column on INSERT).
    GRANT INSERT (id, organization_id, business_name, contact_name, contact_channel, contact, source, industry, need,
      marketing_opt_in, next_action_on, note, received_at, created_by) ON one_leads TO one_app;
    GRANT UPDATE (stage, stage_at, lost_reason, next_action_on, note, ledger_customer_id, consent_id, updated_by)
      ON one_leads TO one_app;

    CREATE FUNCTION one_lead_transition() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
    DECLARE
      ranks constant text[] := ARRAY['new', 'contacted', 'qualified', 'proposal', 'won'];
    BEGIN
      IF OLD.stage IN ('won', 'lost') AND NEW.stage IS DISTINCT FROM OLD.stage THEN
        RAISE EXCEPTION 'lead stage is final' USING ERRCODE = '42501';
      END IF;
      IF NEW.stage IS DISTINCT FROM OLD.stage AND NEW.stage <> 'lost'
         AND array_position(ranks, NEW.stage) <= array_position(ranks, OLD.stage) THEN
        RAISE EXCEPTION 'lead stage only moves forward' USING ERRCODE = '42501';
      END IF;
      IF OLD.ledger_customer_id IS NOT NULL AND NEW.ledger_customer_id IS DISTINCT FROM OLD.ledger_customer_id THEN
        RAISE EXCEPTION 'customer link is final' USING ERRCODE = '42501';
      END IF;
      IF OLD.consent_id IS NOT NULL AND NEW.consent_id IS DISTINCT FROM OLD.consent_id THEN
        RAISE EXCEPTION 'consent link is final' USING ERRCODE = '42501';
      END IF;
      IF OLD.lost_reason IS NOT NULL AND NEW.lost_reason IS DISTINCT FROM OLD.lost_reason THEN
        RAISE EXCEPTION 'lost reason is final' USING ERRCODE = '42501';
      END IF;
      IF NEW.stage IS DISTINCT FROM OLD.stage THEN
        NEW.stage_at := now();
      ELSE
        NEW.stage_at := OLD.stage_at;
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER one_leads_transition BEFORE UPDATE ON one_leads FOR EACH ROW EXECUTE FUNCTION one_lead_transition();
    """)


def downgrade():
    op.execute("""
    ALTER TABLE one_leads NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM one_leads) THEN
        RAISE EXCEPTION 'leads would be lost';
      END IF;
    END $$;
    DROP TABLE one_leads;
    DROP FUNCTION one_lead_transition();
    """)

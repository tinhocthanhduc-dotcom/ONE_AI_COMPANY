"""ONE-126: the first Messenger message of a new customer becomes an inquiry (DATA-CONTRACT §95).

A person who writes to the business's Facebook Page for the first time must reach the five-minute answering case
without anybody typing it again (Founder 12/12/2026). The worker looks at the conversations the Messenger source
synced (biz_conversations, 043) and records each conversation it never saw before as an inquiry.

- messenger_seen: per organization, every Messenger conversation the worker has looked at, by a hash of the
  source and conversation id (never Facebook's ids), with the inquiry it opened, if any. The first pass of an
  organization records the conversations already there without opening anything (baseline);
- messenger_intake_status: when the intake started (baseline) and how many inquiries it opened in the current hour;
- messenger_intake_organizations(): organizations with a live Messenger source, for the worker's pass;
- inquiries.phone / tax_code may be filled in later by staff (a Messenger customer often leaves no number), never
  once the first order was matched (the match used them).
"""
from alembic import op

revision = "073_messenger_inquiries"
down_revision = "072_promote_app_source"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    CREATE TABLE messenger_intake_status (
      organization_id uuid PRIMARY KEY REFERENCES organizations(id),
      started_at timestamptz NOT NULL, checked_at timestamptz NOT NULL,
      total_created integer NOT NULL DEFAULT 0 CHECK (total_created >= 0),
      hour_start timestamptz, hour_created integer NOT NULL DEFAULT 0 CHECK (hour_created >= 0)
    );
    REVOKE ALL ON messenger_intake_status FROM PUBLIC;
    GRANT SELECT, INSERT, UPDATE ON messenger_intake_status TO one_app;
    ALTER TABLE messenger_intake_status ENABLE ROW LEVEL SECURITY;
    ALTER TABLE messenger_intake_status FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON messenger_intake_status USING ({TENANT}) WITH CHECK ({TENANT});

    CREATE TABLE messenger_seen (
      organization_id uuid NOT NULL REFERENCES organizations(id),
      ref varchar(43) NOT NULL CHECK (ref ~ '^fb:[0-9a-f]{{40}}$'),
      seen_at timestamptz NOT NULL DEFAULT now(),
      inquiry_id uuid,
      PRIMARY KEY (organization_id, ref),
      FOREIGN KEY (organization_id, inquiry_id) REFERENCES inquiries(organization_id, id)
    );
    REVOKE ALL ON messenger_seen FROM PUBLIC;
    GRANT SELECT, INSERT ON messenger_seen TO one_app;
    ALTER TABLE messenger_seen ENABLE ROW LEVEL SECURITY;
    ALTER TABLE messenger_seen FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON messenger_seen USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER messenger_seen_no_update BEFORE UPDATE OR DELETE ON messenger_seen
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

    -- Runs as one_owner; policy sync_discovery (019) lets it read every source.
    CREATE FUNCTION messenger_intake_organizations() RETURNS TABLE(organization_id uuid)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT DISTINCT o.id FROM public.organizations o
      JOIN public.data_sources s ON s.organization_id = o.id
      WHERE o.status = 'active' AND o.deleted_at IS NULL AND s.kind = 'facebook_messenger' AND s.status = 'active'
    $$;
    REVOKE ALL ON FUNCTION messenger_intake_organizations() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION messenger_intake_organizations() TO one_app;

    GRANT UPDATE (phone, tax_code) ON inquiries TO one_app;
    CREATE FUNCTION inquiry_contact_guard() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
    BEGIN
      IF (NEW.phone, NEW.tax_code) IS DISTINCT FROM (OLD.phone, OLD.tax_code) AND OLD.matched_at IS NOT NULL THEN
        RAISE EXCEPTION 'contact is final once the first order is matched' USING ERRCODE = '42501';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER inquiries_contact_guard BEFORE UPDATE ON inquiries FOR EACH ROW EXECUTE FUNCTION inquiry_contact_guard();
    """)


def downgrade():
    op.execute("""
    DROP TRIGGER inquiries_contact_guard ON inquiries;
    DROP FUNCTION inquiry_contact_guard();
    REVOKE UPDATE (phone, tax_code) ON inquiries FROM one_app;
    DROP FUNCTION messenger_intake_organizations();
    DROP TABLE messenger_seen;
    DROP TABLE messenger_intake_status;
    """)

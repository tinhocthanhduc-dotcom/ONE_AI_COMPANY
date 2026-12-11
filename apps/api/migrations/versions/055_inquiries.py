"""ONE-098: inquiries ("khách hỏi") of every organization, with their source (DATA-CONTRACT §78).

Positioning chosen by the owner on 11/12/2026: ONE is an outsourced sales department paid per new customer, so
each business records every person who asks (phone call, Zalo, Facebook, website, walk-in, referral...) with the
channel it came from. Each inquiry opens a case "Trả lời khách hỏi" that must be answered within five minutes in
working hours. The phone number and tax code are level R: admin+ and the person the case is assigned to only,
never sent to a model, never in audit metadata. The stage only moves forward; won and lost are final. No DELETE.
"""
from alembic import op

revision = "055_inquiries"
down_revision = "054_contracts"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
SOURCES = ("'phone_call', 'zalo', 'facebook', 'website', 'google_maps', 'google_ads', 'walk_in', 'referral', "
           "'field_visit', 'other'")
STAGES = "'new', 'replied', 'quoted', 'won', 'lost'"


def upgrade():
    op.execute(f"""
    CREATE TABLE inquiries (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      name varchar(200) NOT NULL CHECK (btrim(name) <> ''),
      phone varchar(15) CHECK (phone IS NULL OR phone ~ '^0[0-9]{{9,10}}$'),
      tax_code varchar(14) CHECK (tax_code IS NULL OR tax_code ~ '^[0-9]{{10}}(-[0-9]{{3}})?$'),
      source varchar(20) NOT NULL CHECK (source IN ({SOURCES})),
      source_detail varchar(100) NOT NULL DEFAULT '',
      -- What the person asked for; e-mail addresses and phone numbers are masked before storing.
      need varchar(1000) NOT NULL DEFAULT '',
      stage varchar(10) NOT NULL DEFAULT 'new' CHECK (stage IN ({STAGES})),
      stage_at timestamptz NOT NULL DEFAULT now(),
      first_reply_at timestamptz,
      lost_reason varchar(300) CHECK (lost_reason IS NULL OR btrim(lost_reason) <> ''),
      received_at timestamptz NOT NULL DEFAULT now(),
      created_by uuid NOT NULL, updated_by uuid,
      updated_at timestamptz NOT NULL DEFAULT now(),
      version integer NOT NULL DEFAULT 1,
      UNIQUE (organization_id, id),
      CHECK ((stage = 'lost') = (lost_reason IS NOT NULL)),
      CHECK ((stage = 'new') = (first_reply_at IS NULL)),
      FOREIGN KEY (organization_id, created_by) REFERENCES memberships(organization_id, user_id),
      FOREIGN KEY (organization_id, updated_by) REFERENCES memberships(organization_id, user_id)
    );
    CREATE INDEX inquiries_received ON inquiries (organization_id, received_at DESC);
    CREATE INDEX inquiries_phone ON inquiries (organization_id, phone) WHERE phone IS NOT NULL;
    ALTER TABLE inquiries ENABLE ROW LEVEL SECURITY;
    ALTER TABLE inquiries FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON inquiries USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER inquiries_no_delete BEFORE DELETE ON inquiries FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER inquiries_no_truncate BEFORE TRUNCATE ON inquiries FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER inquiries_version BEFORE UPDATE ON inquiries FOR EACH ROW EXECUTE FUNCTION versioned_row();
    REVOKE ALL ON inquiries FROM PUBLIC, one_app;
    GRANT SELECT ON inquiries TO one_app;
    -- A new inquiry always starts at 'new' (no stage column on INSERT).
    GRANT INSERT (id, organization_id, name, phone, tax_code, source, source_detail, need, received_at, created_by)
      ON inquiries TO one_app;
    GRANT UPDATE (stage, stage_at, first_reply_at, lost_reason, updated_by, updated_at, version) ON inquiries TO one_app;

    CREATE FUNCTION inquiry_transition() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
    DECLARE
      ranks constant text[] := ARRAY['new', 'replied', 'quoted', 'won'];
    BEGIN
      IF OLD.stage IN ('won', 'lost') AND NEW.stage IS DISTINCT FROM OLD.stage THEN
        RAISE EXCEPTION 'inquiry stage is final' USING ERRCODE = '42501';
      END IF;
      IF NEW.stage IS DISTINCT FROM OLD.stage AND NEW.stage <> 'lost'
         AND array_position(ranks, NEW.stage) <= array_position(ranks, OLD.stage) THEN
        RAISE EXCEPTION 'inquiry stage only moves forward' USING ERRCODE = '42501';
      END IF;
      IF OLD.first_reply_at IS NOT NULL AND NEW.first_reply_at IS DISTINCT FROM OLD.first_reply_at THEN
        RAISE EXCEPTION 'first reply is final' USING ERRCODE = '42501';
      END IF;
      IF NEW.stage IS DISTINCT FROM OLD.stage THEN
        NEW.stage_at := now();
      ELSE
        NEW.stage_at := OLD.stage_at;
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER inquiries_transition BEFORE UPDATE ON inquiries FOR EACH ROW EXECUTE FUNCTION inquiry_transition();
    """)


def downgrade():
    op.execute("""
    ALTER TABLE inquiries NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM inquiries) THEN
        RAISE EXCEPTION 'inquiries would be lost';
      END IF;
    END $$;
    DROP TABLE inquiries;
    DROP FUNCTION inquiry_transition();
    """)

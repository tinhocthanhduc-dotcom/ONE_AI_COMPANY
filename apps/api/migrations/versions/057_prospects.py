"""ONE-100: businesses around the shop to call or visit (DATA-CONTRACT §80).

`prospects`: businesses the owner pastes in (newly registered companies, a Google Maps list, a directory), with
district for visit rounds. Each gets one case "Gọi/ghé doanh nghiệp" at a time, a few a day; an interested business
becomes an inquiry (§78, source new_business / google_maps / field_visit) and enters the five-minute funnel. The
phone and tax code are level R (admin+ and the assignee only), never sent to a model. One row per phone and per tax
code; rows are never deleted. Also adds the inquiry source `new_business`.
"""
from alembic import op

revision = "057_prospects"
down_revision = "056_first_orders"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
OLD_SOURCES = ("'phone_call', 'zalo', 'facebook', 'website', 'google_maps', 'google_ads', 'walk_in', 'referral', "
               "'field_visit', 'other'")


def upgrade():
    op.execute(f"""
    ALTER TABLE inquiries DROP CONSTRAINT inquiries_source_check;
    ALTER TABLE inquiries ADD CONSTRAINT inquiries_source_check CHECK (source IN ({OLD_SOURCES}, 'new_business'));

    CREATE TABLE prospects (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      name varchar(200) NOT NULL CHECK (btrim(name) <> ''),
      phone varchar(15) CHECK (phone IS NULL OR phone ~ '^0[0-9]{{9,10}}$'),
      tax_code varchar(14) CHECK (tax_code IS NULL OR tax_code ~ '^[0-9]{{10}}(-[0-9]{{3}})?$'),
      address varchar(300) NOT NULL DEFAULT '',
      district varchar(100) NOT NULL DEFAULT '',
      industry varchar(100) NOT NULL DEFAULT '',
      list_kind varchar(20) NOT NULL CHECK (list_kind IN ('new_business', 'google_maps', 'other')),
      list_name varchar(100) NOT NULL DEFAULT '',
      registered_on date,
      status varchar(20) NOT NULL DEFAULT 'new'
        CHECK (status IN ('new', 'contacting', 'interested', 'not_interested', 'unreachable', 'customer')),
      status_at timestamptz NOT NULL DEFAULT now(),
      status_note varchar(300) NOT NULL DEFAULT '',
      inquiry_id uuid,
      created_by uuid NOT NULL, updated_by uuid,
      created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
      version integer NOT NULL DEFAULT 1,
      UNIQUE (organization_id, id),
      CHECK (phone IS NOT NULL OR tax_code IS NOT NULL OR btrim(address) <> ''),
      CHECK ((status = 'interested') = (inquiry_id IS NOT NULL)),
      FOREIGN KEY (organization_id, inquiry_id) REFERENCES inquiries(organization_id, id),
      FOREIGN KEY (organization_id, created_by) REFERENCES memberships(organization_id, user_id),
      FOREIGN KEY (organization_id, updated_by) REFERENCES memberships(organization_id, user_id)
    );
    CREATE UNIQUE INDEX prospects_phone ON prospects (organization_id, phone) WHERE phone IS NOT NULL;
    CREATE UNIQUE INDEX prospects_tax_code ON prospects (organization_id, tax_code) WHERE tax_code IS NOT NULL;
    CREATE INDEX prospects_queue ON prospects (organization_id, status, district, registered_on DESC);
    ALTER TABLE prospects ENABLE ROW LEVEL SECURITY;
    ALTER TABLE prospects FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON prospects USING ({TENANT}) WITH CHECK ({TENANT});
    -- Review #224 H1: the discovery function (SECURITY DEFINER, owner one_owner) runs without a tenant.
    CREATE POLICY prospect_discovery ON prospects FOR SELECT TO one_owner USING (true);
    CREATE TRIGGER prospects_no_delete BEFORE DELETE ON prospects FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER prospects_no_truncate BEFORE TRUNCATE ON prospects FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER prospects_version BEFORE UPDATE ON prospects FOR EACH ROW EXECUTE FUNCTION versioned_row();
    REVOKE ALL ON prospects FROM PUBLIC, one_app;
    GRANT SELECT ON prospects TO one_app;
    GRANT INSERT (id, organization_id, name, phone, tax_code, address, district, industry, list_kind, list_name,
      registered_on, status, created_by) ON prospects TO one_app;
    GRANT UPDATE (status, status_at, status_note, inquiry_id, updated_by, updated_at, version) ON prospects TO one_app;

    CREATE FUNCTION prospect_transition() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
    BEGIN
      IF OLD.status IN ('interested', 'not_interested', 'customer') AND NEW.status IS DISTINCT FROM OLD.status THEN
        RAISE EXCEPTION 'prospect status is final' USING ERRCODE = '42501';
      END IF;
      IF OLD.inquiry_id IS NOT NULL AND NEW.inquiry_id IS DISTINCT FROM OLD.inquiry_id THEN
        RAISE EXCEPTION 'inquiry link is final' USING ERRCODE = '42501';
      END IF;
      IF NEW.status IS DISTINCT FROM OLD.status THEN
        NEW.status_at := now();
      ELSE
        NEW.status_at := OLD.status_at;
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER prospects_transition BEFORE UPDATE ON prospects FOR EACH ROW EXECUTE FUNCTION prospect_transition();

    -- Organizations with businesses waiting to be called, for the worker (reads no names or numbers).
    CREATE FUNCTION prospect_due_organizations() RETURNS TABLE(organization_id uuid)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT DISTINCT o.id FROM public.organizations o JOIN public.prospects p ON p.organization_id = o.id
      WHERE o.status = 'active' AND o.deleted_at IS NULL AND p.status = 'new'
    $$;
    REVOKE ALL ON FUNCTION prospect_due_organizations() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION prospect_due_organizations() TO one_app;
    """)


def downgrade():
    op.execute(f"""
    ALTER TABLE prospects NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE inquiries NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM prospects) OR EXISTS (SELECT 1 FROM inquiries WHERE source = 'new_business') THEN
        RAISE EXCEPTION 'prospects would be lost';
      END IF;
    END $$;
    DROP FUNCTION prospect_due_organizations();
    DROP TABLE prospects;
    DROP FUNCTION prospect_transition();
    ALTER TABLE inquiries DROP CONSTRAINT inquiries_source_check;
    ALTER TABLE inquiries ADD CONSTRAINT inquiries_source_check CHECK (source IN ({OLD_SOURCES}));
    ALTER TABLE inquiries FORCE ROW LEVEL SECURITY;
    """)

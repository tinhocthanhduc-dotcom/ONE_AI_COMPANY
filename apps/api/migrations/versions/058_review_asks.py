"""ONE-101: ask customers for a review and a referral after an order (DATA-CONTRACT §81).

- `review_asks`: one row per order the worker picked (a few a day, a customer at most once per cool-down). It keeps
  copied values (customer code, masked name, order date and total) because synced rows may later disappear, the
  inquiry the customer came through (its phone is what the assignee calls), and the result recorded by the assignee:
  asked (with "left a review" yes/no and an optional referral), declined or unreachable. A referral becomes an inquiry
  (§78, source `referral`) and is linked here once. Rows are never deleted; the result is written once.
- `review_settings`: the organization's review link (Google Maps) shown on the case for staff to send by hand.
Nothing is sent by ONE: the person asks the customer.
"""
from alembic import op

revision = "058_review_asks"
down_revision = "057_prospects"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    CREATE TABLE review_asks (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      customer_id uuid NOT NULL,
      customer_code varchar(100) NOT NULL DEFAULT '',
      customer_name varchar(300) NOT NULL DEFAULT '',
      order_id uuid NOT NULL,
      order_at timestamptz NOT NULL,
      order_minor bigint NOT NULL CHECK (order_minor >= 0),
      first_order boolean NOT NULL,
      inquiry_id uuid,
      result varchar(20) NOT NULL DEFAULT 'pending'
        CHECK (result IN ('pending', 'asked', 'declined', 'unreachable', 'not_needed')),
      reviewed boolean NOT NULL DEFAULT false,
      result_note varchar(300) NOT NULL DEFAULT '',
      result_at timestamptz,
      referral_inquiry_id uuid,
      created_at timestamptz NOT NULL DEFAULT now(),
      updated_by uuid, updated_at timestamptz NOT NULL DEFAULT now(),
      version integer NOT NULL DEFAULT 1,
      UNIQUE (organization_id, id),
      UNIQUE (organization_id, order_id),
      CHECK ((result = 'pending') = (result_at IS NULL)),
      CHECK (result = 'asked' OR (NOT reviewed AND referral_inquiry_id IS NULL)),
      FOREIGN KEY (organization_id, inquiry_id) REFERENCES inquiries(organization_id, id),
      FOREIGN KEY (organization_id, referral_inquiry_id) REFERENCES inquiries(organization_id, id),
      FOREIGN KEY (organization_id, updated_by) REFERENCES memberships(organization_id, user_id)
    );
    CREATE INDEX review_asks_customer ON review_asks (organization_id, customer_id, created_at DESC);
    CREATE INDEX review_asks_created ON review_asks (organization_id, created_at);
    ALTER TABLE review_asks ENABLE ROW LEVEL SECURITY;
    ALTER TABLE review_asks FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON review_asks USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER review_asks_no_delete BEFORE DELETE ON review_asks FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER review_asks_no_truncate BEFORE TRUNCATE ON review_asks
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER review_asks_version BEFORE UPDATE ON review_asks FOR EACH ROW EXECUTE FUNCTION versioned_row();
    REVOKE ALL ON review_asks FROM PUBLIC, one_app;
    GRANT SELECT ON review_asks TO one_app;
    GRANT INSERT (id, organization_id, customer_id, customer_code, customer_name, order_id, order_at, order_minor,
      first_order, inquiry_id) ON review_asks TO one_app;
    GRANT UPDATE (result, reviewed, result_note, result_at, referral_inquiry_id, updated_by, updated_at, version)
      ON review_asks TO one_app;

    CREATE FUNCTION review_ask_once() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
    BEGIN
      IF OLD.result <> 'pending' AND (NEW.result, NEW.reviewed, NEW.result_note, NEW.result_at, NEW.referral_inquiry_id)
          IS DISTINCT FROM (OLD.result, OLD.reviewed, OLD.result_note, OLD.result_at, OLD.referral_inquiry_id) THEN
        RAISE EXCEPTION 'review ask result is final' USING ERRCODE = '42501';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER review_asks_once BEFORE UPDATE ON review_asks FOR EACH ROW EXECUTE FUNCTION review_ask_once();

    CREATE TABLE review_settings (
      organization_id uuid PRIMARY KEY REFERENCES organizations(id),
      review_url varchar(300) NOT NULL DEFAULT '' CHECK (review_url = '' OR review_url ~ '^https://'),
      updated_by uuid NOT NULL, updated_at timestamptz NOT NULL DEFAULT now(),
      version integer NOT NULL DEFAULT 1,
      FOREIGN KEY (organization_id, updated_by) REFERENCES memberships(organization_id, user_id)
    );
    ALTER TABLE review_settings ENABLE ROW LEVEL SECURITY;
    ALTER TABLE review_settings FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON review_settings USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER review_settings_no_delete BEFORE DELETE ON review_settings
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER review_settings_no_truncate BEFORE TRUNCATE ON review_settings
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER review_settings_version BEFORE UPDATE ON review_settings
      FOR EACH ROW EXECUTE FUNCTION versioned_row();
    REVOKE ALL ON review_settings FROM PUBLIC, one_app;
    GRANT SELECT, INSERT (organization_id, review_url, updated_by) ON review_settings TO one_app;
    GRANT UPDATE (review_url, updated_by, updated_at, version) ON review_settings TO one_app;
    """)


def downgrade():
    op.execute("""
    ALTER TABLE review_asks NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE review_settings NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM review_asks) OR EXISTS (SELECT 1 FROM review_settings) THEN
        RAISE EXCEPTION 'review asks would be lost';
      END IF;
    END $$;
    DROP TABLE review_settings;
    DROP TABLE review_asks;
    DROP FUNCTION review_ask_once();
    """)

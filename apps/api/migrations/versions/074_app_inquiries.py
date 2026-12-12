"""ONE-127: a department app sends the new inquiries of the channels it runs (DATA-CONTRACT §96, Founder 12/12/2026).

The marketing app runs channels ONE does not read (Facebook post comments, later Zalo OA, marketplaces). A person who
asks there must reach the five-minute answering case and the KPI like any other inquiry, without anybody typing it
again.

- `connected_apps.scopes` gains `inquiries.write`: the app may send its new inquiries (POST /ext/v1/inquiries).
- `app_inquiries`: which record of which app opened which inquiry, so an item sent twice opens one inquiry, and how
  many an app opened in the last hour (cap). Insert only.
"""
from alembic import op

revision = "074_app_inquiries"
down_revision = "073_messenger_inquiries"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
SCOPES_OLD = "ARRAY['inquiries.read', 'tasks.write', 'results.write', 'briefs.read']"
SCOPES_NEW = "ARRAY['inquiries.read', 'tasks.write', 'results.write', 'briefs.read', 'inquiries.write']"


def upgrade():
    op.execute(f"""
    ALTER TABLE connected_apps DROP CONSTRAINT connected_apps_scopes_check;
    ALTER TABLE connected_apps ADD CONSTRAINT connected_apps_scopes_check
      CHECK (cardinality(scopes) > 0 AND scopes <@ {SCOPES_NEW});

    CREATE TABLE app_inquiries (
      organization_id uuid NOT NULL REFERENCES organizations(id),
      app_id uuid NOT NULL,
      ext_id varchar(80) NOT NULL CHECK (ext_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{{0,79}}$'),
      inquiry_id uuid NOT NULL,
      created_at timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY (organization_id, app_id, ext_id),
      UNIQUE (organization_id, inquiry_id),
      FOREIGN KEY (organization_id, app_id) REFERENCES connected_apps(organization_id, id),
      FOREIGN KEY (organization_id, inquiry_id) REFERENCES inquiries(organization_id, id)
    );
    CREATE INDEX app_inquiries_recent ON app_inquiries (organization_id, app_id, created_at DESC);
    REVOKE ALL ON app_inquiries FROM PUBLIC, one_app;
    GRANT SELECT ON app_inquiries TO one_app;
    GRANT INSERT (organization_id, app_id, ext_id, inquiry_id) ON app_inquiries TO one_app;
    ALTER TABLE app_inquiries ENABLE ROW LEVEL SECURITY;
    ALTER TABLE app_inquiries FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON app_inquiries USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER app_inquiries_no_change BEFORE UPDATE OR DELETE ON app_inquiries
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER app_inquiries_no_truncate BEFORE TRUNCATE ON app_inquiries
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    """)


def downgrade():
    op.execute(f"""
    ALTER TABLE connected_apps NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE app_inquiries NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM app_inquiries)
         OR EXISTS (SELECT 1 FROM connected_apps WHERE NOT scopes <@ {SCOPES_OLD}) THEN
        RAISE EXCEPTION 'app inquiries or scopes would be lost';
      END IF;
    END $$;
    ALTER TABLE connected_apps FORCE ROW LEVEL SECURITY;
    DROP TABLE app_inquiries;
    ALTER TABLE connected_apps DROP CONSTRAINT connected_apps_scopes_check;
    ALTER TABLE connected_apps ADD CONSTRAINT connected_apps_scopes_check
      CHECK (cardinality(scopes) > 0 AND scopes <@ {SCOPES_OLD});
    """)

"""ONE-121: results a department app reports back, and the work ONE hands to it (DATA-CONTRACT §92, Founder 12/12/2026).

ONE is the brain: it sets the goal, hands the work to the department app, and measures the result. The app does the work.

- `connected_apps.scopes` gains `results.write` (the app reports monthly figures) and `briefs.read` (the app reads the
  briefs ONE sent it and says which of its own records took each one). An owner may change an active app's scopes.
- `app_briefs`: work ONE hands to an app, e.g. a marketing campaign: topic, products, goals (inquiries, orders),
  budget and dates. Admin+ drafts, sends or cancels; the app only reads sent briefs and records its own reference
  (accepted). Cancelled is final. Never customer data.
- `app_results`: the app's figures per record (e.g. a campaign) and month: a small object of whole numbers (posts,
  inquiries, orders, revenue). A snapshot: each report replaces the app's rows for the months it covers.
"""
from alembic import op

revision = "068_app_results_briefs"
down_revision = "067_staff_targets"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
SCOPES_OLD = "ARRAY['inquiries.read', 'tasks.write']"
SCOPES_NEW = "ARRAY['inquiries.read', 'tasks.write', 'results.write', 'briefs.read']"


def upgrade():
    op.execute(f"""
    ALTER TABLE connected_apps DROP CONSTRAINT connected_apps_scopes_check;
    ALTER TABLE connected_apps ADD CONSTRAINT connected_apps_scopes_check
      CHECK (cardinality(scopes) > 0 AND scopes <@ {SCOPES_NEW});
    GRANT UPDATE (scopes) ON connected_apps TO one_app;

    CREATE TABLE app_briefs (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      app_id uuid NOT NULL,
      kind varchar(30) NOT NULL DEFAULT 'campaign' CHECK (kind IN ('campaign')),
      title varchar(160) NOT NULL CHECK (length(btrim(title)) > 0),
      products varchar(500) NOT NULL DEFAULT '',
      note varchar(1000) NOT NULL DEFAULT '',
      goal_inquiries integer NOT NULL DEFAULT 0 CHECK (goal_inquiries BETWEEN 0 AND 100000),
      goal_orders integer NOT NULL DEFAULT 0 CHECK (goal_orders BETWEEN 0 AND 100000),
      budget_minor bigint NOT NULL DEFAULT 0 CHECK (budget_minor BETWEEN 0 AND 1000000000000),
      start_on date NOT NULL, due_on date NOT NULL,
      status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'sent', 'accepted', 'cancelled')),
      app_ref varchar(80) CHECK (app_ref IS NULL OR app_ref ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{{0,79}}$'),
      sent_at timestamptz, accepted_at timestamptz, cancelled_at timestamptz,
      created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
      updated_at timestamptz NOT NULL DEFAULT now(),
      version integer NOT NULL DEFAULT 1,
      UNIQUE (organization_id, id),
      CHECK (start_on <= due_on AND due_on - start_on <= 366),
      CHECK ((status = 'accepted') = (app_ref IS NOT NULL AND accepted_at IS NOT NULL) OR status = 'cancelled'),
      CHECK (status = 'draft' OR sent_at IS NOT NULL),
      CHECK ((status = 'cancelled') = (cancelled_at IS NOT NULL)),
      FOREIGN KEY (organization_id, app_id) REFERENCES connected_apps(organization_id, id),
      FOREIGN KEY (organization_id, created_by) REFERENCES memberships(organization_id, user_id)
    );
    CREATE INDEX app_briefs_app ON app_briefs (organization_id, app_id, status);
    ALTER TABLE app_briefs ENABLE ROW LEVEL SECURITY;
    ALTER TABLE app_briefs FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON app_briefs USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER app_briefs_no_delete BEFORE DELETE ON app_briefs FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER app_briefs_no_truncate BEFORE TRUNCATE ON app_briefs
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER app_briefs_version BEFORE UPDATE ON app_briefs FOR EACH ROW EXECUTE FUNCTION versioned_row();
    REVOKE ALL ON app_briefs FROM PUBLIC, one_app;
    GRANT SELECT ON app_briefs TO one_app;
    GRANT INSERT (id, organization_id, app_id, kind, title, products, note, goal_inquiries, goal_orders, budget_minor,
      start_on, due_on, created_by) ON app_briefs TO one_app;
    GRANT UPDATE (status, app_ref, sent_at, accepted_at, cancelled_at, updated_at, version) ON app_briefs TO one_app;

    CREATE FUNCTION app_brief_flow() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
    BEGIN
      IF OLD.status = 'cancelled' THEN
        RAISE EXCEPTION 'a cancelled brief is final' USING ERRCODE = '42501';
      END IF;
      IF NEW.status = 'draft' AND OLD.status <> 'draft' THEN
        RAISE EXCEPTION 'a sent brief cannot go back to draft' USING ERRCODE = '42501';
      END IF;
      IF NEW.status = 'accepted' AND OLD.status = 'draft' THEN
        RAISE EXCEPTION 'only a sent brief can be accepted' USING ERRCODE = '42501';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER app_briefs_flow BEFORE UPDATE ON app_briefs FOR EACH ROW EXECUTE FUNCTION app_brief_flow();

    CREATE TABLE app_results (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      app_id uuid NOT NULL,
      ext_id varchar(80) NOT NULL CHECK (ext_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{{0,79}}$'),
      kind varchar(30) NOT NULL CHECK (kind ~ '^[a-z][a-z0-9_]{{0,29}}$'),
      title varchar(160) NOT NULL CHECK (length(btrim(title)) > 0),
      month date NOT NULL CHECK (extract(day FROM month) = 1),
      brief_id uuid,
      metrics jsonb NOT NULL CHECK (jsonb_typeof(metrics) = 'object'),
      synced_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, app_id, ext_id, month),
      FOREIGN KEY (organization_id, app_id) REFERENCES connected_apps(organization_id, id),
      FOREIGN KEY (organization_id, brief_id) REFERENCES app_briefs(organization_id, id)
    );
    CREATE INDEX app_results_month ON app_results (organization_id, month);
    ALTER TABLE app_results ENABLE ROW LEVEL SECURITY;
    ALTER TABLE app_results FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON app_results USING ({TENANT}) WITH CHECK ({TENANT});
    REVOKE ALL ON app_results FROM PUBLIC, one_app;
    -- A snapshot the app owns: each report replaces its rows for the months it covers (no history kept here; the
    -- audit log records each report's counts).
    GRANT SELECT, DELETE ON app_results TO one_app;
    GRANT INSERT (id, organization_id, app_id, ext_id, kind, title, month, brief_id, metrics) ON app_results TO one_app;
    """)


def downgrade():
    op.execute(f"""
    ALTER TABLE app_briefs NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE app_results NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE connected_apps NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM app_briefs) OR EXISTS (SELECT 1 FROM app_results)
         OR EXISTS (SELECT 1 FROM connected_apps WHERE NOT scopes <@ {SCOPES_OLD}) THEN
        RAISE EXCEPTION 'app briefs, results or scopes would be lost';
      END IF;
    END $$;
    ALTER TABLE connected_apps FORCE ROW LEVEL SECURITY;
    DROP TABLE app_results;
    DROP TABLE app_briefs;
    DROP FUNCTION app_brief_flow();
    REVOKE UPDATE (scopes) ON connected_apps FROM one_app;
    ALTER TABLE connected_apps DROP CONSTRAINT connected_apps_scopes_check;
    ALTER TABLE connected_apps ADD CONSTRAINT connected_apps_scopes_check
      CHECK (cardinality(scopes) > 0 AND scopes <@ {SCOPES_OLD});
    """)

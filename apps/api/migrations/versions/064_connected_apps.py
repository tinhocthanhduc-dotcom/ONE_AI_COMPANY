"""ONE-114: connected department apps and their work items (DATA-CONTRACT §87, Founder 11/12/2026).

ONE is the brain (goals, Việc, KPI, money); a department app (e.g. the marketing app) only does the work and tells ONE
what is waiting. Apps reach ONE through an API key, never through each other's database.

- `connected_apps`: one row per app an owner connected: name, department, web address, the SHA-256 of its key (the key
  itself is shown once and never stored), what it may do (scopes) and whether it is active. Revoked rows stay.
- `app_tasks`: one row per work item an app reported while it stays in the app's list, linked to the Việc (case) ONE
  opened for it. When the app stops listing it, the row and its Việc close. Only the item's id, kind and the path of its
  page in the app are kept: never customer text.
- `connected_app_lookup(hash)`: SECURITY DEFINER, finds the active app (in an active organization) for a key hash, so
  a request without a session can be tied to its organization.
"""
from alembic import op

revision = "064_connected_apps"
down_revision = "063_inquiry_campaign_code"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    CREATE TABLE connected_apps (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      name varchar(80) NOT NULL CHECK (length(btrim(name)) > 0),
      department varchar(30) NOT NULL CHECK (department ~ '^[a-z][a-z_]*$'),
      base_url varchar(200) NOT NULL CHECK (base_url ~ '^https?://[A-Za-z0-9.-]+(:[0-9]{{1,5}})?$'),
      key_hash char(64) NOT NULL UNIQUE CHECK (key_hash ~ '^[0-9a-f]{{64}}$'),
      key_hint varchar(4) NOT NULL,
      scopes text[] NOT NULL CHECK (cardinality(scopes) > 0 AND scopes <@ ARRAY['inquiries.read', 'tasks.write']),
      status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'revoked')),
      created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
      revoked_by uuid, revoked_at timestamptz,
      last_used_at timestamptz,
      updated_at timestamptz NOT NULL DEFAULT now(),
      version integer NOT NULL DEFAULT 1,
      UNIQUE (organization_id, id),
      CHECK ((status = 'revoked') = (revoked_at IS NOT NULL)),
      FOREIGN KEY (organization_id, created_by) REFERENCES memberships(organization_id, user_id),
      FOREIGN KEY (organization_id, revoked_by) REFERENCES memberships(organization_id, user_id)
    );
    ALTER TABLE connected_apps ENABLE ROW LEVEL SECURITY;
    ALTER TABLE connected_apps FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON connected_apps USING ({TENANT}) WITH CHECK ({TENANT});
    -- Like case_discovery (045): lets the SECURITY DEFINER lookup below find a key's app in any organization.
    CREATE POLICY connected_app_discovery ON connected_apps FOR SELECT TO one_owner USING (true);
    CREATE TRIGGER connected_apps_no_delete BEFORE DELETE ON connected_apps
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER connected_apps_no_truncate BEFORE TRUNCATE ON connected_apps
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER connected_apps_version BEFORE UPDATE ON connected_apps FOR EACH ROW EXECUTE FUNCTION versioned_row();
    REVOKE ALL ON connected_apps FROM PUBLIC, one_app;
    GRANT SELECT ON connected_apps TO one_app;
    GRANT INSERT (id, organization_id, name, department, base_url, key_hash, key_hint, scopes, created_by)
      ON connected_apps TO one_app;
    GRANT UPDATE (status, revoked_by, revoked_at, last_used_at, updated_at, version) ON connected_apps TO one_app;

    CREATE FUNCTION connected_app_final() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
    BEGIN
      IF OLD.status = 'revoked' AND NEW.status IS DISTINCT FROM OLD.status THEN
        RAISE EXCEPTION 'a revoked app key stays revoked' USING ERRCODE = '42501';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER connected_apps_final BEFORE UPDATE ON connected_apps
      FOR EACH ROW EXECUTE FUNCTION connected_app_final();

    CREATE FUNCTION connected_app_lookup(p_hash text)
      RETURNS TABLE(organization_id uuid, app_id uuid, name text, department text, base_url text, scopes text[])
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT a.organization_id, a.id, a.name::text, a.department::text, a.base_url::text, a.scopes
      FROM public.connected_apps a JOIN public.organizations o ON o.id = a.organization_id
      WHERE a.key_hash = p_hash AND a.status = 'active' AND o.status = 'active' AND o.deleted_at IS NULL
    $$;
    REVOKE ALL ON FUNCTION connected_app_lookup(text) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION connected_app_lookup(text) TO one_app;

    CREATE TABLE app_tasks (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      app_id uuid NOT NULL,
      ext_id varchar(80) NOT NULL CHECK (ext_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{{0,79}}$'),
      kind varchar(30) NOT NULL CHECK (kind ~ '^[A-Za-z][A-Za-z0-9_]{{0,29}}$'),
      path varchar(300) NOT NULL CHECK (path ~ '^/[^/\\s]' OR path = '/'),
      case_id uuid NOT NULL,
      owner_needed boolean NOT NULL DEFAULT false,
      status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
      first_seen_at timestamptz NOT NULL DEFAULT now(),
      last_seen_at timestamptz NOT NULL DEFAULT now(),
      closed_at timestamptz,
      version integer NOT NULL DEFAULT 1,
      CHECK ((status = 'closed') = (closed_at IS NOT NULL)),
      FOREIGN KEY (organization_id, app_id) REFERENCES connected_apps(organization_id, id),
      FOREIGN KEY (organization_id, case_id) REFERENCES cases(organization_id, id)
    );
    CREATE UNIQUE INDEX app_tasks_one_open ON app_tasks (organization_id, app_id, ext_id) WHERE status = 'open';
    CREATE INDEX app_tasks_case ON app_tasks (organization_id, case_id);
    ALTER TABLE app_tasks ENABLE ROW LEVEL SECURITY;
    ALTER TABLE app_tasks FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON app_tasks USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER app_tasks_no_delete BEFORE DELETE ON app_tasks FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER app_tasks_no_truncate BEFORE TRUNCATE ON app_tasks
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER app_tasks_version BEFORE UPDATE ON app_tasks FOR EACH ROW EXECUTE FUNCTION versioned_row();
    REVOKE ALL ON app_tasks FROM PUBLIC, one_app;
    GRANT SELECT ON app_tasks TO one_app;
    GRANT INSERT (id, organization_id, app_id, ext_id, kind, path, case_id, owner_needed) ON app_tasks TO one_app;
    GRANT UPDATE (kind, path, owner_needed, status, last_seen_at, closed_at, version) ON app_tasks TO one_app;

    CREATE FUNCTION app_task_final() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
    BEGIN
      IF OLD.status = 'closed' THEN
        RAISE EXCEPTION 'closed app tasks are final' USING ERRCODE = '42501';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER app_tasks_final BEFORE UPDATE ON app_tasks FOR EACH ROW EXECUTE FUNCTION app_task_final();
    """)


def downgrade():
    # Refuse to drop connected apps or their work; RLS would hide other tenants' rows from the check.
    op.execute("""
    ALTER TABLE connected_apps NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE app_tasks NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM connected_apps) OR EXISTS (SELECT 1 FROM app_tasks) THEN
        RAISE EXCEPTION 'connected apps would be lost';
      END IF;
    END $$;
    DROP TABLE app_tasks;
    DROP FUNCTION app_task_final();
    DROP FUNCTION connected_app_lookup(text);
    DROP TABLE connected_apps;
    DROP FUNCTION connected_app_final();
    """)

"""Business profile per organization (ONE-033, ADR-0003 D1): append-only versions, tenant-isolated."""
from alembic import op

revision = "017_business_profiles"
down_revision = "016_agent_model"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(r"""
    CREATE TABLE business_profiles (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      version integer NOT NULL CHECK (version > 0),
      document jsonb NOT NULL CHECK (jsonb_typeof(document) = 'object' AND pg_column_size(document) <= 16384),
      created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, version), UNIQUE (organization_id, id),
      FOREIGN KEY (organization_id, created_by) REFERENCES memberships(organization_id, user_id)
    );
    CREATE FUNCTION check_business_profile_version() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF NEW.version <> (SELECT coalesce(max(version), 0) + 1 FROM business_profiles
                         WHERE organization_id = NEW.organization_id) THEN
        RAISE EXCEPTION 'business profile version must increase by one' USING ERRCODE = '23514';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER business_profile_sequence BEFORE INSERT ON business_profiles
      FOR EACH ROW EXECUTE FUNCTION check_business_profile_version();
    CREATE TRIGGER business_profiles_append_only BEFORE UPDATE OR DELETE ON business_profiles
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER business_profiles_no_truncate BEFORE TRUNCATE ON business_profiles
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    REVOKE ALL ON business_profiles FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON business_profiles TO one_app;
    ALTER TABLE business_profiles ENABLE ROW LEVEL SECURITY;
    ALTER TABLE business_profiles FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON business_profiles
      USING (organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid)
      WITH CHECK (organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid);
    """)


def downgrade():
    # Refuse to drop profiles an owner wrote; RLS would hide other tenants' rows from the check.
    op.execute("""
    ALTER TABLE business_profiles NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM business_profiles) THEN
        RAISE EXCEPTION 'business profiles would be lost';
      END IF;
    END $$;
    DROP TABLE business_profiles;
    DROP FUNCTION check_business_profile_version();
    """)

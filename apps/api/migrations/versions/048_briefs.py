"""ONE-082 (ADR-0007 C04 PR1): the CEO's morning brief and end-of-day wrap-up, computed by code.

- daily_briefs: one stored brief per organization, day (Vietnam time) and kind (morning 07:45, evening 17:30).
  Written once by the worker (BRIEFS_ENABLED); the API only reads it or computes a live copy without storing.
  Never changed or deleted, so the owner can look back at what the company knew that morning.
- brief_due_organizations(kind): active organizations whose brief of that kind for today is due and missing.
"""
from alembic import op

revision = "048_briefs"
down_revision = "047_staff"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    CREATE TABLE daily_briefs (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      day date NOT NULL,
      kind text NOT NULL CHECK (kind IN ('morning', 'evening')),
      document jsonb NOT NULL CHECK (jsonb_typeof(document) = 'object' AND pg_column_size(document) <= 65536),
      created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, day, kind)
    );
    ALTER TABLE daily_briefs ENABLE ROW LEVEL SECURITY;
    ALTER TABLE daily_briefs FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON daily_briefs USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE POLICY brief_discovery ON daily_briefs FOR SELECT TO one_owner USING (true);
    CREATE TRIGGER daily_briefs_no_update BEFORE UPDATE ON daily_briefs FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER daily_briefs_no_delete BEFORE DELETE ON daily_briefs FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER daily_briefs_no_truncate BEFORE TRUNCATE ON daily_briefs
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    REVOKE ALL ON daily_briefs FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON daily_briefs TO one_app;

    CREATE FUNCTION brief_due_organizations(brief_kind text) RETURNS TABLE(organization_id uuid)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT o.id FROM public.organizations o
      WHERE o.status = 'active' AND o.deleted_at IS NULL
        AND brief_kind IN ('morning', 'evening')
        AND (clock_timestamp() AT TIME ZONE 'Asia/Ho_Chi_Minh')::time
            >= CASE brief_kind WHEN 'morning' THEN time '07:45' ELSE time '17:30' END
        AND NOT EXISTS (SELECT 1 FROM public.daily_briefs b WHERE b.organization_id = o.id AND b.kind = brief_kind
          AND b.day = (clock_timestamp() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date)
    $$;
    REVOKE ALL ON FUNCTION brief_due_organizations(text) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION brief_due_organizations(text) TO one_app;
    """)


def downgrade():
    # Briefs are a record of what the company knew; refuse to drop them. RLS would hide other tenants' rows.
    op.execute("""
    ALTER TABLE daily_briefs NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM daily_briefs) THEN
        RAISE EXCEPTION 'briefs would be lost';
      END IF;
    END $$;
    DROP FUNCTION brief_due_organizations(text);
    DROP TABLE daily_briefs;
    """)

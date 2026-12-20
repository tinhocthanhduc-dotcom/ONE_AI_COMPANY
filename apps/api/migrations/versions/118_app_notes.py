"""ONE-206 (ADR-0009 chỗ 6): a department app's weekly analysis note comes to ONE.

Founder 20/12/2026 08:15 VN ("Chốt, dọn lần lượt 1→7"): the owner looks at one control board, ONE. The marketing
app's analyst writes a short weekly note (3-5 sentences, counts and percents only); it was a second board inside the
app. The app now sends that note to ONE, which shows it in the morning brief; the app keeps its detailed pages for the
people who do the work.

- app_notes: organization, app, kind ('week'), period (the Monday of the week), text (masked, at most 1200
  characters), received_at. One row per app, kind and period; a later send of the same week replaces the text.
"""
import migration_sql
from alembic import op

revision = "118_app_notes"
down_revision = "117_app_pl_months"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    CREATE TABLE app_notes (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      app_id uuid NOT NULL,
      kind varchar(10) NOT NULL CHECK (kind IN ('week')),
      period date NOT NULL CHECK (extract(isodow FROM period) = 1),
      text varchar(1200) NOT NULL CHECK (length(btrim(text)) > 0),
      received_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, app_id, kind, period),
      FOREIGN KEY (organization_id, app_id) REFERENCES connected_apps(organization_id, id)
    );
    CREATE INDEX app_notes_period ON app_notes (organization_id, kind, period);
    ALTER TABLE app_notes ENABLE ROW LEVEL SECURITY;
    ALTER TABLE app_notes FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON app_notes USING ({TENANT}) WITH CHECK ({TENANT});
    REVOKE ALL ON app_notes FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON app_notes TO one_app;
    GRANT UPDATE (text, received_at) ON app_notes TO one_app;
    """)
    # A platform reset empties it too (tenant_tables.RESET, migration 102's platform_reset_tables).
    migration_sql.change_reset_tables(op, add={"app_notes"})


def downgrade():
    migration_sql.change_reset_tables(op, drop={"app_notes"})
    op.execute("""
    ALTER TABLE app_notes NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM app_notes) THEN
        RAISE EXCEPTION 'app notes would be lost';
      END IF;
    END $$;
    DROP TABLE app_notes;
    """)

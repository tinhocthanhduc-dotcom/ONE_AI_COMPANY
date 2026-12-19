"""ONE-191 (L4 M2): the marketing app's figures for each content plan item, one row per item per day.

Founder 19/12/2026: ONE plans, the app does the work and reports figures every day; ONE measures and hands out the
next work. The app sends its running totals (views, reactions, comments, shares, clicks) for the items it took; ONE
keeps the last totals of each day, so a day's gain is that day's row minus the row before it.

- content_item_stats: organization, item, the app that reported, day, metrics (whole numbers, known keys only),
  updated_at. One row per item and day; the app's later report of the same day replaces the figures.
"""
import migration_sql
from alembic import op

revision = "113_plan_daily"
down_revision = "112_app_takes_plan"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    CREATE TABLE content_item_stats (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      item_id uuid NOT NULL REFERENCES content_plan_items(id) ON DELETE CASCADE,
      app_id uuid NOT NULL,
      day date NOT NULL,
      metrics jsonb NOT NULL CHECK (jsonb_typeof(metrics) = 'object'
        AND metrics - ARRAY['views', 'reactions', 'comments', 'shares', 'clicks'] = '{{}}'::jsonb),
      updated_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, item_id, day),
      FOREIGN KEY (organization_id, app_id) REFERENCES connected_apps(organization_id, id)
    );
    CREATE INDEX content_item_stats_day ON content_item_stats (organization_id, day);
    ALTER TABLE content_item_stats ENABLE ROW LEVEL SECURITY;
    ALTER TABLE content_item_stats FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON content_item_stats USING ({TENANT}) WITH CHECK ({TENANT});
    REVOKE ALL ON content_item_stats FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON content_item_stats TO one_app;
    GRANT UPDATE (app_id, metrics, updated_at) ON content_item_stats TO one_app;
    """)
    # A platform reset empties it too (tenant_tables.RESET, migration 102's platform_reset_tables).
    migration_sql.change_reset_tables(op, add={"content_item_stats"})


def downgrade():
    migration_sql.change_reset_tables(op, drop={"content_item_stats"})
    op.execute("""
    ALTER TABLE content_item_stats NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM content_item_stats) THEN
        RAISE EXCEPTION 'content item figures would be lost';
      END IF;
    END $$;
    DROP TABLE content_item_stats;
    """)

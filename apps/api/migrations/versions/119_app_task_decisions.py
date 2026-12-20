"""ONE-207 (ADR-0009 chỗ 7): approve a department app's waiting item on ONE; the app does the work.

Founder 20/12/2026 08:15 VN ("Chốt, dọn lần lượt 1→7"): approving in two places goes. A waiting item of the marketing
app is already a Việc on ONE (ONE-114), but the owner had to open the app to press "approve". Now the app tells ONE
which one-click actions an item allows (today only "approve" of a draft post the app would let the owner approve
in one click); the owner presses it on ONE, the app takes the decision on its next sync, runs its own approval (same
checks as its button) and reports back. Same take/report pattern as ONE-160 review replies.

- app_tasks.actions: one-click actions the app allows for the item (subset of {'approve'}), refreshed every sync.
- app_task_decisions: one owner decision for one item: pending -> taken -> done | failed (error code). At most one
  open (pending or taken) decision per item.
"""
import migration_sql
from alembic import op

revision = "119_app_task_decisions"
down_revision = "118_app_notes"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    ALTER TABLE app_tasks ADD COLUMN actions text[] NOT NULL DEFAULT '{{}}'
      CHECK (actions <@ ARRAY['approve']::text[]);
    GRANT INSERT (actions), UPDATE (actions) ON app_tasks TO one_app;

    CREATE TABLE app_task_decisions (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      app_id uuid NOT NULL,
      task_id uuid NOT NULL REFERENCES app_tasks(id),
      action varchar(20) NOT NULL CHECK (action IN ('approve')),
      status varchar(10) NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'taken', 'done', 'failed')),
      decided_by uuid NOT NULL,
      created_at timestamptz NOT NULL DEFAULT now(),
      taken_at timestamptz,
      finished_at timestamptz,
      error varchar(40) CHECK (error IS NULL OR error ~ '^[a-z][a-z0-9_]{{0,39}}$'),
      CHECK ((status IN ('done', 'failed')) = (finished_at IS NOT NULL)),
      CHECK (status <> 'failed' OR error IS NOT NULL),
      FOREIGN KEY (organization_id, app_id) REFERENCES connected_apps(organization_id, id)
    );
    CREATE UNIQUE INDEX app_task_decisions_open ON app_task_decisions (organization_id, task_id)
      WHERE status IN ('pending', 'taken');
    CREATE INDEX app_task_decisions_app ON app_task_decisions (organization_id, app_id, status);
    ALTER TABLE app_task_decisions ENABLE ROW LEVEL SECURITY;
    ALTER TABLE app_task_decisions FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON app_task_decisions USING ({TENANT}) WITH CHECK ({TENANT});
    REVOKE ALL ON app_task_decisions FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON app_task_decisions TO one_app;
    GRANT UPDATE (status, taken_at, finished_at, error) ON app_task_decisions TO one_app;
    """)
    # A platform reset empties it too (tenant_tables.RESET, migration 102's platform_reset_tables).
    migration_sql.change_reset_tables(op, add={"app_task_decisions"})


def downgrade():
    migration_sql.change_reset_tables(op, drop={"app_task_decisions"})
    op.execute("""
    ALTER TABLE app_task_decisions NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM app_task_decisions) THEN
        RAISE EXCEPTION 'app task decisions would be lost';
      END IF;
    END $$;
    DROP TABLE app_task_decisions;
    REVOKE INSERT (actions), UPDATE (actions) ON app_tasks FROM one_app;
    ALTER TABLE app_tasks DROP COLUMN actions;
    """)

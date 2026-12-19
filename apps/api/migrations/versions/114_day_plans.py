"""ONE-192: auto_plans may hold the day plan ONE makes every evening for the next day (DATA-CONTRACT §124).

Founder 19/12/2026: at the end of each day ONE sums up what the apps reported, plans the next day, and the CEO splits
the work among the departments (the Việc are created without waiting for the owner, who edits them later).

- kind `day`: period_start = the day planned (any weekday). Same table, same append-only rules.
"""
from alembic import op

revision = "114_day_plans"
down_revision = "113_plan_daily"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE auto_plans DROP CONSTRAINT auto_plans_kind_check;
    ALTER TABLE auto_plans ADD CONSTRAINT auto_plans_kind_check CHECK (kind IN ('month', 'week', 'topup', 'day'));
    """)


def downgrade():
    op.execute("""
    ALTER TABLE auto_plans NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM auto_plans WHERE kind = 'day') THEN
        RAISE EXCEPTION 'day plans would be lost';
      END IF;
    END $$;
    ALTER TABLE auto_plans FORCE ROW LEVEL SECURITY;
    ALTER TABLE auto_plans DROP CONSTRAINT auto_plans_kind_check;
    ALTER TABLE auto_plans ADD CONSTRAINT auto_plans_kind_check CHECK (kind IN ('month', 'week', 'topup'));
    """)

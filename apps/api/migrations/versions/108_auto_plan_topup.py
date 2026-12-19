"""ONE-184: a plan of kind "topup" (DATA-CONTRACT §119).

When the marketing inquiries KPI of the month falls behind, ONE drafts one extra brief for the marketing app, at most
once a week (period_start = that week's Monday). auto_plans keeps that it was done, like the month and week plans.
"""
from alembic import op

revision = "108_auto_plan_topup"
down_revision = "107_auto_plans"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE auto_plans DROP CONSTRAINT auto_plans_kind_check;
    ALTER TABLE auto_plans ADD CONSTRAINT auto_plans_kind_check CHECK (kind IN ('month', 'week', 'topup'));
    ALTER TABLE auto_plans DROP CONSTRAINT auto_plans_check1;
    ALTER TABLE auto_plans ADD CONSTRAINT auto_plans_check1
      CHECK (kind NOT IN ('week', 'topup') OR extract(isodow FROM period_start) = 1);
    """)


def downgrade():
    op.execute("""
    ALTER TABLE auto_plans NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM auto_plans WHERE kind = 'topup') THEN
        RAISE EXCEPTION 'top-up plans would be lost';
      END IF;
    END $$;
    ALTER TABLE auto_plans FORCE ROW LEVEL SECURITY;
    ALTER TABLE auto_plans DROP CONSTRAINT auto_plans_check1;
    ALTER TABLE auto_plans ADD CONSTRAINT auto_plans_check1 CHECK (kind <> 'week' OR extract(isodow FROM period_start) = 1);
    ALTER TABLE auto_plans DROP CONSTRAINT auto_plans_kind_check;
    ALTER TABLE auto_plans ADD CONSTRAINT auto_plans_kind_check CHECK (kind IN ('month', 'week'));
    """)

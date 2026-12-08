"""Allow strategy, product and engineering reports in agent_reports (ONE-041)."""
from alembic import op

revision = "026_strategy_product_engineering"
down_revision = "025_marketing_ops_reports"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE agent_reports DROP CONSTRAINT agent_reports_kind_check;
    ALTER TABLE agent_reports ADD CONSTRAINT agent_reports_kind_check
      CHECK (kind IN ('research','ceo_plan','finance','audit','sales','marketing','operations',
                      'strategy','product','engineering'));
    """)


def downgrade():
    # Refuse to drop the new reports silently; RLS would hide other tenants' rows from the check.
    op.execute("""
    ALTER TABLE agent_reports NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM agent_reports WHERE kind IN ('strategy','product','engineering')) THEN
        RAISE EXCEPTION 'strategy, product or engineering reports would be lost';
      END IF;
    END $$;
    ALTER TABLE agent_reports FORCE ROW LEVEL SECURITY;
    ALTER TABLE agent_reports DROP CONSTRAINT agent_reports_kind_check;
    ALTER TABLE agent_reports ADD CONSTRAINT agent_reports_kind_check
      CHECK (kind IN ('research','ceo_plan','finance','audit','sales','marketing','operations'));
    """)

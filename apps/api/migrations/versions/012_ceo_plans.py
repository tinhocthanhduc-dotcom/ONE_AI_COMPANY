"""Allow CEO plans in agent_reports (ONE-016)."""
from alembic import op

revision = "012_ceo_plans"
down_revision = "011_agent_reports"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE agent_reports DROP CONSTRAINT agent_reports_kind_check;
    ALTER TABLE agent_reports ADD CONSTRAINT agent_reports_kind_check CHECK (kind IN ('research','ceo_plan'));
    """)


def downgrade():
    # Refuse to drop CEO plans: the pending approvals they produced point back to them.
    op.execute("""
    ALTER TABLE agent_reports NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM agent_reports WHERE kind = 'ceo_plan') THEN
        RAISE EXCEPTION 'CEO plans would be lost';
      END IF;
    END $$;
    ALTER TABLE agent_reports FORCE ROW LEVEL SECURITY;
    ALTER TABLE agent_reports DROP CONSTRAINT agent_reports_kind_check;
    ALTER TABLE agent_reports ADD CONSTRAINT agent_reports_kind_check CHECK (kind IN ('research'));
    """)

"""Allow marketing drafts and operations alerts in agent_reports (ONE-040)."""
from alembic import op

revision = "025_marketing_ops_reports"
down_revision = "024_agent_schedules"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE agent_reports DROP CONSTRAINT agent_reports_kind_check;
    ALTER TABLE agent_reports ADD CONSTRAINT agent_reports_kind_check
      CHECK (kind IN ('research','ceo_plan','finance','audit','sales','marketing','operations'));
    """)


def downgrade():
    # Refuse to drop the new reports silently; RLS would hide other tenants' rows from the check.
    op.execute("""
    ALTER TABLE agent_reports NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM agent_reports WHERE kind IN ('marketing','operations')) THEN
        RAISE EXCEPTION 'marketing or operations reports would be lost';
      END IF;
    END $$;
    ALTER TABLE agent_reports FORCE ROW LEVEL SECURITY;
    ALTER TABLE agent_reports DROP CONSTRAINT agent_reports_kind_check;
    ALTER TABLE agent_reports ADD CONSTRAINT agent_reports_kind_check
      CHECK (kind IN ('research','ceo_plan','finance','audit','sales'));
    """)

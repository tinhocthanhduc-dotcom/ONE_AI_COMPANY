"""Allow sales reports (customer follow-up drafts) in agent_reports (ONE-037)."""
from alembic import op

revision = "021_sales_reports"
down_revision = "020_source_files"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE agent_reports DROP CONSTRAINT agent_reports_kind_check;
    ALTER TABLE agent_reports ADD CONSTRAINT agent_reports_kind_check
      CHECK (kind IN ('research','ceo_plan','finance','audit','sales'));
    """)


def downgrade():
    # Refuse to drop sales reports silently; RLS would hide other tenants' rows from the check.
    op.execute("""
    ALTER TABLE agent_reports NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM agent_reports WHERE kind = 'sales') THEN
        RAISE EXCEPTION 'sales reports would be lost';
      END IF;
    END $$;
    ALTER TABLE agent_reports FORCE ROW LEVEL SECURITY;
    ALTER TABLE agent_reports DROP CONSTRAINT agent_reports_kind_check;
    ALTER TABLE agent_reports ADD CONSTRAINT agent_reports_kind_check CHECK (kind IN ('research','ceo_plan','finance','audit'));
    """)

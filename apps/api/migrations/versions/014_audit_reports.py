"""Allow auditor reports in agent_reports (ONE-018)."""
from alembic import op

revision = "014_audit_reports"
down_revision = "013_finance_reports"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE agent_reports DROP CONSTRAINT agent_reports_kind_check;
    ALTER TABLE agent_reports ADD CONSTRAINT agent_reports_kind_check CHECK (kind IN ('research','ceo_plan','finance','audit'));
    """)


def downgrade():
    # Refuse to drop audit reports silently; RLS would hide other tenants' rows from the check.
    op.execute("""
    ALTER TABLE agent_reports NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM agent_reports WHERE kind = 'audit') THEN
        RAISE EXCEPTION 'audit reports would be lost';
      END IF;
    END $$;
    ALTER TABLE agent_reports FORCE ROW LEVEL SECURITY;
    ALTER TABLE agent_reports DROP CONSTRAINT agent_reports_kind_check;
    ALTER TABLE agent_reports ADD CONSTRAINT agent_reports_kind_check CHECK (kind IN ('research','ceo_plan','finance'));
    """)

"""ONE-083 (ADR-0007 C04 PR2): agent_reports may hold `ceo_brief`, the CEO agent's short summary of a daily brief.

The figures stay in daily_briefs (computed by code); the report only holds the agent's words (no digits) and the
keys of the next actions it picked, checked against that brief.
"""
from alembic import op

revision = "049_ceo_brief"
down_revision = "048_briefs"
branch_labels = None
depends_on = None

KINDS_OLD = ("'research','ceo_plan','finance','audit','sales','marketing','operations','strategy','product',"
             "'engineering','customer_care'")


def upgrade():
    op.execute(f"""
    ALTER TABLE agent_reports DROP CONSTRAINT agent_reports_kind_check;
    ALTER TABLE agent_reports ADD CONSTRAINT agent_reports_kind_check CHECK (kind IN ({KINDS_OLD}, 'ceo_brief'));
    """)


def downgrade():
    op.execute(f"""
    ALTER TABLE agent_reports NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM agent_reports WHERE kind = 'ceo_brief') THEN
        RAISE EXCEPTION 'ceo brief reports would be lost';
      END IF;
    END $$;
    ALTER TABLE agent_reports FORCE ROW LEVEL SECURITY;
    ALTER TABLE agent_reports DROP CONSTRAINT agent_reports_kind_check;
    ALTER TABLE agent_reports ADD CONSTRAINT agent_reports_kind_check CHECK (kind IN ({KINDS_OLD}));
    """)

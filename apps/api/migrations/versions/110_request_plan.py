"""ONE-189 (CC2 step 2): agent_reports may hold `request_plan`, the CEO agent's proposed split of an owner request.

Founder 19/12/2026 ("tự đề xuất"): the CEO agent proposes how to split a request into Việc per department. The report
holds only the proposal; no case is opened until the owner (or an admin) edits it and creates the Việc himself.
"""
from alembic import op

revision = "110_request_plan"
down_revision = "109_owner_requests"
branch_labels = None
depends_on = None

KINDS_OLD = ("'research','ceo_plan','finance','audit','sales','marketing','operations','strategy','product',"
             "'engineering','customer_care','ceo_brief'")


def upgrade():
    op.execute(f"""
    ALTER TABLE agent_reports DROP CONSTRAINT agent_reports_kind_check;
    ALTER TABLE agent_reports ADD CONSTRAINT agent_reports_kind_check CHECK (kind IN ({KINDS_OLD}, 'request_plan'));
    """)


def downgrade():
    op.execute(f"""
    ALTER TABLE agent_reports NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM agent_reports WHERE kind = 'request_plan') THEN
        RAISE EXCEPTION 'request plan reports would be lost';
      END IF;
    END $$;
    ALTER TABLE agent_reports FORCE ROW LEVEL SECURITY;
    ALTER TABLE agent_reports DROP CONSTRAINT agent_reports_kind_check;
    ALTER TABLE agent_reports ADD CONSTRAINT agent_reports_kind_check CHECK (kind IN ({KINDS_OLD}));
    """)

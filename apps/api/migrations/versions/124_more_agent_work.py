"""ONE-223: four more departments may hand internal Việc to their agent, checked by another agent.

Founder 25/12/2026 ("Ổn định, giảm duyệt, đo tiền trước", phase 2). Strategy, product, engineering and auditor join the
five of ONE-139/211. Their agents only write reports inside ONE. Nothing is turned on by this migration.
"""
from alembic import op

revision = "124_more_agent_work"
down_revision = "123_service_health"
branch_labels = None
depends_on = None

OLD = "'finance', 'sales', 'customer_care', 'marketing', 'operations'"
NEW = OLD + ", 'strategy', 'product', 'engineering', 'auditor'"
CHECKS = (("agent_departments", "department"), ("agent_work", "role_key"))


def _allow(values):
    for table, column in CHECKS:
        op.execute(f"""
        ALTER TABLE {table} DROP CONSTRAINT {table}_{column}_check;
        ALTER TABLE {table} ADD CONSTRAINT {table}_{column}_check CHECK ({column} IN ({values}));
        """)


def upgrade():
    _allow(NEW)


def downgrade():
    for table, column in CHECKS:
        # The owner role does not bypass FORCE ROW LEVEL SECURITY: without this the check would see no rows.
        op.execute(f"""
        ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM {table} WHERE {column} NOT IN ({OLD})) THEN
            RAISE EXCEPTION 'turn the new departments off first; agent work of the new departments would be lost';
          END IF;
        END $$;
        ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
        """)
    _allow(OLD)

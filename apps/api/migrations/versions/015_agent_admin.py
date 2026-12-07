"""Let the app role create agents and change only their status (ONE-023)."""
from alembic import op

revision = "015_agent_admin"
down_revision = "014_audit_reports"
branch_labels = None
depends_on = None


def upgrade():
    # Tenant isolation already applies to every command on agents (004). role_key and
    # organization_id stay immutable: UPDATE is granted on the status column only.
    op.execute("""
    GRANT INSERT ON agents TO one_app;
    GRANT UPDATE (status) ON agents TO one_app;
    """)


def downgrade():
    # Permission change only; no data is removed.
    op.execute("""
    REVOKE UPDATE (status) ON agents FROM one_app;
    REVOKE INSERT ON agents FROM one_app;
    """)

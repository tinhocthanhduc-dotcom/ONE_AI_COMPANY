"""ONE-244: why a worker step failed (DATA-CONTRACT §165).

- service_health.last_cause: the kind of error and the place in ONE's code of the step's last failure with a known
  cause ("TypeError review_asks.py:151 expire_followups"). Written by the worker with the failure count; never the
  error's own text. NULL until the step fails under this version.

Downgrade drops the column: it only helps finding a fault, and the worker writes it again at the next failure.
"""
from alembic import op

revision = "137_health_cause"
down_revision = "136_more_process_switches"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE service_health ADD COLUMN last_cause varchar(120)
      CHECK (last_cause ~ '^[A-Za-z0-9_.:<>? -]{1,120}$');
    GRANT UPDATE (last_cause) ON service_health TO one_app;
    """)


def downgrade():
    op.execute("ALTER TABLE service_health DROP COLUMN last_cause")

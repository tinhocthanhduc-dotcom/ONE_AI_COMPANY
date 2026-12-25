"""ONE-217: the worker says it is alive and which step just failed, so a broken system shows on "Hôm nay".

Founder 25/12/2026 23:29 VN ("Ổn định, giảm duyệt, đo tiền trước"). On 22-24/12 a changed app key left 11 sources
refused for two days and the worker's failures only reached the container log.

- service_health: one row per service, step and organization. The worker writes its loop beat (last_ok_at, no
  organization) about once a minute and, for a step that just failed, last_failed_at and the count. A pass that failed
  for one organization carries that organization and only its members read it; a failure of the whole service has
  organization_id NULL and every organization reads it. Step names come from fixed log texts in the code (lower-case
  letters, digits, space, _ and -): no customer, no error text.
"""
import migration_sql
from alembic import op

revision = "123_service_health"
down_revision = "122_content_plan_google"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    CREATE TABLE service_health (
      service varchar(20) NOT NULL CHECK (service IN ('worker')),
      step varchar(80) NOT NULL CHECK (step ~ '^[a-z][a-z0-9 _-]{{0,79}}$'),
      organization_id uuid REFERENCES organizations(id),
      last_ok_at timestamptz, last_failed_at timestamptz,
      failures bigint NOT NULL DEFAULT 0 CHECK (failures >= 0),
      UNIQUE NULLS NOT DISTINCT (service, step, organization_id)
    );
    ALTER TABLE service_health ENABLE ROW LEVEL SECURITY;
    ALTER TABLE service_health FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON service_health USING (organization_id IS NULL OR {TENANT})
      WITH CHECK (organization_id IS NULL OR {TENANT});
    REVOKE ALL ON service_health FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON service_health TO one_app;
    GRANT UPDATE (last_ok_at, last_failed_at, failures) ON service_health TO one_app;
    """)
    # A platform reset empties the organization's rows too (tenant_tables.RESET).
    migration_sql.change_reset_tables(op, add={"service_health"})


def downgrade():
    migration_sql.change_reset_tables(op, drop={"service_health"})
    # Only the worker's own state: it writes the rows again within a minute of the next upgrade.
    op.execute("DROP TABLE service_health")

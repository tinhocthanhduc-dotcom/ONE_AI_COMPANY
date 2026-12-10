"""ONE-087 (ADR-0007 C07): recurring ink plans (process "ink", recurring_p5.py; PROCESSES.md P5).

- recurring_plans: one row per customer x product the business delivers again and again (ink, toner). The
  business's software has contracts but no schedule (deliveries happen when the customer calls), so ONE infers
  the cycle from the synced order history and suggests a plan; the owner confirms it once (status active), may
  correct the cycle (basis owner) or pause/dismiss it. Never deleted; ONE never writes back to the source.
"""
from alembic import op

revision = "053_recurring_plans"
down_revision = "052_quotes"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    CREATE TABLE recurring_plans (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      customer_id uuid NOT NULL, product_id uuid NOT NULL,
      cycle_days smallint NOT NULL CHECK (cycle_days BETWEEN 3 AND 365),
      quantity numeric(14,3) NOT NULL CHECK (quantity > 0),
      last_order_on date NOT NULL, next_due date NOT NULL,
      orders_seen integer NOT NULL CHECK (orders_seen >= 0),
      spread_pct smallint CHECK (spread_pct BETWEEN 0 AND 1000),
      status varchar(20) NOT NULL DEFAULT 'suggested' CHECK (status IN ('suggested', 'active', 'paused', 'dismissed')),
      basis varchar(20) NOT NULL DEFAULT 'inferred' CHECK (basis IN ('inferred', 'owner')),
      updated_by uuid, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
      version integer NOT NULL DEFAULT 1,
      UNIQUE (organization_id, customer_id, product_id),
      FOREIGN KEY (organization_id, updated_by) REFERENCES memberships(organization_id, user_id)
    );
    CREATE INDEX recurring_plans_due ON recurring_plans (organization_id, status, next_due);
    ALTER TABLE recurring_plans ENABLE ROW LEVEL SECURITY;
    ALTER TABLE recurring_plans FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON recurring_plans USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER recurring_plans_no_delete BEFORE DELETE ON recurring_plans FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER recurring_plans_no_truncate BEFORE TRUNCATE ON recurring_plans
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER recurring_plans_version BEFORE UPDATE ON recurring_plans FOR EACH ROW EXECUTE FUNCTION versioned_row();
    REVOKE ALL ON recurring_plans FROM PUBLIC, one_app;
    GRANT SELECT ON recurring_plans TO one_app;
    GRANT INSERT (id, organization_id, customer_id, product_id, cycle_days, quantity, last_order_on, next_due, orders_seen,
      spread_pct, status) ON recurring_plans TO one_app;
    GRANT UPDATE (cycle_days, quantity, last_order_on, next_due, orders_seen, spread_pct, status, basis, updated_by,
      updated_at, version) ON recurring_plans TO one_app;
    """)


def downgrade():
    op.execute("""
    ALTER TABLE recurring_plans NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE cases NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM recurring_plans) OR EXISTS (SELECT 1 FROM cases WHERE process_key = 'ink') THEN
        RAISE EXCEPTION 'recurring plans would be lost';
      END IF;
    END $$;
    ALTER TABLE cases FORCE ROW LEVEL SECURITY;
    DROP TABLE recurring_plans;
    """)

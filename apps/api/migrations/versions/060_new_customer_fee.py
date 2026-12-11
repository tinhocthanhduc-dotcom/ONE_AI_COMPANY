"""ONE-104: fee per new customer and "no new customer, no monthly fee" (PRICING, §83).

- `new_customer_reviews` (every organization): the client's owner approves, once per closed month, the list of new
  customers ONE counted (inquiries with `counted_new`, first order in that month, Vietnam date), optionally leaving
  some out with a note. Written once, never changed: it is the basis of ONE's fee.
- `ledger_new_customer_months` (ONE organization): what ONE read from that approval for one subscription and month,
  and the arrears invoice drafted from it (plan price + approved new customers × fee, the fee on one subscription
  per customer and month). No invoice when no new customer was approved: that month's plan price is not charged.
  Written once by the billing round.
"""
from alembic import op

revision = "060_new_customer_fee"
down_revision = "059_ad_plans"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def _guard(table):
    return f"""
    ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
    ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON {table} USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER {table}_no_update BEFORE UPDATE ON {table} FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    REVOKE ALL ON {table} FROM PUBLIC, one_app;
    GRANT SELECT ON {table} TO one_app;
    """


def upgrade():
    op.execute(f"""
    CREATE TABLE new_customer_reviews (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      month date NOT NULL CHECK (extract(day FROM month) = 1),
      counted integer NOT NULL CHECK (counted BETWEEN 0 AND 100000),
      excluded_ids uuid[] NOT NULL DEFAULT '{{}}',
      approved integer NOT NULL,
      note varchar(300) NOT NULL DEFAULT '',
      approved_by uuid NOT NULL, approved_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, month),
      UNIQUE (organization_id, id),
      CHECK (cardinality(excluded_ids) <= counted),
      CHECK (approved = counted - cardinality(excluded_ids)),
      CHECK (cardinality(excluded_ids) = 0 OR btrim(note) <> ''),
      FOREIGN KEY (organization_id, approved_by) REFERENCES memberships(organization_id, user_id)
    );
    {_guard("new_customer_reviews")}
    GRANT INSERT (id, organization_id, month, counted, excluded_ids, approved, note, approved_by)
      ON new_customer_reviews TO one_app;

    CREATE TABLE ledger_new_customer_months (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      customer_id uuid NOT NULL, subscription_id uuid NOT NULL,
      period_month date NOT NULL CHECK (extract(day FROM period_month) = 1),
      counted integer NOT NULL CHECK (counted >= 0),
      excluded integer NOT NULL CHECK (excluded >= 0 AND excluded <= counted),
      approved integer NOT NULL CHECK (approved = counted - excluded),
      fee_count integer NOT NULL CHECK (fee_count = 0 OR fee_count = approved),
      fee_each_minor bigint NOT NULL CHECK (fee_each_minor BETWEEN 0 AND 100000000),
      plan_minor bigint NOT NULL CHECK (plan_minor BETWEEN 0 AND 1000000000000),
      invoice_id uuid,
      approved_at timestamptz NOT NULL,
      created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, subscription_id, period_month),
      CHECK ((approved = 0) = (invoice_id IS NULL)),
      FOREIGN KEY (organization_id, customer_id) REFERENCES ledger_customers(organization_id, id),
      FOREIGN KEY (organization_id, subscription_id) REFERENCES ledger_subscriptions(organization_id, id),
      FOREIGN KEY (organization_id, invoice_id) REFERENCES ledger_invoices(organization_id, id)
    );
    -- The fee is charged once per customer and month, on one of its subscriptions (a customer can have two).
    CREATE UNIQUE INDEX ledger_new_customer_months_fee_once ON ledger_new_customer_months
      (organization_id, customer_id, period_month) WHERE fee_count > 0;
    {_guard("ledger_new_customer_months")}
    GRANT INSERT (id, organization_id, customer_id, subscription_id, period_month, counted, excluded, approved,
      fee_count, fee_each_minor, plan_minor, invoice_id, approved_at) ON ledger_new_customer_months TO one_app;
    """)


def downgrade():
    op.execute("""
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM new_customer_reviews) OR EXISTS (SELECT 1 FROM ledger_new_customer_months) THEN
        RAISE EXCEPTION 'new customer approvals would be lost';
      END IF;
    END $$;
    DROP TABLE ledger_new_customer_months;
    DROP TABLE new_customer_reviews;
    """)

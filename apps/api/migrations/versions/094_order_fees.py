"""ONE-171: marketplace fees of each order, for the shop's real profit (Founder 17/12/2026: "báo cáo lãi thật sau phí
sàn").

- biz_order_fees: one row per order and basis, written by the sync service from the marketplace files:
  'estimate' from the order export (Shopee lists Phí cố định, Phí Dịch Vụ, Phí xử lý giao dịch on each order) and
  'settled' from the marketplace's income / settlement export (what was actually paid out), when the shop uploads it.
  A settled row wins over the estimate in the profit report. Amounts only, no names; the row goes with its order.
"""
from alembic import op

revision = "094_order_fees"
down_revision = "093_stock_moves"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
BIZ_OLD = ("biz_products, biz_customers, biz_orders, biz_order_lines, biz_inventory, biz_receivables, biz_search_terms, "
       "biz_post_metrics, biz_reviews, biz_conversations, biz_quotes, biz_receipts, biz_service_tickets, "
       "biz_ink_calls, biz_contracts, biz_equipment, biz_order_recipients")


def _grant_one_sync(biz):
    return r"""
    CREATE OR REPLACE FUNCTION grant_one_sync() RETURNS void LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
    BEGIN
      IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'one_sync') THEN
        RETURN;
      END IF;
      GRANT USAGE ON SCHEMA public TO one_sync;
      GRANT SELECT, INSERT, UPDATE, DELETE ON """ + biz + r""" TO one_sync;
      GRANT SELECT ON data_sources TO one_sync;
      GRANT UPDATE (status, verified_at, last_synced_at, updated_at) ON data_sources TO one_sync;
      GRANT SELECT, INSERT ON sync_runs TO one_sync;
      GRANT UPDATE (status, started_at, finished_at, lease_owner, lease_expires_at, rows_received, rows_written,
                    rows_skipped, error_code, skip_reasons) ON sync_runs TO one_sync;
      GRANT INSERT ON audit_events TO one_sync;
      GRANT SELECT ON source_files TO one_sync;
      GRANT EXECUTE ON FUNCTION sync_due() TO one_sync;
      GRANT EXECUTE ON FUNCTION sync_purge_due() TO one_sync;
      GRANT SELECT, INSERT, DELETE ON source_comparisons TO one_sync;
    END $$;
    REVOKE ALL ON FUNCTION grant_one_sync() FROM PUBLIC;
    """


def upgrade():
    op.execute(f"""
    CREATE TABLE biz_order_fees (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      source_id uuid NOT NULL, order_id uuid NOT NULL,
      basis varchar(10) NOT NULL CHECK (basis IN ('estimate', 'settled')),
      fee_minor bigint NOT NULL CHECK (fee_minor BETWEEN 0 AND 1000000000000),
      payout_minor bigint CHECK (payout_minor IS NULL OR payout_minor BETWEEN -1000000000000 AND 1000000000000),
      parts jsonb NOT NULL DEFAULT '{{}}'::jsonb
        CHECK (jsonb_typeof(parts) = 'object' AND pg_column_size(parts) <= 1024),
      settled_at timestamptz,
      synced_at timestamptz NOT NULL DEFAULT now(),
      CHECK (basis = 'settled' OR (payout_minor IS NULL AND settled_at IS NULL)),
      UNIQUE (organization_id, id), UNIQUE (organization_id, order_id, basis),
      FOREIGN KEY (organization_id, source_id) REFERENCES data_sources(organization_id, id),
      FOREIGN KEY (organization_id, order_id) REFERENCES biz_orders(organization_id, id) ON DELETE CASCADE
    );
    REVOKE ALL ON biz_order_fees FROM PUBLIC, one_app;
    GRANT SELECT ON biz_order_fees TO one_app;
    ALTER TABLE biz_order_fees ENABLE ROW LEVEL SECURITY;
    ALTER TABLE biz_order_fees FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON biz_order_fees USING ({TENANT}) WITH CHECK ({TENANT});
    """ + _grant_one_sync(BIZ_OLD + ", biz_order_fees") + "SELECT grant_one_sync();")


def downgrade():
    op.execute("""
    ALTER TABLE biz_order_fees NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM biz_order_fees) THEN
        RAISE EXCEPTION 'order fees would be lost';
      END IF;
    END $$;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'one_sync') THEN
        REVOKE ALL ON biz_order_fees FROM one_sync;
      END IF;
    END $$;
    DROP TABLE biz_order_fees;
    """ + _grant_one_sync(BIZ_OLD) + "SELECT grant_one_sync();")

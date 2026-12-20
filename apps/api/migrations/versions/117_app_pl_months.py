"""ONE-205 (ADR-0009 chỗ 2): the month's profit and loss as the business app keeps it.

Founder 20/12/2026 ("Chốt, dọn lần lượt 1→7"): profit has one source. When an organization has its own management
app (THANHDUC-APP), the app's monthly P&L (gross profit after cost of goods, then payroll, expenses, stock losses and
adjustments, then the owner's salary) is the figure; ONE reads it and shows it with its source, never computes it
again. ONE's own `profit` (ONE-171, revenue - marketplace fees - cost of goods) stays for marketplace shops.

- New app-only entity `pl_months`, filled only by the app API source (thanhduc_api, mode primary) from
  GET /one/v1/pl-monthly: one row per month, external id "YYYY-MM".
- biz_pl_months: whole đồng; revenue and cost are not negative, the profit lines may be. No group names, no
  per-person pay: only totals.
"""
import migration_sql
from alembic import op

revision = "117_app_pl_months"
down_revision = "116_targets_read"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
ENTITIES_OLD = ("'products', 'customers', 'orders', 'order_lines', 'inventory', 'receivables', 'search_terms', "
                "'post_metrics', 'reviews', 'conversations', 'quotes', 'receipts', 'service_tickets', "
                "'ink_calls', 'contracts', 'equipment'")
API_OLD = ("'products', 'customers', 'orders', 'inventory', 'receivables', 'quotes', 'receipts', 'service_tickets', "
           "'ink_calls', 'contracts', 'equipment'")
APP_ONLY_OLD = "'ink_calls', 'contracts', 'equipment'"
NEW = "'pl_months'"
BIZ_OLD = ("biz_products, biz_customers, biz_orders, biz_order_lines, biz_inventory, biz_receivables, biz_search_terms, "
           "biz_post_metrics, biz_reviews, biz_conversations, biz_quotes, biz_receipts, biz_service_tickets, "
           "biz_ink_calls, biz_contracts, biz_equipment, biz_order_recipients, biz_order_fees")
MONEY = "BETWEEN -1000000000000 AND 1000000000000"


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


def _constraints(api, app_only, entities):
    return f"""
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_entity_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_entity_check CHECK (entity IN ({entities}));
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_thanhduc_api_shape;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_thanhduc_api_shape CHECK (kind <> 'thanhduc_api' OR (
      entity IN ({api})
      AND source_ref IS NULL AND config->>'mode' IN ('compare', 'primary')
      AND (entity NOT IN ({app_only}) OR config->>'mode' = 'primary')
      AND (status = 'deleted' OR secret_ciphertext IS NOT NULL)));
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_app_only_entities;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_app_only_entities CHECK (
      entity NOT IN ({app_only}) OR kind IN ('thanhduc_api', 'fake'));
    """


def upgrade():
    op.execute(_constraints(f"{API_OLD}, {NEW}", f"{APP_ONLY_OLD}, {NEW}", f"{ENTITIES_OLD}, {NEW}"))
    op.execute(f"""
    CREATE TABLE biz_pl_months (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      source_id uuid NOT NULL, external_id varchar(200) NOT NULL CHECK (external_id ~ '^20[0-9]{{2}}-(0[1-9]|1[0-2])$'),
      month date NOT NULL CHECK (extract(day FROM month) = 1),
      revenue_minor bigint NOT NULL CHECK (revenue_minor {MONEY}),
      cost_minor bigint CHECK (cost_minor {MONEY}),
      gross_minor bigint NOT NULL CHECK (gross_minor {MONEY}),
      payroll_minor bigint CHECK (payroll_minor {MONEY}),
      expenses_minor bigint CHECK (expenses_minor {MONEY}),
      other_minor bigint CHECK (other_minor {MONEY}),
      before_owner_minor bigint CHECK (before_owner_minor {MONEY}),
      owner_salary_minor bigint CHECK (owner_salary_minor {MONEY}),
      net_minor bigint NOT NULL CHECK (net_minor {MONEY}),
      cash_net_minor bigint CHECK (cash_net_minor {MONEY}),
      as_of timestamptz,
      synced_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, id), UNIQUE (organization_id, source_id, external_id),
      FOREIGN KEY (organization_id, source_id) REFERENCES data_sources(organization_id, id)
    );
    CREATE INDEX biz_pl_months_month ON biz_pl_months (organization_id, month);
    REVOKE ALL ON biz_pl_months FROM PUBLIC, one_app;
    GRANT SELECT ON biz_pl_months TO one_app;
    ALTER TABLE biz_pl_months ENABLE ROW LEVEL SECURITY;
    ALTER TABLE biz_pl_months FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON biz_pl_months USING ({TENANT}) WITH CHECK ({TENANT});
    """ + _grant_one_sync(BIZ_OLD + ", biz_pl_months") + "SELECT grant_one_sync();")
    # A platform reset empties it too (tenant_tables.RESET, migration 102's platform_reset_tables).
    migration_sql.change_reset_tables(op, add={"biz_pl_months"})


def downgrade():
    migration_sql.change_reset_tables(op, drop={"biz_pl_months"})
    op.execute(f"""
    ALTER TABLE data_sources NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM data_sources WHERE entity IN ({NEW})) THEN
        RAISE EXCEPTION 'app profit and loss sources would be lost';
      END IF;
    END $$;
    ALTER TABLE data_sources FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'one_sync') THEN
        REVOKE ALL ON biz_pl_months FROM one_sync;
      END IF;
    END $$;
    DROP TABLE biz_pl_months;
    """ + _grant_one_sync(BIZ_OLD) + "SELECT grant_one_sync();")
    op.execute(_constraints(API_OLD, APP_ONLY_OLD, ENTITIES_OLD))

"""ONE-226 (PROCESSES.md P7): stock running out becomes a purchase proposal the owner approves.

- The app API stock source (thanhduc_api, inventory, mode primary) also reads the app's purchase orders and what is
  owed to each supplier; the service ticket source keeps the goods used on each ticket. Same sources, same key: no new
  entity, so nothing to connect. Tables biz_purchase_orders, biz_purchase_lines, biz_payables, biz_service_lines;
  biz_inventory gets `reserved` and `min_level`. No tax code, note or staff name; a phone number in a supplier's name
  is masked by sync.
- restock_lists: append-only versions of the list on a "Nhập hàng" case (process "restock"): what ONE suggested and
  what the owner approved. ONE orders nothing and sends nothing.
- restock_due_organizations(): active organizations with a live stock source, for the worker.
"""
import migration_sql
from alembic import op

revision = "126_restock"
down_revision = "125_auto_zalo"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
TABLES = ("biz_purchase_orders", "biz_purchase_lines", "biz_payables", "biz_service_lines")
BIZ_OLD = ("biz_products, biz_customers, biz_orders, biz_order_lines, biz_inventory, biz_receivables, biz_search_terms, "
           "biz_post_metrics, biz_reviews, biz_conversations, biz_quotes, biz_receipts, biz_service_tickets, "
           "biz_ink_calls, biz_contracts, biz_equipment, biz_order_recipients, biz_order_fees, biz_pl_months")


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


def _biz(table, columns):
    return f"""
    CREATE TABLE {table} (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      source_id uuid NOT NULL, external_id varchar(200) NOT NULL CHECK (length(external_id) > 0),
      {columns},
      synced_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, id), UNIQUE (organization_id, source_id, external_id),
      FOREIGN KEY (organization_id, source_id) REFERENCES data_sources(organization_id, id)
    );
    REVOKE ALL ON {table} FROM PUBLIC, one_app;
    GRANT SELECT ON {table} TO one_app;
    ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
    ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON {table} USING ({TENANT}) WITH CHECK ({TENANT});
    """


def upgrade():
    op.execute("""
    ALTER TABLE biz_inventory ADD COLUMN reserved numeric(14,3) CHECK (reserved >= 0),
      ADD COLUMN min_level numeric(14,3) CHECK (min_level >= 0);
    """)
    op.execute(_biz("biz_purchase_orders", """number varchar(40), supplier_ref varchar(200), supplier_name varchar(300),
      status varchar(10) CHECK (status IN ('draft', 'ordered', 'partial', 'received', 'cancelled')),
      ordered_on date, expected_on date, first_receipt_on date, source_created_at timestamptz,
      total_minor bigint CHECK (total_minor >= 0)"""))
    op.execute(_biz("biz_purchase_lines", """purchase_id uuid NOT NULL, product_id uuid,
      quantity numeric(14,3) NOT NULL CHECK (quantity >= 0), received numeric(14,3) NOT NULL DEFAULT 0 CHECK (received >= 0),
      unit_cost_minor bigint CHECK (unit_cost_minor >= 0),
      FOREIGN KEY (organization_id, purchase_id) REFERENCES biz_purchase_orders(organization_id, id) ON DELETE CASCADE,
      FOREIGN KEY (organization_id, product_id) REFERENCES biz_products(organization_id, id)"""))
    op.execute(_biz("biz_payables", "supplier_name varchar(300), remaining_minor bigint NOT NULL"))
    op.execute(_biz("biz_service_lines", """ticket_id uuid NOT NULL, product_id uuid,
      quantity numeric(14,3) NOT NULL CHECK (quantity >= 0),
      FOREIGN KEY (organization_id, ticket_id) REFERENCES biz_service_tickets(organization_id, id) ON DELETE CASCADE,
      FOREIGN KEY (organization_id, product_id) REFERENCES biz_products(organization_id, id)"""))
    op.execute("""
    CREATE INDEX biz_purchase_orders_supplier ON biz_purchase_orders (organization_id, supplier_ref, ordered_on);
    CREATE INDEX biz_purchase_lines_purchase ON biz_purchase_lines (organization_id, purchase_id);
    CREATE INDEX biz_purchase_lines_product ON biz_purchase_lines (organization_id, product_id) WHERE product_id IS NOT NULL;
    CREATE INDEX biz_service_lines_ticket ON biz_service_lines (organization_id, ticket_id);
    CREATE INDEX biz_service_lines_product ON biz_service_lines (organization_id, product_id) WHERE product_id IS NOT NULL;
    """ + _grant_one_sync(BIZ_OLD + ", " + ", ".join(TABLES)) + f"""SELECT grant_one_sync();
    CREATE TABLE restock_lists (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      case_id uuid NOT NULL,
      kind varchar(10) NOT NULL CHECK (kind IN ('suggested', 'approved')),
      supplier_name varchar(300),
      lines jsonb NOT NULL CHECK (jsonb_typeof(lines) = 'array' AND jsonb_array_length(lines) BETWEEN 1 AND 30),
      total_minor bigint NOT NULL CHECK (total_minor BETWEEN 0 AND 1000000000000000),
      unpriced integer NOT NULL DEFAULT 0 CHECK (unpriced BETWEEN 0 AND 30),
      note varchar(500) NOT NULL DEFAULT '',
      created_by uuid, created_at timestamptz NOT NULL DEFAULT now(),
      CHECK ((kind = 'approved') = (created_by IS NOT NULL)),
      FOREIGN KEY (organization_id, case_id) REFERENCES cases(organization_id, id),
      FOREIGN KEY (organization_id, created_by) REFERENCES memberships(organization_id, user_id)
    );
    CREATE INDEX restock_lists_case ON restock_lists (organization_id, case_id, created_at);
    ALTER TABLE restock_lists ENABLE ROW LEVEL SECURITY;
    ALTER TABLE restock_lists FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON restock_lists USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER restock_lists_no_update BEFORE UPDATE ON restock_lists FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER restock_lists_no_delete BEFORE DELETE ON restock_lists FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER restock_lists_no_truncate BEFORE TRUNCATE ON restock_lists
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    REVOKE ALL ON restock_lists FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON restock_lists TO one_app;

    CREATE FUNCTION restock_due_organizations() RETURNS TABLE(organization_id uuid)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT DISTINCT o.id FROM public.organizations o
      JOIN public.data_sources d ON d.organization_id = o.id
      WHERE o.status = 'active' AND o.deleted_at IS NULL
        AND d.entity = 'inventory' AND d.status = 'active' AND d.deleted_at IS NULL
    $$;
    REVOKE ALL ON FUNCTION restock_due_organizations() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION restock_due_organizations() TO one_app;
    """)
    migration_sql.change_reset_tables(op, add={*TABLES, "restock_lists"})


def downgrade():
    # The synced tables are copies of the app's data and go; the owner's decisions must not.
    op.execute("""
    ALTER TABLE cases NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM cases WHERE process_key = 'restock') THEN
        RAISE EXCEPTION 'restock cases would lose their process';
      END IF;
    END $$;
    ALTER TABLE cases FORCE ROW LEVEL SECURITY;
    """)
    migration_sql.change_reset_tables(op, drop={*TABLES, "restock_lists"})
    op.execute("""
    DROP FUNCTION restock_due_organizations();
    DROP TABLE restock_lists;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'one_sync') THEN
        REVOKE ALL ON biz_purchase_orders, biz_purchase_lines, biz_payables, biz_service_lines FROM one_sync;
      END IF;
    END $$;
    DROP TABLE biz_service_lines, biz_payables, biz_purchase_lines, biz_purchase_orders;
    ALTER TABLE biz_inventory DROP COLUMN min_level, DROP COLUMN reserved;
    """ + _grant_one_sync(BIZ_OLD) + "SELECT grant_one_sync();")

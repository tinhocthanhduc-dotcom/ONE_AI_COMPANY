"""ONE-123 (issue #263): read a business app's own data API (/one/v1 of THANHDUC-APP) instead of its database views.

- New source kind `thanhduc_api`: config {host, port, mode}; the app key (tdai_...) is the sealed secret. One source per
  entity, like postgres_ro. mode "compare" (default) reads and compares with the primary source of the entity and writes
  nothing to biz_*; mode "primary" writes like any source.
- New canonical entities `receipts` (Báo thu: payments recorded against an order, a service ticket or an opening debt)
  and `service_tickets` (repair/service tickets that carry money), tables biz_receipts and biz_service_tickets.
- source_comparisons: one row per compare run and entity (counts, summed figure, up to 10 external ids per kind of
  difference and the names of differing fields; never values). one_sync inserts, one_app reads.
"""
from alembic import op

revision = "069_thanhduc_api"
down_revision = "067_staff_targets"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
KINDS_OLD = ("'google_sheets', 'xlsx_upload', 'fake', 'gsc', 'kiotviet', 'sapo', 'facebook_page', 'google_business', "
             "'facebook_messenger', 'postgres_ro'")
ENTITIES_OLD = ("'products', 'customers', 'orders', 'order_lines', 'inventory', 'receivables', 'search_terms', "
                "'post_metrics', 'reviews', 'conversations', 'quotes'")
BIZ = ("biz_products, biz_customers, biz_orders, biz_order_lines, biz_inventory, biz_receivables, biz_search_terms, "
       "biz_post_metrics, biz_reviews, biz_conversations, biz_quotes")


def _grant_one_sync(biz, extra=""):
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
      """ + extra + r"""
    END $$;
    REVOKE ALL ON FUNCTION grant_one_sync() FROM PUBLIC;
    """


def _rls(table):
    return f"""
    REVOKE ALL ON {table} FROM PUBLIC, one_app;
    GRANT SELECT ON {table} TO one_app;
    ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
    ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON {table} USING ({TENANT}) WITH CHECK ({TENANT});
    """


def _biz(table, columns):
    return f"""
    CREATE TABLE {table} (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      source_id uuid NOT NULL, external_id varchar(200) NOT NULL CHECK (length(external_id) > 0),
      customer_id uuid, number varchar(40),
      {columns},
      synced_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, id), UNIQUE (organization_id, source_id, external_id),
      FOREIGN KEY (organization_id, source_id) REFERENCES data_sources(organization_id, id),
      FOREIGN KEY (organization_id, customer_id) REFERENCES biz_customers(organization_id, id)
    );
    CREATE INDEX {table}_customer ON {table} (organization_id, customer_id) WHERE customer_id IS NOT NULL;
    """ + _rls(table)


def upgrade():
    op.execute(f"""
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_kind_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_kind_check CHECK (kind IN ({KINDS_OLD}, 'thanhduc_api'));
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_entity_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_entity_check
      CHECK (entity IN ({ENTITIES_OLD}, 'receipts', 'service_tickets'));
    -- The connection lives in config, the app key in the sealed secret; orders carry their lines (no order_lines source).
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_thanhduc_api_shape CHECK (kind <> 'thanhduc_api' OR (
      entity IN ('products', 'customers', 'orders', 'inventory', 'receivables', 'quotes', 'receipts', 'service_tickets')
      AND source_ref IS NULL AND config->>'mode' IN ('compare', 'primary')
      AND (status = 'deleted' OR secret_ciphertext IS NOT NULL)));
    """)
    op.execute(_biz("biz_receipts", """received_on date NOT NULL,
      amount_minor bigint NOT NULL CHECK (amount_minor >= 0),
      status varchar(12) CHECK (status IS NULL OR status IN ('pending', 'confirmed', 'rejected', 'cancelled')),
      method varchar(50),
      source_type varchar(20) CHECK (source_type IS NULL OR source_type IN ('order', 'service_ticket', 'opening_debt')),
      source_external_id varchar(200), decided_at timestamptz"""))
    op.execute(_biz("biz_service_tickets", """kind varchar(50), opened_at timestamptz NOT NULL,
      status varchar(12) CHECK (status IS NULL OR status IN ('open', 'completed', 'failed', 'cancelled')),
      priced_at timestamptz, completed_at timestamptz,
      total_minor bigint CHECK (total_minor IS NULL OR total_minor >= 0),
      vat_minor bigint CHECK (vat_minor IS NULL OR vat_minor >= 0),
      receivable_minor bigint CHECK (receivable_minor IS NULL OR receivable_minor >= 0)"""))
    op.execute(f"""
    CREATE TABLE source_comparisons (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      source_id uuid NOT NULL, sync_run_id uuid NOT NULL,
      entity text NOT NULL CHECK (entity IN ('products', 'customers', 'orders', 'order_lines', 'inventory', 'receivables',
                                             'quotes', 'receipts', 'service_tickets')),
      api_rows integer NOT NULL CHECK (api_rows >= 0),
      primary_rows integer CHECK (primary_rows IS NULL OR primary_rows >= 0),
      only_api integer NOT NULL CHECK (only_api >= 0), only_primary integer NOT NULL CHECK (only_primary >= 0),
      mismatched integer NOT NULL CHECK (mismatched >= 0),
      api_sum numeric(24,3) NOT NULL, primary_sum numeric(24,3),
      samples jsonb NOT NULL CHECK (jsonb_typeof(samples) = 'object' AND pg_column_size(samples) <= 8192),
      created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, id),
      FOREIGN KEY (organization_id, source_id) REFERENCES data_sources(organization_id, id),
      FOREIGN KEY (organization_id, sync_run_id) REFERENCES sync_runs(organization_id, id)
    );
    CREATE INDEX source_comparisons_source_time ON source_comparisons (organization_id, source_id, created_at);
    {_rls("source_comparisons")}
    """ + _grant_one_sync(BIZ + ", biz_receipts, biz_service_tickets",
                          "GRANT SELECT, INSERT, DELETE ON source_comparisons TO one_sync;") + "SELECT grant_one_sync();")


def downgrade():
    op.execute("""
    ALTER TABLE data_sources NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM data_sources WHERE kind = 'thanhduc_api' OR entity IN ('receipts', 'service_tickets')) THEN
        RAISE EXCEPTION 'app API sources or receipts/service ticket sources would be lost';
      END IF;
    END $$;
    ALTER TABLE data_sources FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'one_sync') THEN
        REVOKE ALL ON biz_receipts, biz_service_tickets, source_comparisons FROM one_sync;
      END IF;
    END $$;
    DROP TABLE source_comparisons;
    DROP TABLE biz_service_tickets;
    DROP TABLE biz_receipts;
    """ + _grant_one_sync(BIZ) + f"""
    SELECT grant_one_sync();
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_thanhduc_api_shape;
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_entity_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_entity_check CHECK (entity IN ({ENTITIES_OLD}));
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_kind_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_kind_check CHECK (kind IN ({KINDS_OLD}));
    """)

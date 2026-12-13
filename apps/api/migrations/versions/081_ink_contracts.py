"""ONE-154: ink calls, ink contracts and printers at customers from the sales app (Founder 13/12/2026 15:20 VN,
"Nhắc mực đúng khách").

- New canonical entities, filled only by the app API source (thanhduc_api, mode primary; nothing to compare with):
  `ink_calls` (a staff member called a customer about ink: result dat_muc | hen_lai | khong_nghe | con_muc |
  chuyen_noi_khac), `contracts` (periodic ink contracts: sent | active | stopped, apply_until) and `equipment`
  (a printer at a customer: serial as external id, model, warranty/support dates). Tables biz_ink_calls,
  biz_contracts, biz_equipment. No note, contact person, address or staff name is kept.
- P1 (repurchase_p1.py) uses them: a customer called recently, who said "còn mực" or "chuyển nơi khác", or who has an
  active contract, gets no "Khách đến hạn mua lại" case; an open case closes when the app records such a call.
"""
from alembic import op

revision = "081_ink_contracts"
down_revision = "080_app_outbox"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
KINDS = ("'google_sheets', 'xlsx_upload', 'fake', 'gsc', 'kiotviet', 'sapo', 'facebook_page', 'google_business', "
         "'facebook_messenger', 'postgres_ro', 'thanhduc_api'")
ENTITIES_OLD = ("'products', 'customers', 'orders', 'order_lines', 'inventory', 'receivables', 'search_terms', "
                "'post_metrics', 'reviews', 'conversations', 'quotes', 'receipts', 'service_tickets'")
API_OLD = "'products', 'customers', 'orders', 'inventory', 'receivables', 'quotes', 'receipts', 'service_tickets'"
NEW = "'ink_calls', 'contracts', 'equipment'"
BIZ_OLD = ("biz_products, biz_customers, biz_orders, biz_order_lines, biz_inventory, biz_receivables, biz_search_terms, "
           "biz_post_metrics, biz_reviews, biz_conversations, biz_quotes, biz_receipts, biz_service_tickets")
BIZ_NEW = BIZ_OLD + ", biz_ink_calls, biz_contracts, biz_equipment"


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


def _rls(table):
    return f"""
    REVOKE ALL ON {table} FROM PUBLIC, one_app;
    GRANT SELECT ON {table} TO one_app;
    ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
    ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON {table} USING ({TENANT}) WITH CHECK ({TENANT});
    """


def _biz(table, columns, extra_fk=""):
    return f"""
    CREATE TABLE {table} (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      source_id uuid NOT NULL, external_id varchar(200) NOT NULL CHECK (length(external_id) > 0),
      customer_id uuid,
      {columns},
      synced_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, id), UNIQUE (organization_id, source_id, external_id),
      FOREIGN KEY (organization_id, source_id) REFERENCES data_sources(organization_id, id),
      FOREIGN KEY (organization_id, customer_id) REFERENCES biz_customers(organization_id, id){extra_fk}
    );
    CREATE INDEX {table}_customer ON {table} (organization_id, customer_id) WHERE customer_id IS NOT NULL;
    """ + _rls(table)


def upgrade():
    op.execute(f"""
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_entity_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_entity_check CHECK (entity IN ({ENTITIES_OLD}, {NEW}));
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_thanhduc_api_shape;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_thanhduc_api_shape CHECK (kind <> 'thanhduc_api' OR (
      entity IN ({API_OLD}, {NEW})
      AND source_ref IS NULL AND config->>'mode' IN ('compare', 'primary')
      AND (entity NOT IN ({NEW}) OR config->>'mode' = 'primary')
      AND (status = 'deleted' OR secret_ciphertext IS NOT NULL)));
    -- Only the app API (or the test kind) fills these entities.
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_app_only_entities CHECK (
      entity NOT IN ({NEW}) OR kind IN ('thanhduc_api', 'fake'));
    """)
    op.execute(_biz("biz_ink_calls", """called_at timestamptz NOT NULL,
      result varchar(20) CHECK (result IS NULL OR result IN ('dat_muc', 'hen_lai', 'khong_nghe', 'con_muc', 'chuyen_noi_khac'))"""))
    op.execute("CREATE INDEX biz_ink_calls_time ON biz_ink_calls (organization_id, customer_id, called_at)")
    op.execute(_biz("biz_contracts", """number varchar(40),
      status varchar(12) CHECK (status IS NULL OR status IN ('sent', 'active', 'stopped')),
      signed_on date, apply_until date, valid_until date, stopped_at timestamptz"""))
    op.execute(_biz("biz_equipment", """product_id uuid, model_name varchar(200),
      warranty_until date, support_until date, active boolean NOT NULL DEFAULT true""",
                    ",\n      FOREIGN KEY (organization_id, product_id) REFERENCES biz_products(organization_id, id)"))
    op.execute(_grant_one_sync(BIZ_NEW) + "SELECT grant_one_sync();")


def downgrade():
    op.execute(f"""
    ALTER TABLE data_sources NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM data_sources WHERE entity IN ({NEW})) THEN
        RAISE EXCEPTION 'ink call, contract or equipment sources would be lost';
      END IF;
    END $$;
    ALTER TABLE data_sources FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'one_sync') THEN
        REVOKE ALL ON biz_ink_calls, biz_contracts, biz_equipment FROM one_sync;
      END IF;
    END $$;
    DROP TABLE biz_equipment;
    DROP TABLE biz_contracts;
    DROP TABLE biz_ink_calls;
    """ + _grant_one_sync(BIZ_OLD) + f"""
    SELECT grant_one_sync();
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_app_only_entities;
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_thanhduc_api_shape;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_thanhduc_api_shape CHECK (kind <> 'thanhduc_api' OR (
      entity IN ({API_OLD})
      AND source_ref IS NULL AND config->>'mode' IN ('compare', 'primary')
      AND (status = 'deleted' OR secret_ciphertext IS NOT NULL)));
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_entity_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_entity_check CHECK (entity IN ({ENTITIES_OLD}));
    """)

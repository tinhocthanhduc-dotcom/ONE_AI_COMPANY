"""ONE-119: each inquiry gets a short code that travels with its quote and order (DATA-CONTRACT §90, Founder 12/12/2026).

The quote is made in the business's own sales software (Founder's choice: ONE opens the software's new-quote page
filled in, and only reads the result back). The link between the two is a short code:

- inquiries.ref = "ONE-" + 8 hex characters of the inquiry id (generated, unique per organization); the sales
  software keeps it on the quote and on the order made from it;
- new canonical entity "quotes" (biz_quotes): external id, number, customer, when, status (draft, sent, accepted,
  rejected, cancelled), total and the inquiry code, read like the other entities (a postgres_ro view, a sheet...);
- orders may carry the inquiry code too (biz_orders.extra.one_ref, no schema change);
- inquiries.matched_by accepts "ref": the first order was found by the code instead of the phone/tax code hash.
"""
from alembic import op

revision = "066_quote_link"
down_revision = "065_web_form_intake"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
BIZ = ("biz_products, biz_customers, biz_orders, biz_order_lines, biz_inventory, biz_receivables, biz_search_terms, "
       "biz_post_metrics, biz_reviews, biz_conversations")
ENTITIES_OLD = ("'products', 'customers', 'orders', 'order_lines', 'inventory', 'receivables', 'search_terms', "
                "'post_metrics', 'reviews', 'conversations'")
PG_OLD = "'products', 'customers', 'orders', 'order_lines', 'inventory', 'receivables'"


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
    END $$;
    REVOKE ALL ON FUNCTION grant_one_sync() FROM PUBLIC;
    """


def upgrade():
    op.execute(f"""
    ALTER TABLE inquiries ADD COLUMN ref varchar(12)
      GENERATED ALWAYS AS ('ONE-' || upper(substr(replace(id::text, '-', ''), 1, 8))) STORED;
    CREATE UNIQUE INDEX inquiries_ref ON inquiries (organization_id, ref);
    ALTER TABLE inquiries DROP CONSTRAINT inquiries_matched_by_check;
    ALTER TABLE inquiries ADD CONSTRAINT inquiries_matched_by_check
      CHECK (matched_by IS NULL OR matched_by IN ('phone', 'tax_code', 'ref'));

    ALTER TABLE data_sources DROP CONSTRAINT data_sources_entity_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_entity_check CHECK (entity IN ({ENTITIES_OLD}, 'quotes'));
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_postgres_ro_shape;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_postgres_ro_shape CHECK (kind <> 'postgres_ro' OR (
      entity IN ({PG_OLD}, 'quotes') AND source_ref IS NULL
      AND (status = 'deleted' OR secret_ciphertext IS NOT NULL)));

    CREATE TABLE biz_quotes (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      source_id uuid NOT NULL, external_id varchar(200) NOT NULL,
      customer_id uuid, number varchar(40),
      quoted_at timestamptz NOT NULL,
      status varchar(12) CHECK (status IS NULL OR status IN ('draft', 'sent', 'accepted', 'rejected', 'cancelled')),
      total_minor bigint NOT NULL CHECK (total_minor >= 0),
      one_ref varchar(12) CHECK (one_ref IS NULL OR one_ref ~ '^ONE-[0-9A-F]{{8}}$'),
      synced_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, id), UNIQUE (organization_id, source_id, external_id),
      FOREIGN KEY (organization_id, source_id) REFERENCES data_sources(organization_id, id),
      FOREIGN KEY (organization_id, customer_id) REFERENCES biz_customers(organization_id, id)
    );
    CREATE INDEX biz_quotes_ref ON biz_quotes (organization_id, one_ref) WHERE one_ref IS NOT NULL;
    REVOKE ALL ON biz_quotes FROM PUBLIC, one_app;
    GRANT SELECT ON biz_quotes TO one_app;
    ALTER TABLE biz_quotes ENABLE ROW LEVEL SECURITY;
    ALTER TABLE biz_quotes FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON biz_quotes USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE INDEX biz_orders_one_ref ON biz_orders (organization_id, (extra->>'one_ref')) WHERE extra ? 'one_ref';
    ALTER TABLE web_form_status ADD COLUMN hour_start timestamptz,
      ADD COLUMN hour_created integer NOT NULL DEFAULT 0 CHECK (hour_created >= 0);
    """ + _grant_one_sync(BIZ + ", biz_quotes") + "SELECT grant_one_sync();")


def downgrade():
    op.execute(f"""
    ALTER TABLE data_sources NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE inquiries NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM data_sources WHERE entity = 'quotes')
         OR EXISTS (SELECT 1 FROM inquiries WHERE matched_by = 'ref') THEN
        RAISE EXCEPTION 'quote sources or inquiries matched by code would be lost';
      END IF;
    END $$;
    ALTER TABLE data_sources FORCE ROW LEVEL SECURITY;
    ALTER TABLE inquiries FORCE ROW LEVEL SECURITY;
    DROP INDEX biz_orders_one_ref;
    ALTER TABLE web_form_status DROP COLUMN hour_created, DROP COLUMN hour_start;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'one_sync') THEN
        REVOKE ALL ON biz_quotes FROM one_sync;
      END IF;
    END $$;
    DROP TABLE biz_quotes;
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_postgres_ro_shape;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_postgres_ro_shape CHECK (kind <> 'postgres_ro' OR (
      entity IN ({PG_OLD}) AND source_ref IS NULL AND (status = 'deleted' OR secret_ciphertext IS NOT NULL)));
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_entity_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_entity_check CHECK (entity IN ({ENTITIES_OLD}));
    ALTER TABLE inquiries DROP CONSTRAINT inquiries_matched_by_check;
    ALTER TABLE inquiries ADD CONSTRAINT inquiries_matched_by_check
      CHECK (matched_by IS NULL OR matched_by IN ('phone', 'tax_code'));
    DROP INDEX inquiries_ref;
    ALTER TABLE inquiries DROP COLUMN ref;
    """ + _grant_one_sync(BIZ) + "SELECT grant_one_sync();")

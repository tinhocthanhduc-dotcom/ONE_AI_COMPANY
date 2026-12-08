"""Google Search Console source and search terms table (ONE-047, ADR-0006 D4).

New source kind `gsc` filling the new canonical entity `search_terms` (biz_search_terms): one row per
day, query and page with clicks, impressions, CTR and average position. Read by the sync service
with the ONE service account (webmasters.readonly); one_app only reads.
"""
from alembic import op

revision = "028_search_terms"
down_revision = "027_channel_connections"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
BIZ_OLD = "biz_products, biz_customers, biz_orders, biz_order_lines, biz_inventory, biz_receivables"
KINDS_OLD = "'google_sheets', 'xlsx_upload', 'fake'"
ENTITIES_OLD = "'products', 'customers', 'orders', 'order_lines', 'inventory', 'receivables'"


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
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_kind_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_kind_check CHECK (kind IN ({KINDS_OLD}, 'gsc'));
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_entity_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_entity_check CHECK (entity IN ({ENTITIES_OLD}, 'search_terms'));
    -- A GSC source fills search terms only, and search terms come only from GSC (or the test fake).
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_gsc_entity
      CHECK ((kind = 'gsc') = (entity = 'search_terms') OR (kind = 'fake'));

    CREATE TABLE biz_search_terms (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      source_id uuid NOT NULL, external_id varchar(200) NOT NULL CHECK (length(external_id) > 0),
      day date NOT NULL, query varchar(500) NOT NULL, page varchar(1000) NOT NULL,
      clicks integer NOT NULL CHECK (clicks >= 0), impressions integer NOT NULL CHECK (impressions >= 0),
      position numeric(8,2) NOT NULL CHECK (position >= 0),
      extra jsonb NOT NULL DEFAULT '{{}}'::jsonb CHECK (jsonb_typeof(extra) = 'object' AND pg_column_size(extra) <= 4096),
      synced_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, id), UNIQUE (organization_id, source_id, external_id),
      FOREIGN KEY (organization_id, source_id) REFERENCES data_sources(organization_id, id)
    );
    CREATE INDEX biz_search_terms_day ON biz_search_terms (organization_id, day);
    REVOKE ALL ON biz_search_terms FROM PUBLIC, one_app;
    GRANT SELECT ON biz_search_terms TO one_app;
    ALTER TABLE biz_search_terms ENABLE ROW LEVEL SECURITY;
    ALTER TABLE biz_search_terms FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON biz_search_terms USING ({TENANT}) WITH CHECK ({TENANT});
    """ + _grant_one_sync(BIZ_OLD + ", biz_search_terms") + "SELECT grant_one_sync();")


def downgrade():
    op.execute(f"""
    ALTER TABLE biz_search_terms NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE data_sources NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM data_sources WHERE kind = 'gsc' OR entity = 'search_terms') THEN
        RAISE EXCEPTION 'search console sources would be lost';
      END IF;
    END $$;
    ALTER TABLE data_sources FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'one_sync') THEN
        REVOKE ALL ON biz_search_terms FROM one_sync;
      END IF;
    END $$;
    DROP TABLE biz_search_terms;
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_gsc_entity;
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_entity_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_entity_check CHECK (entity IN ({ENTITIES_OLD}));
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_kind_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_kind_check CHECK (kind IN ({KINDS_OLD}));
    """ + _grant_one_sync(BIZ_OLD) + "SELECT grant_one_sync();")

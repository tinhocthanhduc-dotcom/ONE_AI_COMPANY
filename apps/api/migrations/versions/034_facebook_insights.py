"""Facebook Page read source and post metrics table (ONE-050 PR2, ADR-0006 D3, D4, D5).

New source kind `facebook_page` filling the new canonical entity `post_metrics` (biz_post_metrics):
one row per post of the Page in the last 90 days with reactions, comments, shares and, while Graph
still serves them, views (post_media_view) and clicks (post_clicks). The read token is sealed with the
source key (only the sync service opens it), apart from the posting token of the channel (D3).
"""
from alembic import op

revision = "034_facebook_insights"
down_revision = "033_bank_feed"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
BIZ_OLD = "biz_products, biz_customers, biz_orders, biz_order_lines, biz_inventory, biz_receivables, biz_search_terms"
KINDS_OLD = "'google_sheets', 'xlsx_upload', 'fake', 'gsc', 'kiotviet', 'sapo'"
ENTITIES_OLD = "'products', 'customers', 'orders', 'order_lines', 'inventory', 'receivables', 'search_terms'"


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
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_kind_check CHECK (kind IN ({KINDS_OLD}, 'facebook_page'));
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_entity_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_entity_check CHECK (entity IN ({ENTITIES_OLD}, 'post_metrics'));
    -- A Facebook source fills post metrics only, post metrics come only from it (or the test fake),
    -- and it always carries its sealed read token.
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_facebook_shape
      CHECK (((kind = 'facebook_page') = (entity = 'post_metrics') OR kind = 'fake')
        AND (kind <> 'facebook_page' OR (source_ref IS NULL AND (status = 'deleted' OR secret_ciphertext IS NOT NULL))));

    CREATE TABLE biz_post_metrics (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      source_id uuid NOT NULL, external_id varchar(200) NOT NULL CHECK (length(external_id) > 0),
      posted_at timestamptz NOT NULL,
      reactions integer NOT NULL CHECK (reactions >= 0), comments integer NOT NULL CHECK (comments >= 0),
      shares integer NOT NULL CHECK (shares >= 0),
      views integer CHECK (views IS NULL OR views >= 0), clicks integer CHECK (clicks IS NULL OR clicks >= 0),
      extra jsonb NOT NULL DEFAULT '{{}}'::jsonb CHECK (jsonb_typeof(extra) = 'object' AND pg_column_size(extra) <= 4096),
      synced_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, id), UNIQUE (organization_id, source_id, external_id),
      FOREIGN KEY (organization_id, source_id) REFERENCES data_sources(organization_id, id)
    );
    CREATE INDEX biz_post_metrics_post ON biz_post_metrics (organization_id, external_id);
    REVOKE ALL ON biz_post_metrics FROM PUBLIC, one_app;
    GRANT SELECT ON biz_post_metrics TO one_app;
    ALTER TABLE biz_post_metrics ENABLE ROW LEVEL SECURITY;
    ALTER TABLE biz_post_metrics FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON biz_post_metrics USING ({TENANT}) WITH CHECK ({TENANT});
    """ + _grant_one_sync(BIZ_OLD + ", biz_post_metrics") + "SELECT grant_one_sync();")


def downgrade():
    op.execute(f"""
    ALTER TABLE biz_post_metrics NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE data_sources NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM data_sources WHERE kind = 'facebook_page' OR entity = 'post_metrics') THEN
        RAISE EXCEPTION 'facebook sources would be lost';
      END IF;
    END $$;
    ALTER TABLE data_sources FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'one_sync') THEN
        REVOKE ALL ON biz_post_metrics FROM one_sync;
      END IF;
    END $$;
    DROP TABLE biz_post_metrics;
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_facebook_shape;
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_entity_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_entity_check CHECK (entity IN ({ENTITIES_OLD}));
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_kind_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_kind_check CHECK (kind IN ({KINDS_OLD}));
    """ + _grant_one_sync(BIZ_OLD) + "SELECT grant_one_sync();")

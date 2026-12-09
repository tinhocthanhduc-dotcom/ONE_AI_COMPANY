"""Google Business Profile reviews read source (ONE-055 PR1, ADR-0006 D4, D7).

New source kind `google_business` filling the new canonical entity `reviews` (biz_reviews): one row per
review of one verified Business Profile location (star rating, masked comment, whether and when the
business replied, Google's moderation state of the reply). The reviewer's name and photo are never
stored. source_ref is the location (accounts/<id>/locations/<id>), so once verified a location is bound
to one organization (data_sources_live_ref). The OAuth credentials (the customer's own Google Cloud
client, approved for the Business Profile API, and a refresh token of a manager of the profile) are
sealed with the source key: only the sync service opens them. Nothing here writes to Google.
"""
from alembic import op

revision = "038_google_reviews"
down_revision = "037_customer_care"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
BIZ_OLD = ("biz_products, biz_customers, biz_orders, biz_order_lines, biz_inventory, biz_receivables, biz_search_terms, "
           "biz_post_metrics")
KINDS_OLD = "'google_sheets', 'xlsx_upload', 'fake', 'gsc', 'kiotviet', 'sapo', 'facebook_page'"
ENTITIES_OLD = "'products', 'customers', 'orders', 'order_lines', 'inventory', 'receivables', 'search_terms', 'post_metrics'"
LOCATION = r"^accounts/[0-9]{1,30}/locations/[0-9]{1,30}$"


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
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_kind_check CHECK (kind IN ({KINDS_OLD}, 'google_business'));
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_entity_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_entity_check CHECK (entity IN ({ENTITIES_OLD}, 'reviews'));
    -- A Business Profile source fills reviews only, reviews come only from it (or the test fake), it names
    -- one location and always carries its sealed OAuth credentials.
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_google_business_shape
      CHECK (((kind = 'google_business') = (entity = 'reviews') OR kind = 'fake')
        AND (kind <> 'google_business' OR (source_ref ~ '{LOCATION}'
             AND (status = 'deleted' OR secret_ciphertext IS NOT NULL))));

    CREATE TABLE biz_reviews (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      source_id uuid NOT NULL, external_id varchar(200) NOT NULL CHECK (length(external_id) > 0),
      reviewed_at timestamptz NOT NULL,
      rating smallint NOT NULL CHECK (rating BETWEEN 1 AND 5),
      -- Masked when written (e-mail addresses, phone numbers...); the reviewer's name is never stored.
      comment varchar(4096),
      replied boolean NOT NULL DEFAULT false,
      replied_at timestamptz,
      reply_state varchar(20) CHECK (reply_state IN ('PENDING', 'APPROVED', 'REJECTED')),
      extra jsonb NOT NULL DEFAULT '{{}}'::jsonb CHECK (jsonb_typeof(extra) = 'object' AND pg_column_size(extra) <= 4096),
      synced_at timestamptz NOT NULL DEFAULT now(),
      CHECK (replied OR (replied_at IS NULL AND reply_state IS NULL)),
      UNIQUE (organization_id, id), UNIQUE (organization_id, source_id, external_id),
      FOREIGN KEY (organization_id, source_id) REFERENCES data_sources(organization_id, id)
    );
    CREATE INDEX biz_reviews_unanswered ON biz_reviews (organization_id, replied, reviewed_at DESC);
    REVOKE ALL ON biz_reviews FROM PUBLIC, one_app;
    GRANT SELECT ON biz_reviews TO one_app;
    ALTER TABLE biz_reviews ENABLE ROW LEVEL SECURITY;
    ALTER TABLE biz_reviews FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON biz_reviews USING ({TENANT}) WITH CHECK ({TENANT});
    """ + _grant_one_sync(BIZ_OLD + ", biz_reviews") + "SELECT grant_one_sync();")


def downgrade():
    op.execute(f"""
    ALTER TABLE data_sources NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM data_sources WHERE kind = 'google_business' OR entity = 'reviews') THEN
        RAISE EXCEPTION 'google business sources would be lost';
      END IF;
    END $$;
    ALTER TABLE data_sources FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'one_sync') THEN
        REVOKE ALL ON biz_reviews FROM one_sync;
      END IF;
    END $$;
    DROP TABLE biz_reviews;
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_google_business_shape;
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_entity_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_entity_check CHECK (entity IN ({ENTITIES_OLD}));
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_kind_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_kind_check CHECK (kind IN ({KINDS_OLD}));
    """ + _grant_one_sync(BIZ_OLD) + "SELECT grant_one_sync();")

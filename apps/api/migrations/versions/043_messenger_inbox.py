"""Messenger inbox read source (ONE-066 PR1, ADR-0006 D4, D7).

New source kind `facebook_messenger` filling the new canonical entity `conversations` (biz_conversations):
one row per Messenger conversation of the Page updated in the last 7 days, with the customer's page-scoped
id (PSID, needed to answer; never shown by the API, never sent to a model), when the customer and the Page
last wrote, and the customer's messages since the Page's last reply, masked by sync before storing. The
customer's name and e-mail are never stored. The read token is sealed with the source key (only sync opens
it). Conversations whose customer has not written for 30 days are deleted by sync.

Answers go out as `outbound.facebook_message` approvals on the existing `facebook_page` channel (the Page's
posting connection): no schema change is needed for them.
"""
from alembic import op

revision = "043_messenger_inbox"
down_revision = "042_local_model_key"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
BIZ_OLD = ("biz_products, biz_customers, biz_orders, biz_order_lines, biz_inventory, biz_receivables, biz_search_terms, "
           "biz_post_metrics, biz_reviews")
KINDS_OLD = "'google_sheets', 'xlsx_upload', 'fake', 'gsc', 'kiotviet', 'sapo', 'facebook_page', 'google_business'"
ENTITIES_OLD = ("'products', 'customers', 'orders', 'order_lines', 'inventory', 'receivables', 'search_terms', "
                "'post_metrics', 'reviews'")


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
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_kind_check CHECK (kind IN ({KINDS_OLD}, 'facebook_messenger'));
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_entity_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_entity_check CHECK (entity IN ({ENTITIES_OLD}, 'conversations'));
    -- A Messenger source fills conversations only, conversations come only from it (or the test fake),
    -- and it always carries its sealed read token.
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_messenger_shape
      CHECK (((kind = 'facebook_messenger') = (entity = 'conversations') OR kind = 'fake')
        AND (kind <> 'facebook_messenger' OR (source_ref IS NULL AND (status = 'deleted' OR secret_ciphertext IS NOT NULL))));

    CREATE TABLE biz_conversations (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      source_id uuid NOT NULL, external_id varchar(200) NOT NULL CHECK (external_id ~ '^[A-Za-z0-9_-]{{3,200}}$'),
      platform text NOT NULL DEFAULT 'messenger' CHECK (platform IN ('messenger')),
      -- The customer's page-scoped id: only to answer; the API never returns it and no model sees it.
      customer_ref varchar(25) NOT NULL CHECK (customer_ref ~ '^[0-9]{{5,25}}$'),
      last_customer_at timestamptz NOT NULL,
      last_page_at timestamptz,
      -- The customer's messages since the Page's last reply, masked when written; never the name.
      message varchar(2000),
      extra jsonb NOT NULL DEFAULT '{{}}'::jsonb CHECK (jsonb_typeof(extra) = 'object' AND pg_column_size(extra) <= 4096),
      synced_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, id), UNIQUE (organization_id, source_id, external_id),
      FOREIGN KEY (organization_id, source_id) REFERENCES data_sources(organization_id, id)
    );
    CREATE INDEX biz_conversations_waiting ON biz_conversations (organization_id, last_customer_at DESC);
    REVOKE ALL ON biz_conversations FROM PUBLIC, one_app;
    GRANT SELECT ON biz_conversations TO one_app;
    ALTER TABLE biz_conversations ENABLE ROW LEVEL SECURITY;
    ALTER TABLE biz_conversations FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON biz_conversations USING ({TENANT}) WITH CHECK ({TENANT});
    """ + _grant_one_sync(BIZ_OLD + ", biz_conversations") + "SELECT grant_one_sync();")


def downgrade():
    op.execute(f"""
    ALTER TABLE data_sources NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM data_sources WHERE kind = 'facebook_messenger' OR entity = 'conversations') THEN
        RAISE EXCEPTION 'messenger sources would be lost';
      END IF;
    END $$;
    ALTER TABLE data_sources FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'one_sync') THEN
        REVOKE ALL ON biz_conversations FROM one_sync;
      END IF;
    END $$;
    DROP TABLE biz_conversations;
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_messenger_shape;
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_entity_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_entity_check CHECK (entity IN ({ENTITIES_OLD}));
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_kind_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_kind_check CHECK (kind IN ({KINDS_OLD}));
    """ + _grant_one_sync(BIZ_OLD) + "SELECT grant_one_sync();")

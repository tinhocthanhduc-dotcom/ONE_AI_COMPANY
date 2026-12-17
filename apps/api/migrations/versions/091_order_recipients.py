"""ONE-167: recipient of a marketplace order (name, phone, address), sealed (Founder 17/12/2026: "vẫn cần lưu").

Changes ADR-0003 point 1 for marketplace order exports only (Shopee / TikTok Shop, ONE-166): the shop owner keeps
who received each order, as the marketplace export shows it (phones are often masked by the marketplace).
- biz_order_recipients: one row per order, the recipient sealed (libsodium sealed box) with ONE_RECIPIENT_PUBLIC_KEY by
  the sync service, bound to the organization and the order. Only the API holds ONE_RECIPIENT_PRIVATE_KEY and opens one
  recipient at a time for the owner, audited. Nothing here is ever given to a model.
- The row goes with its order (ON DELETE CASCADE: source purge 30 days after deletion, a newer file without it never
  removes orders). The owner can erase a recipient: the sealed body is dropped and the row stays as a marker
  (erased_at), so uploading the same file again does not bring it back (one_app UPDATE of these three columns only).
"""
from alembic import op

revision = "091_order_recipients"
down_revision = "090_session_functions"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
BIZ = ("biz_products, biz_customers, biz_orders, biz_order_lines, biz_inventory, biz_receivables, biz_search_terms, "
       "biz_post_metrics, biz_reviews, biz_conversations, biz_quotes, biz_receipts, biz_service_tickets, "
       "biz_ink_calls, biz_contracts, biz_equipment")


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
    CREATE TABLE biz_order_recipients (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      source_id uuid NOT NULL, order_id uuid NOT NULL,
      sealed bytea CHECK (length(sealed) BETWEEN 49 AND 4096),
      key_id varchar(16) CHECK (key_id ~ '^[0-9a-f]{{16}}$'),
      erased_at timestamptz,
      synced_at timestamptz NOT NULL DEFAULT now(),
      CHECK ((erased_at IS NULL AND sealed IS NOT NULL AND key_id IS NOT NULL)
          OR (erased_at IS NOT NULL AND sealed IS NULL AND key_id IS NULL)),
      UNIQUE (organization_id, id), UNIQUE (organization_id, order_id),
      FOREIGN KEY (organization_id, source_id) REFERENCES data_sources(organization_id, id),
      FOREIGN KEY (organization_id, order_id) REFERENCES biz_orders(organization_id, id) ON DELETE CASCADE
    );
    REVOKE ALL ON biz_order_recipients FROM PUBLIC, one_app;
    GRANT SELECT, UPDATE (sealed, key_id, erased_at) ON biz_order_recipients TO one_app;
    ALTER TABLE biz_order_recipients ENABLE ROW LEVEL SECURITY;
    ALTER TABLE biz_order_recipients FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON biz_order_recipients USING ({TENANT}) WITH CHECK ({TENANT});
    """ + _grant_one_sync(BIZ + ", biz_order_recipients") + "SELECT grant_one_sync();")


def downgrade():
    op.execute("""
    ALTER TABLE biz_order_recipients NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM biz_order_recipients) THEN
        RAISE EXCEPTION 'order recipients would be lost';
      END IF;
    END $$;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'one_sync') THEN
        REVOKE ALL ON biz_order_recipients FROM one_sync;
      END IF;
    END $$;
    DROP TABLE biz_order_recipients;
    """ + _grant_one_sync(BIZ) + "SELECT grant_one_sync();")

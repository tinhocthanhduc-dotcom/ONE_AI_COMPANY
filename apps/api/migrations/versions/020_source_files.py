"""Uploaded Excel/CSV files for xlsx_upload sources (ONE-035 PR1, ADR-0003 D3).

One current file per source. The API (one_app) writes, replaces and deletes it but cannot read the
content back; only the sync service (one_sync) reads it. Uploaded sources are synced when a file
arrives (a queued run), never on the hourly schedule, because the file does not change by itself.
"""
from alembic import op

revision = "020_source_files"
down_revision = "019_sync_role"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
BIZ = "biz_products, biz_customers, biz_orders, biz_order_lines, biz_inventory, biz_receivables"
MAX_FILE_BYTES = 5_000_000


def _sync_due(skip_uploads_on_schedule):
    upload_rule = "AND s.kind <> 'xlsx_upload' " if skip_uploads_on_schedule else ""
    return r"""
    CREATE OR REPLACE FUNCTION sync_due() RETURNS TABLE(organization_id uuid, source_id uuid)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public AS $$
      SELECT s.organization_id, s.id FROM public.data_sources s
      JOIN public.organizations o ON o.id = s.organization_id
      WHERE o.status = 'active' AND o.deleted_at IS NULL AND s.deleted_at IS NULL
        AND s.status IN ('pending_verification', 'active', 'failed')
        AND (EXISTS (SELECT 1 FROM public.sync_runs r WHERE r.source_id = s.id
                     AND (r.status = 'queued' OR (r.status = 'running' AND r.lease_expires_at <= clock_timestamp())))
             OR (s.status = 'active' """ + upload_rule + r"""AND NOT EXISTS (SELECT 1 FROM public.sync_runs r WHERE r.source_id = s.id
                     AND r.created_at > clock_timestamp() - make_interval(mins => s.schedule_minutes))))
      ORDER BY s.organization_id, s.id
    $$;
    REVOKE ALL ON FUNCTION sync_due() FROM PUBLIC;
    """


def _grant_one_sync(with_files):
    files = "      GRANT SELECT ON source_files TO one_sync;\n" if with_files else ""
    return r"""
    CREATE OR REPLACE FUNCTION grant_one_sync() RETURNS void LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
    BEGIN
      IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'one_sync') THEN
        RETURN;
      END IF;
      GRANT USAGE ON SCHEMA public TO one_sync;
      GRANT SELECT, INSERT, UPDATE, DELETE ON """ + BIZ + r""" TO one_sync;
      GRANT SELECT ON data_sources TO one_sync;
      GRANT UPDATE (status, verified_at, last_synced_at, updated_at) ON data_sources TO one_sync;
      GRANT SELECT, INSERT ON sync_runs TO one_sync;
      GRANT UPDATE (status, started_at, finished_at, lease_owner, lease_expires_at, rows_received, rows_written,
                    rows_skipped, error_code, skip_reasons) ON sync_runs TO one_sync;
      GRANT INSERT ON audit_events TO one_sync;
""" + files + r"""      GRANT EXECUTE ON FUNCTION sync_due() TO one_sync;
      GRANT EXECUTE ON FUNCTION sync_purge_due() TO one_sync;
    END $$;
    REVOKE ALL ON FUNCTION grant_one_sync() FROM PUBLIC;
    """


def upgrade():
    op.execute(f"""
    CREATE TABLE source_files (
      organization_id uuid NOT NULL,
      source_id uuid NOT NULL,
      format text NOT NULL CHECK (format IN ('xlsx', 'csv')),
      size_bytes integer NOT NULL CHECK (size_bytes BETWEEN 1 AND {MAX_FILE_BYTES}),
      sha256 char(64) NOT NULL CHECK (sha256 ~ '^[0-9a-f]{{64}}$'),
      content bytea NOT NULL CHECK (length(content) BETWEEN 1 AND {MAX_FILE_BYTES}),
      uploaded_by uuid NOT NULL,
      uploaded_at timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY (organization_id, source_id),
      CHECK (length(content) = size_bytes),
      FOREIGN KEY (organization_id, source_id) REFERENCES data_sources(organization_id, id),
      FOREIGN KEY (organization_id, uploaded_by) REFERENCES memberships(organization_id, user_id)
    );
    ALTER TABLE source_files ENABLE ROW LEVEL SECURITY;
    ALTER TABLE source_files FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON source_files USING ({TENANT}) WITH CHECK ({TENANT});
    REVOKE ALL ON source_files FROM PUBLIC, one_app;
    -- The API stores and replaces files but never reads their content back.
    GRANT SELECT (organization_id, source_id, format, size_bytes, sha256, uploaded_by, uploaded_at) ON source_files TO one_app;
    GRANT INSERT, DELETE ON source_files TO one_app;
    GRANT UPDATE (format, size_bytes, sha256, content, uploaded_by, uploaded_at) ON source_files TO one_app;
    """ + _sync_due(True) + _grant_one_sync(True) + "SELECT grant_one_sync();")


def downgrade():
    op.execute("""
    ALTER TABLE source_files NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM source_files) THEN
        RAISE EXCEPTION 'uploaded files would be lost';
      END IF;
    END $$;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'one_sync') THEN
        REVOKE ALL ON source_files FROM one_sync;
      END IF;
    END $$;
    DROP TABLE source_files;
    """ + _sync_due(False) + _grant_one_sync(False))

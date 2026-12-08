"""Sync service role and scheduling (ONE-034 PR2, ADR-0003 D4).

one_sync is created outside migrations (infra/init-roles.sh on a new database, provision_sync.py on
an existing one) because the migration role cannot create roles. Its grants live in
grant_one_sync(), which this migration runs when the role already exists and provision_sync.py runs
right after creating it, so both paths end with the same privileges.
"""
from alembic import op

revision = "019_sync_role"
down_revision = "018_biz_data"
branch_labels = None
depends_on = None

BIZ = "biz_products, biz_customers, biz_orders, biz_order_lines, biz_inventory, biz_receivables"


def upgrade():
    op.execute(r"""
    -- The SECURITY DEFINER discovery functions below run as one_owner, which FORCE RLS also binds.
    CREATE POLICY sync_discovery ON data_sources FOR SELECT TO one_owner USING (true);
    CREATE POLICY sync_discovery ON sync_runs FOR SELECT TO one_owner USING (true);
    -- Sources that need the sync service now: a queued run, an expired running lease, or the
    -- schedule elapsed since the last run. Active organizations only.
    CREATE FUNCTION sync_due() RETURNS TABLE(organization_id uuid, source_id uuid)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public AS $$
      SELECT s.organization_id, s.id FROM public.data_sources s
      JOIN public.organizations o ON o.id = s.organization_id
      WHERE o.status = 'active' AND o.deleted_at IS NULL AND s.deleted_at IS NULL
        AND s.status IN ('pending_verification', 'active', 'failed')
        AND (EXISTS (SELECT 1 FROM public.sync_runs r WHERE r.source_id = s.id
                     AND (r.status = 'queued' OR (r.status = 'running' AND r.lease_expires_at <= clock_timestamp())))
             OR (s.status = 'active' AND NOT EXISTS (SELECT 1 FROM public.sync_runs r WHERE r.source_id = s.id
                     AND r.created_at > clock_timestamp() - make_interval(mins => s.schedule_minutes))))
      ORDER BY s.organization_id, s.id
    $$;
    REVOKE ALL ON FUNCTION sync_due() FROM PUBLIC;

    -- Organizations with sources deleted more than 30 days ago whose synced rows must be purged.
    CREATE FUNCTION sync_purge_due() RETURNS TABLE(organization_id uuid)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public AS $$
      SELECT DISTINCT s.organization_id FROM public.data_sources s
      WHERE s.deleted_at IS NOT NULL AND s.deleted_at < clock_timestamp() - interval '30 days'
    $$;
    REVOKE ALL ON FUNCTION sync_purge_due() FROM PUBLIC;

    CREATE FUNCTION grant_one_sync() RETURNS void LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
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
      GRANT EXECUTE ON FUNCTION sync_due() TO one_sync;
      GRANT EXECUTE ON FUNCTION sync_purge_due() TO one_sync;
    END $$;
    REVOKE ALL ON FUNCTION grant_one_sync() FROM PUBLIC;
    SELECT grant_one_sync();
    """)


def downgrade():
    op.execute("""
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'one_sync') THEN
        REVOKE ALL ON """ + BIZ + """, data_sources, sync_runs FROM one_sync;
        REVOKE INSERT ON audit_events FROM one_sync;
      END IF;
    END $$;
    DROP FUNCTION grant_one_sync();
    DROP FUNCTION sync_purge_due();
    DROP FUNCTION sync_due();
    DROP POLICY sync_discovery ON sync_runs;
    DROP POLICY sync_discovery ON data_sources;
    """)

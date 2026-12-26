"""ONE-231: a new business opens in one sitting; the owner turns on the processes that open cases from its own data.

- `process_switches`: one row per organization and process of process_switches.py. No row means off, so a business that has
  just loaded its data gets no case before its owner says so. Every organization that exists now gets its rows switched
  on: nothing changes for it.
- sync_due() reads products and customers before the rows that point at them, so the first read already links them.
"""
from alembic import op

revision = "130_process_switches"
down_revision = "129_message_wordings"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
FIRST = "CASE s.entity WHEN 'products' THEN 0 WHEN 'customers' THEN 1 ELSE 2 END, "


def _sync_due(order):
    return f"""
    CREATE OR REPLACE FUNCTION sync_due() RETURNS TABLE(organization_id uuid, source_id uuid)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public AS $$
      SELECT s.organization_id, s.id FROM public.data_sources s
      JOIN public.organizations o ON o.id = s.organization_id
      WHERE o.status = 'active' AND o.deleted_at IS NULL AND s.deleted_at IS NULL
        AND s.status IN ('pending_verification', 'active', 'failed')
        AND (EXISTS (SELECT 1 FROM public.sync_runs r WHERE r.source_id = s.id
                     AND (r.status = 'queued' OR (r.status = 'running' AND r.lease_expires_at <= clock_timestamp())))
             OR (s.status = 'active' AND s.kind <> 'xlsx_upload' AND NOT EXISTS (SELECT 1 FROM public.sync_runs r
                     WHERE r.source_id = s.id
                     AND r.created_at > clock_timestamp() - make_interval(mins => s.schedule_minutes))))
      ORDER BY s.organization_id, {order}s.id
    $$;
    REVOKE ALL ON FUNCTION sync_due() FROM PUBLIC;
    """


def upgrade():
    op.execute(f"""
    CREATE TABLE process_switches (
      organization_id uuid NOT NULL REFERENCES organizations(id),
      process_key varchar(40) NOT NULL CHECK (process_key IN ('collect', 'repurchase', 'review_ask')),
      enabled boolean NOT NULL,
      updated_by uuid,
      updated_at timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY (organization_id, process_key)
    );
    INSERT INTO process_switches(organization_id, process_key, enabled)
      SELECT o.id, k, true FROM organizations o CROSS JOIN unnest(ARRAY['collect', 'repurchase', 'review_ask']) k;
    REVOKE ALL ON process_switches FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON process_switches TO one_app;
    GRANT UPDATE (enabled, updated_by, updated_at) ON process_switches TO one_app;
    ALTER TABLE process_switches ENABLE ROW LEVEL SECURITY;
    ALTER TABLE process_switches FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON process_switches USING ({TENANT}) WITH CHECK ({TENANT});
    """ + _sync_due(FIRST))


def downgrade():
    op.execute("""
    ALTER TABLE process_switches NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM process_switches WHERE NOT enabled) THEN
        RAISE EXCEPTION 'processes switched off would start again';
      END IF;
    END $$;
    DROP TABLE process_switches;
    """ + _sync_due(""))

"""ONE-084 (ADR-0007 C05): debt collection cases (process "collect", collections_p6.py).

- collection_due_organizations(): active organizations with a live receivables data source, so the worker can
  open "Thu nợ" cases from their synced receivables. Reads only data_sources (sync_discovery policy, 019); the
  receivables themselves are read inside each tenant's own transaction.
No new table: cases and case_events (045, 047) hold the work; the promised day is the step deadline.
"""
from alembic import op

revision = "050_collections"
down_revision = "049_ceo_brief"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE FUNCTION collection_due_organizations() RETURNS TABLE(organization_id uuid)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT DISTINCT o.id FROM public.organizations o
      JOIN public.data_sources d ON d.organization_id = o.id
      WHERE o.status = 'active' AND o.deleted_at IS NULL
        AND d.entity = 'receivables' AND d.status = 'active' AND d.deleted_at IS NULL
    $$;
    REVOKE ALL ON FUNCTION collection_due_organizations() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION collection_due_organizations() TO one_app;
    """)


def downgrade():
    # Collection cases stay (they are ordinary cases); only the discovery function goes. A case of an unknown
    # process is left alone by the tick (unknown step), so refuse while any is open.
    op.execute("""
    ALTER TABLE cases NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM cases WHERE process_key = 'collect') THEN
        RAISE EXCEPTION 'collection cases would lose their process';
      END IF;
    END $$;
    ALTER TABLE cases FORCE ROW LEVEL SECURITY;
    DROP FUNCTION collection_due_organizations();
    """)

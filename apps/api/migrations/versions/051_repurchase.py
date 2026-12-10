"""ONE-085 (ADR-0007 C06 PR1): cases for customers due to buy again (process "repurchase", repurchase_p1.py).

- source_organizations(entity): active organizations with an active data source of that entity (orders,
  receivables…), for the worker's case openers. Reads only data_sources (sync_discovery policy, 019); the synced
  rows themselves are read inside each tenant's own transaction. No new table.
"""
from alembic import op

revision = "051_repurchase"
down_revision = "050_collections"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE FUNCTION source_organizations(source_entity text) RETURNS TABLE(organization_id uuid)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT DISTINCT o.id FROM public.organizations o
      JOIN public.data_sources d ON d.organization_id = o.id
      WHERE o.status = 'active' AND o.deleted_at IS NULL
        AND d.entity = source_entity AND d.status = 'active' AND d.deleted_at IS NULL
    $$;
    REVOKE ALL ON FUNCTION source_organizations(text) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION source_organizations(text) TO one_app;
    """)


def downgrade():
    op.execute("""
    ALTER TABLE cases NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM cases WHERE process_key = 'repurchase') THEN
        RAISE EXCEPTION 'repurchase cases would lose their process';
      END IF;
    END $$;
    ALTER TABLE cases FORCE ROW LEVEL SECURITY;
    DROP FUNCTION source_organizations(text);
    """)

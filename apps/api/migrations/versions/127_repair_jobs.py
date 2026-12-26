"""ONE-227 (PROCESSES.md P4): service tickets still open, so ONE can follow repair quotes, machines waiting for their owner
and promised dates.

- biz_service_jobs: one row per open ticket of the customer's software, a snapshot (a ticket that is done leaves it):
  stage (open / waiting_customer / ready), since when it waits, the quote waiting for an answer, the promised time.
  No symptom, note, contact or quote link. The app API service ticket source (mode primary) reads it along: no new
  entity, nothing to connect.
- data_sources.parts_synced_at: {part: time} of the last complete read of the rows read along with a source (purchases,
  payables, jobs). The source's own last_synced_at says nothing about them: it moves on when the app refuses that part.
- repair_due_organizations(): active organizations with a live source of customers' machines, for the worker.
"""
import migration_sql
from alembic import op

revision = "127_repair_jobs"
down_revision = "126_restock"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
BIZ_OLD = ("biz_products, biz_customers, biz_orders, biz_order_lines, biz_inventory, biz_receivables, biz_search_terms, "
           "biz_post_metrics, biz_reviews, biz_conversations, biz_quotes, biz_receipts, biz_service_tickets, "
           "biz_ink_calls, biz_contracts, biz_equipment, biz_order_recipients, biz_order_fees, biz_pl_months, "
           "biz_purchase_orders, biz_purchase_lines, biz_payables, biz_service_lines")


def _grant_one_sync(biz, columns="status, verified_at, last_synced_at, updated_at"):
    return r"""
    CREATE OR REPLACE FUNCTION grant_one_sync() RETURNS void LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
    BEGIN
      IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'one_sync') THEN
        RETURN;
      END IF;
      GRANT USAGE ON SCHEMA public TO one_sync;
      GRANT SELECT, INSERT, UPDATE, DELETE ON """ + biz + r""" TO one_sync;
      GRANT SELECT ON data_sources TO one_sync;
      GRANT UPDATE (""" + columns + r""") ON data_sources TO one_sync;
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


def _biz(table, columns):
    return f"""
    CREATE TABLE {table} (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      source_id uuid NOT NULL, external_id varchar(200) NOT NULL CHECK (length(external_id) > 0),
      {columns},
      synced_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, id), UNIQUE (organization_id, source_id, external_id),
      FOREIGN KEY (organization_id, source_id) REFERENCES data_sources(organization_id, id)
    );
    REVOKE ALL ON {table} FROM PUBLIC, one_app;
    GRANT SELECT ON {table} TO one_app;
    ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
    ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON {table} USING ({TENANT}) WITH CHECK ({TENANT});
    """


def upgrade():
    op.execute(_biz("biz_service_jobs", """number varchar(40), customer_id uuid, kind varchar(40),
      stage varchar(20) NOT NULL CHECK (stage IN ('open', 'waiting_customer', 'ready')),
      waiting_since timestamptz, due_at timestamptz, opened_at timestamptz,
      quote_no integer CHECK (quote_no >= 0), quote_minor bigint CHECK (quote_minor >= 0), quote_valid_until date,
      quote_opened boolean, approved boolean NOT NULL DEFAULT false, repaired boolean,
      FOREIGN KEY (organization_id, customer_id) REFERENCES biz_customers(organization_id, id)"""))
    op.execute("""
    ALTER TABLE data_sources ADD COLUMN parts_synced_at jsonb NOT NULL DEFAULT '{}'::jsonb
      CHECK (jsonb_typeof(parts_synced_at) = 'object');
    GRANT SELECT (parts_synced_at) ON data_sources TO one_app;
    CREATE INDEX biz_service_jobs_stage ON biz_service_jobs (organization_id, stage, waiting_since);
    """ + _grant_one_sync(
        BIZ_OLD + ", biz_service_jobs", "status, verified_at, last_synced_at, parts_synced_at, updated_at") + """SELECT grant_one_sync();
    CREATE FUNCTION repair_due_organizations() RETURNS TABLE(organization_id uuid)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT DISTINCT o.id FROM public.organizations o
      JOIN public.data_sources d ON d.organization_id = o.id
      WHERE o.status = 'active' AND o.deleted_at IS NULL
        AND d.entity = 'equipment' AND d.status = 'active' AND d.deleted_at IS NULL
    $$;
    REVOKE ALL ON FUNCTION repair_due_organizations() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION repair_due_organizations() TO one_app;
    """)
    migration_sql.change_reset_tables(op, add={"biz_service_jobs"})


def downgrade():
    op.execute("""
    ALTER TABLE cases NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM cases WHERE process_key = 'warranty_end') THEN
        RAISE EXCEPTION 'warranty cases would lose their process';
      END IF;
    END $$;
    ALTER TABLE cases FORCE ROW LEVEL SECURITY;
    """)
    migration_sql.change_reset_tables(op, drop={"biz_service_jobs"})
    op.execute("""
    DROP FUNCTION repair_due_organizations();
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'one_sync') THEN
        REVOKE ALL ON biz_service_jobs FROM one_sync;
      END IF;
    END $$;
    DROP TABLE biz_service_jobs;
    ALTER TABLE data_sources DROP COLUMN parts_synced_at;
    """ + _grant_one_sync(BIZ_OLD) + "SELECT grant_one_sync();")

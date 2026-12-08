"""ONE-039 (debt from ONE-038 review I1): the database checks imported AI cost.

A ledger expense with source 'cost_report' must carry exactly the source organization's actual AI cost
for a closed month, computed here the same way as cost_report.build_report. The application role can
no longer write a made-up amount (or a zero that blocks the real import) with plain SQL.
"""
from alembic import op

revision = "023_ledger_ai_cost_guard"
down_revision = "022_one_ledger"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    -- SECURITY DEFINER (owner: the migration role) so the trigger can read the source organization's usage
    -- under that organization's own RLS context; the caller's tenant setting is restored before returning.
    CREATE FUNCTION ledger_ai_cost_verify() RETURNS trigger
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      caller text := coalesce(current_setting('app.organization_id', true), '');
      total bigint;
    BEGIN
      IF NEW.source <> 'cost_report' THEN
        RETURN NEW;
      END IF;
      IF NEW.period_month >= date_trunc('month', now() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date THEN
        RAISE EXCEPTION 'AI cost month is not closed' USING ERRCODE = '23514';
      END IF;
      PERFORM set_config('app.organization_id', NEW.source_org_id::text, true);
      SELECT coalesce(sum(a.amount_minor), 0) INTO total
      FROM public.usage_ledger r
      JOIN public.task_runs tr ON tr.organization_id = r.organization_id AND tr.id = r.task_run_id
      LEFT JOIN public.usage_ledger a ON a.organization_id = r.organization_id AND a.call_id = r.call_id AND a.kind = 'actual'
      WHERE r.organization_id = NEW.source_org_id AND r.kind = 'reserve'
        AND r.created_at >= (NEW.period_month::timestamp AT TIME ZONE 'Asia/Ho_Chi_Minh')
        AND r.created_at < ((NEW.period_month + interval '1 month')::timestamp AT TIME ZONE 'Asia/Ho_Chi_Minh');
      PERFORM set_config('app.organization_id', caller, true);
      IF NEW.amount_minor IS DISTINCT FROM total THEN
        RAISE EXCEPTION 'AI cost does not match the usage ledger' USING ERRCODE = '23514';
      END IF;
      RETURN NEW;
    END $$;
    REVOKE ALL ON FUNCTION ledger_ai_cost_verify() FROM PUBLIC;
    CREATE TRIGGER ledger_expenses_ai_cost BEFORE INSERT ON ledger_expenses
      FOR EACH ROW EXECUTE FUNCTION ledger_ai_cost_verify();
    """)


def downgrade():
    op.execute("""
    DROP TRIGGER ledger_expenses_ai_cost ON ledger_expenses;
    DROP FUNCTION ledger_ai_cost_verify();
    """)

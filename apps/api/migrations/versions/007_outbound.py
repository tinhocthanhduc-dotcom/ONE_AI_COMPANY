"""Narrow cross-tenant discovery for the fake outbound worker."""
from alembic import op

revision = "007_outbound"
down_revision = "006_worker"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE outbound_actions ADD COLUMN delivery_mode text
      CHECK (delivery_mode IN ('idempotent','no_lookup','lookup'));
    CREATE FUNCTION outbound_mode_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF OLD.delivery_mode IS NOT NULL AND NEW.delivery_mode IS DISTINCT FROM OLD.delivery_mode THEN
        RAISE EXCEPTION 'outbound delivery mode is immutable' USING ERRCODE='23514';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER outbound_mode_guard BEFORE UPDATE OF delivery_mode ON outbound_actions
      FOR EACH ROW EXECUTE FUNCTION outbound_mode_guard();
    -- Serialize policy insertion (including direct SQL) with approval-bound sends.
    CREATE FUNCTION policy_outbound_lock() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      PERFORM pg_advisory_xact_lock(hashtextextended('policy:' || NEW.organization_id::text,0));
      RETURN NEW;
    END $$;
    CREATE TRIGGER policy_outbound_lock BEFORE INSERT ON policy_versions
      FOR EACH ROW EXECUTE FUNCTION policy_outbound_lock();
    CREATE POLICY outbound_discovery ON outbound_actions FOR SELECT TO one_owner USING (true);
    CREATE FUNCTION outbound_due_organizations() RETURNS TABLE(organization_id uuid)
      LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
      SELECT DISTINCT a.organization_id FROM public.outbound_actions a
      JOIN public.organizations o ON o.id=a.organization_id
      WHERE o.status='active' AND o.deleted_at IS NULL AND
        (a.status='pending' OR (a.status='sending' AND (a.lease_expires_at IS NULL OR a.lease_expires_at<=clock_timestamp()))
          OR (a.status='failed' AND a.last_error_code='uncertain_idempotent' AND a.attempts<3)
          OR (a.status='needs_reconciliation' AND a.last_error_code='lease_expired' AND a.delivery_mode='idempotent' AND a.attempts<3))
    $$;
    REVOKE ALL ON FUNCTION outbound_due_organizations() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION outbound_due_organizations() TO one_app;
    """)


def downgrade():
    op.execute("""
    DO $$
    BEGIN
      IF EXISTS (SELECT 1 FROM outbound_actions WHERE delivery_mode IS NOT NULL AND status <> 'sent') THEN
        RAISE EXCEPTION 'reconcile unfinished outbound actions before rollback' USING ERRCODE='23514';
      END IF;
    END $$;
    DROP FUNCTION outbound_due_organizations();
    DROP TRIGGER IF EXISTS policy_outbound_lock ON policy_versions;
    DROP FUNCTION IF EXISTS policy_outbound_lock();
    DROP POLICY outbound_discovery ON outbound_actions;
    DROP TRIGGER outbound_mode_guard ON outbound_actions;
    DROP FUNCTION outbound_mode_guard();
    ALTER TABLE outbound_actions DROP COLUMN delivery_mode;
    """)

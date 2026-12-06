"""Leases and recovery guards for task workers."""
from alembic import op

revision = "006_worker"
down_revision = "005_budget"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE tasks ADD COLUMN max_retries integer NOT NULL DEFAULT 2 CHECK (max_retries BETWEEN 0 AND 10);
    ALTER TABLE task_runs ADD COLUMN lease_expires_at timestamptz NOT NULL DEFAULT (now() + interval '5 minutes');
    ALTER TABLE task_runs ADD COLUMN heartbeat_at timestamptz NOT NULL DEFAULT now();
    ALTER TABLE task_runs ADD COLUMN deadline_at timestamptz NOT NULL DEFAULT (now() + interval '30 minutes');
    -- FORCE RLS also applies to the table owner. These migration-only policies
    -- are created and removed inside this transaction to backfill existing runs.
    CREATE POLICY worker_backfill_read ON task_runs FOR SELECT TO one_owner USING (true);
    CREATE POLICY worker_backfill_write ON task_runs FOR UPDATE TO one_owner USING (true) WITH CHECK (true);
    UPDATE task_runs SET deadline_at=started_at + interval '30 minutes';
    DROP POLICY worker_backfill_write ON task_runs;
    DROP POLICY worker_backfill_read ON task_runs;
    ALTER TABLE task_runs ADD CONSTRAINT task_runs_deadline_bounds CHECK
      (deadline_at > started_at AND deadline_at <= started_at + interval '30 minutes');
    ALTER TABLE task_runs ADD COLUMN worker_kind text NOT NULL DEFAULT 'user' CHECK (worker_kind IN ('user','service'));
    ALTER TABLE task_runs DROP CONSTRAINT task_runs_status_check;
    ALTER TABLE task_runs ADD CONSTRAINT task_runs_status_check CHECK (status IN ('running','done','failed','cancelled','expired','timed_out'));

    CREATE OR REPLACE FUNCTION check_task_transition() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE active_run record;
    BEGIN
      IF NEW.state = OLD.state THEN RETURN NEW; END IF;
      IF (OLD.state,NEW.state) NOT IN (('draft','ready'),('draft','cancelled'),('ready','running'),('ready','cancelled'),
        ('running','review'),('running','done'),('running','failed'),('running','blocked'),('running','ready'),
        ('review','changes'),('review','done'),('changes','ready'),('changes','cancelled'),
        ('blocked','ready'),('blocked','cancelled'),('failed','ready'),('failed','cancelled')) THEN
        RAISE EXCEPTION 'invalid task transition' USING ERRCODE='23514';
      END IF;
      IF OLD.state='running' AND NEW.state IN ('done','review','blocked','failed') THEN
        SELECT attempt,lease_expires_at,deadline_at INTO active_run FROM task_runs
          WHERE organization_id=OLD.organization_id AND task_id=OLD.id AND status='running' FOR UPDATE;
        IF NOT FOUND OR ((active_run.lease_expires_at <= clock_timestamp() OR active_run.deadline_at <= clock_timestamp())
             AND (NEW.state <> 'failed' OR active_run.attempt < OLD.max_retries+1)) THEN
          RAISE EXCEPTION 'no valid run lease' USING ERRCODE='23514';
        END IF;
      END IF;
      IF OLD.state='running' AND NEW.state='ready' THEN
        SELECT attempt,lease_expires_at INTO active_run FROM task_runs
          WHERE organization_id=OLD.organization_id AND task_id=OLD.id AND status='running' FOR UPDATE;
        IF NOT FOUND OR active_run.lease_expires_at > clock_timestamp() OR active_run.attempt >= OLD.max_retries+1 THEN
          RAISE EXCEPTION 'run is not recoverable' USING ERRCODE='23514';
        END IF;
      END IF;
      RETURN NEW;
    END $$;

    CREATE OR REPLACE FUNCTION check_run_initial_state() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE retries integer; next_attempt integer;
    BEGIN
      IF NEW.status <> 'running' THEN
        RAISE EXCEPTION 'run must start running' USING ERRCODE='23514';
      END IF;
      SELECT max_retries INTO retries FROM tasks WHERE id=NEW.task_id
        AND organization_id=NEW.organization_id AND state='running' FOR UPDATE;
      IF NOT FOUND THEN
        RAISE EXCEPTION 'task is not running' USING ERRCODE='23514';
      END IF;
      SELECT coalesce(max(attempt),0)+1 INTO next_attempt FROM task_runs
        WHERE organization_id=NEW.organization_id AND task_id=NEW.task_id;
      IF NEW.attempt <> next_attempt OR NEW.attempt > retries+1 THEN
        RAISE EXCEPTION 'invalid run attempt' USING ERRCODE='23514';
      END IF;
      RETURN NEW;
    END $$;

    CREATE FUNCTION worker_run_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF (NEW.id,NEW.organization_id,NEW.task_id,NEW.attempt,NEW.worker_id,NEW.worker_kind,NEW.started_at,NEW.deadline_at)
         IS DISTINCT FROM (OLD.id,OLD.organization_id,OLD.task_id,OLD.attempt,OLD.worker_id,OLD.worker_kind,OLD.started_at,OLD.deadline_at) THEN
        RAISE EXCEPTION 'run identity is immutable' USING ERRCODE='23514';
      END IF;
      IF OLD.status <> 'running' AND NEW IS DISTINCT FROM OLD THEN
        RAISE EXCEPTION 'terminal run is immutable' USING ERRCODE='23514';
      END IF;
      IF OLD.status='running' AND NEW.status IN ('done','failed','cancelled') AND (OLD.lease_expires_at <= clock_timestamp() OR OLD.deadline_at <= clock_timestamp()) THEN
        RAISE EXCEPTION 'lease expired' USING ERRCODE='23514';
      END IF;
      IF OLD.status='running' AND NEW.status='expired' AND OLD.lease_expires_at > clock_timestamp() THEN
        RAISE EXCEPTION 'lease not expired' USING ERRCODE='23514';
      END IF;
      IF OLD.status='running' AND NEW.status='timed_out' AND OLD.deadline_at > clock_timestamp() THEN
        RAISE EXCEPTION 'run not timed out' USING ERRCODE='23514';
      END IF;
      IF OLD.status='running' AND NEW.status='running' AND NEW IS DISTINCT FROM OLD
         AND (OLD.lease_expires_at <= clock_timestamp() OR OLD.deadline_at <= clock_timestamp()) THEN
        IF NOT (OLD.deadline_at <= clock_timestamp() AND OLD.lease_expires_at > clock_timestamp()
          AND NEW.lease_expires_at <= clock_timestamp()
          AND (NEW.heartbeat_at,NEW.finished_at,NEW.error_code) IS NOT DISTINCT FROM
              (OLD.heartbeat_at,OLD.finished_at,OLD.error_code)) THEN
          RAISE EXCEPTION 'lease expired' USING ERRCODE='23514';
        END IF;
      END IF;
      IF OLD.status='running' AND NEW.status='running' AND NEW.lease_expires_at < OLD.lease_expires_at
         AND OLD.deadline_at > clock_timestamp() THEN
        RAISE EXCEPTION 'cannot shorten lease' USING ERRCODE='23514';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER worker_run_guard BEFORE UPDATE ON task_runs FOR EACH ROW EXECUTE FUNCTION worker_run_guard();

    CREATE POLICY worker_discovery ON tasks FOR SELECT TO one_owner USING (true);
    CREATE POLICY worker_discovery ON task_runs FOR SELECT TO one_owner USING (true);
    CREATE FUNCTION worker_due_organizations() RETURNS TABLE(organization_id uuid)
      LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
      SELECT DISTINCT t.organization_id FROM public.tasks t
      JOIN public.organizations o ON o.id=t.organization_id
      WHERE o.status='active' AND o.deleted_at IS NULL AND (t.state='ready' OR EXISTS (SELECT 1 FROM public.task_runs r
        WHERE r.organization_id=t.organization_id AND r.task_id=t.id AND r.status='running'
          AND (r.lease_expires_at <= clock_timestamp() OR r.deadline_at <= clock_timestamp())))
    $$;
    REVOKE ALL ON FUNCTION worker_due_organizations() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION worker_due_organizations() TO one_app;

    CREATE FUNCTION budget_change_audit() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE actor uuid;
    BEGIN
      IF NEW.limit_minor IS NOT DISTINCT FROM OLD.limit_minor AND NEW.overrun_at IS NOT DISTINCT FROM OLD.overrun_at THEN RETURN NEW; END IF;
      actor := NULLIF(current_setting('app.user_id',true),'')::uuid;
      INSERT INTO audit_events(id,organization_id,actor_type,actor_id,action,target_type,target_id,metadata)
      VALUES (gen_random_uuid(),NEW.organization_id,CASE WHEN actor IS NULL THEN 'system' ELSE 'user' END,actor,
        'budget.db_change','budget_account',NEW.id,jsonb_build_object('old_limit',OLD.limit_minor,'new_limit',NEW.limit_minor,
        'old_overrun',OLD.overrun_at,'new_overrun',NEW.overrun_at));
      RETURN NEW;
    END $$;
    CREATE TRIGGER budget_change_audit AFTER UPDATE OF limit_minor,overrun_at ON budget_accounts
      FOR EACH ROW EXECUTE FUNCTION budget_change_audit();
    """)


def downgrade():
    op.execute("""
    DROP TRIGGER budget_change_audit ON budget_accounts;
    DROP FUNCTION budget_change_audit();
    DROP FUNCTION worker_due_organizations();
    DROP POLICY worker_discovery ON task_runs;
    DROP POLICY worker_discovery ON tasks;
    DROP TRIGGER worker_run_guard ON task_runs;
    DROP FUNCTION worker_run_guard();
    CREATE OR REPLACE FUNCTION check_run_initial_state() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF NEW.status <> 'running' THEN RAISE EXCEPTION 'invalid initial run status' USING ERRCODE='23514'; END IF;
      PERFORM 1 FROM tasks WHERE id=NEW.task_id AND organization_id=NEW.organization_id AND state='running' FOR UPDATE;
      IF NOT FOUND THEN RAISE EXCEPTION 'task is not running' USING ERRCODE='23514'; END IF;
      RETURN NEW;
    END $$;
    CREATE OR REPLACE FUNCTION check_task_transition() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF NEW.state <> OLD.state AND ((OLD.state,NEW.state) NOT IN
        (('draft','ready'),('draft','cancelled'),('ready','running'),('ready','cancelled'),('running','review'),('running','done'),
         ('running','failed'),('running','blocked'),('running','ready'),('review','changes'),('review','done'),('changes','ready'),
         ('changes','cancelled'),('blocked','ready'),('blocked','cancelled'),('failed','ready'),('failed','cancelled'))
         OR (OLD.state='running' AND NEW.state='ready')) THEN
        RAISE EXCEPTION 'invalid task transition' USING ERRCODE='23514';
      END IF;
      RETURN NEW;
    END $$;
    ALTER TABLE task_runs DROP CONSTRAINT task_runs_status_check;
    ALTER TABLE task_runs ADD CONSTRAINT task_runs_status_check CHECK (status IN ('running','done','failed','cancelled'));
    ALTER TABLE task_runs DROP CONSTRAINT IF EXISTS task_runs_deadline_bounds;
    ALTER TABLE task_runs DROP COLUMN worker_kind, DROP COLUMN heartbeat_at, DROP COLUMN lease_expires_at, DROP COLUMN deadline_at;
    ALTER TABLE tasks DROP COLUMN max_retries;
    """)

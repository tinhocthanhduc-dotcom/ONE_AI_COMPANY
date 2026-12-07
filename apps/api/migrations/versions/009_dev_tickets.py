"""Dev dispatcher registry: one approved GitHub issue maps to one ONE task."""
from alembic import op

revision = "009_dev_tickets"
down_revision = "008_agent_binding"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(r"""
    CREATE TABLE dev_tickets (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      repo varchar(200) NOT NULL CHECK (repo ~ '^[a-z0-9_.-]+/[a-z0-9_.-]+$'),
      issue_number integer NOT NULL CHECK (issue_number > 0),
      task_id uuid NOT NULL, approval_id uuid NOT NULL,
      body_sha256 char(64) NOT NULL CHECK (body_sha256 ~ '^[0-9a-f]{64}$'),
      created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, id), UNIQUE (organization_id, repo, issue_number), UNIQUE (organization_id, task_id),
      FOREIGN KEY (organization_id, task_id) REFERENCES tasks(organization_id, id),
      FOREIGN KEY (organization_id, approval_id) REFERENCES approvals(organization_id, id)
    );
    CREATE FUNCTION check_dev_ticket_change() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE task_state text; task_retries integer;
    BEGIN
      IF TG_OP = 'UPDATE' AND (NEW.id, NEW.organization_id, NEW.repo, NEW.issue_number, NEW.task_id, NEW.created_at)
         IS DISTINCT FROM (OLD.id, OLD.organization_id, OLD.repo, OLD.issue_number, OLD.task_id, OLD.created_at) THEN
        RAISE EXCEPTION 'dev ticket identity is immutable' USING ERRCODE = '42501';
      END IF;
      SELECT state, max_retries INTO task_state, task_retries FROM tasks
        WHERE organization_id = NEW.organization_id AND id = NEW.task_id FOR UPDATE;
      IF NOT FOUND OR task_retries > 2 THEN
        RAISE EXCEPTION 'dev ticket task allows at most two revisions' USING ERRCODE = '23514';
      END IF;
      IF TG_OP = 'UPDATE' AND task_state = 'running'
         AND (NEW.approval_id, NEW.body_sha256) IS DISTINCT FROM (OLD.approval_id, OLD.body_sha256) THEN
        RAISE EXCEPTION 'cannot replace approval of a running dev ticket' USING ERRCODE = '23514';
      END IF;
      -- The approval must be a dev.dispatch request for this exact task and content.
      PERFORM 1 FROM approvals WHERE organization_id = NEW.organization_id AND id = NEW.approval_id
        AND task_id = NEW.task_id AND action_type = 'dev.dispatch'
        AND action_payload->>'repo' = NEW.repo
        AND action_payload->>'issue_number' = NEW.issue_number::text
        AND action_payload->>'body_sha256' = NEW.body_sha256;
      IF NOT FOUND THEN
        RAISE EXCEPTION 'approval does not match dev ticket' USING ERRCODE = '23514';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER dev_ticket_change BEFORE INSERT OR UPDATE ON dev_tickets
      FOR EACH ROW EXECUTE FUNCTION check_dev_ticket_change();
    CREATE TRIGGER dev_tickets_no_delete BEFORE DELETE ON dev_tickets
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE FUNCTION check_dev_task_revisions() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF NEW.max_retries > 2 AND EXISTS (SELECT 1 FROM dev_tickets
           WHERE organization_id = NEW.organization_id AND task_id = NEW.id) THEN
        RAISE EXCEPTION 'dev ticket task allows at most two revisions' USING ERRCODE = '23514';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER dev_task_revisions BEFORE UPDATE OF max_retries ON tasks
      FOR EACH ROW EXECUTE FUNCTION check_dev_task_revisions();
    -- Defence in depth: a dev ticket run may only be created by the dispatcher claim path,
    -- which marks the task in a transaction-local setting after re-checking the approval.
    CREATE FUNCTION check_dev_run_claim() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF EXISTS (SELECT 1 FROM dev_tickets WHERE organization_id = NEW.organization_id AND task_id = NEW.task_id)
         AND (NEW.worker_kind <> 'service'
              OR coalesce(current_setting('one.dev_dispatch_claim', true), '') <> NEW.task_id::text) THEN
        RAISE EXCEPTION 'dev ticket runs are created only by the dispatcher' USING ERRCODE = '42501';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER dev_run_claim BEFORE INSERT ON task_runs
      FOR EACH ROW EXECUTE FUNCTION check_dev_run_claim();
    -- Only an active owner may decide a dev.dispatch approval; checked at decision time.
    CREATE FUNCTION check_dev_dispatch_decision() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF NEW.action_type = 'dev.dispatch' AND NEW.decided_by IS NOT NULL AND OLD.decided_by IS NULL
         AND NOT EXISTS (SELECT 1 FROM memberships WHERE organization_id = NEW.organization_id
           AND user_id = NEW.decided_by AND role = 'owner' AND status = 'active' AND deleted_at IS NULL) THEN
        RAISE EXCEPTION 'only an active owner may decide dev.dispatch' USING ERRCODE = '42501';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER dev_dispatch_decision BEFORE UPDATE ON approvals
      FOR EACH ROW EXECUTE FUNCTION check_dev_dispatch_decision();
    REVOKE ALL ON dev_tickets FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON dev_tickets TO one_app;
    GRANT UPDATE (approval_id, body_sha256, updated_at) ON dev_tickets TO one_app;
    ALTER TABLE dev_tickets ENABLE ROW LEVEL SECURITY;
    ALTER TABLE dev_tickets FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON dev_tickets
      USING (organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid)
      WITH CHECK (organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid);
    """)


def downgrade():
    # Refuse to drop a non-empty registry: the issue-to-task binding would be lost.
    op.execute("""
    ALTER TABLE dev_tickets NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM dev_tickets) THEN
        RAISE EXCEPTION 'dev ticket bindings would be lost';
      END IF;
    END $$;
    DROP TRIGGER dev_dispatch_decision ON approvals;
    DROP FUNCTION check_dev_dispatch_decision();
    DROP TRIGGER dev_run_claim ON task_runs;
    DROP FUNCTION check_dev_run_claim();
    DROP TRIGGER dev_task_revisions ON tasks;
    DROP FUNCTION check_dev_task_revisions();
    DROP TABLE dev_tickets;
    DROP FUNCTION check_dev_ticket_change();
    """)

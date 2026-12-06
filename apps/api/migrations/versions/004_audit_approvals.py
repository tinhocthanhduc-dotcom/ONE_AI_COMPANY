"""Audit events, policy versions, minimal agents, approvals, outbound actions."""
from alembic import op

revision = "004_audit_approvals"
down_revision = "003_tasks"
branch_labels = None
depends_on = None

TABLES = ("audit_events", "policy_versions", "agents", "approvals", "outbound_actions")


def upgrade():
    op.execute("""
    -- Append-only guard. Only a superuser maintenance job (retention purge,
    -- isolated test teardown) may remove rows; the owner and app roles may not.
    CREATE FUNCTION forbid_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) THEN
        RETURN COALESCE(NEW, OLD);
      END IF;
      RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = '42501';
    END $$;

    CREATE TABLE audit_events (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      actor_type text NOT NULL CHECK (actor_type IN ('user','agent','system')),
      actor_id uuid, action varchar(100) NOT NULL, target_type varchar(50), target_id uuid,
      request_id varchar(64), ip_hash varchar(64),
      metadata jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(metadata) = 'object'),
      created_at timestamptz NOT NULL DEFAULT now(),
      CHECK (actor_type = 'system' OR actor_id IS NOT NULL)
    );
    CREATE INDEX audit_events_org_time ON audit_events (organization_id, created_at, id);
    CREATE TRIGGER audit_events_append_only BEFORE UPDATE OR DELETE ON audit_events
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER audit_events_no_truncate BEFORE TRUNCATE ON audit_events
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();

    CREATE TABLE policy_versions (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      version integer NOT NULL CHECK (version > 0),
      document jsonb NOT NULL CHECK (jsonb_typeof(document) = 'object'),
      created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, version), UNIQUE (organization_id, id),
      FOREIGN KEY (organization_id, created_by) REFERENCES memberships(organization_id, user_id)
    );
    CREATE FUNCTION check_policy_version() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF NEW.version <> (SELECT coalesce(max(version), 0) + 1 FROM policy_versions
                         WHERE organization_id = NEW.organization_id) THEN
        RAISE EXCEPTION 'policy version must increase by one' USING ERRCODE = '23514';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER policy_version_sequence BEFORE INSERT ON policy_versions
      FOR EACH ROW EXECUTE FUNCTION check_policy_version();
    CREATE TRIGGER policy_versions_append_only BEFORE UPDATE OR DELETE ON policy_versions
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

    -- Minimal agent identity so approvals can reference a real agent principal.
    -- Tools, budget and policy columns belong to later tickets.
    CREATE TABLE agents (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      role_key varchar(50) NOT NULL, status text NOT NULL CHECK (status IN ('active','suspended')),
      created_at timestamptz NOT NULL DEFAULT now(), UNIQUE (organization_id, id)
    );

    CREATE TABLE approvals (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      task_id uuid NOT NULL, action_type varchar(100) NOT NULL,
      action_payload jsonb NOT NULL, action_hash char(64) NOT NULL,
      policy_version_id uuid NOT NULL,
      requested_by_type text NOT NULL CHECK (requested_by_type IN ('user','agent')),
      requested_by uuid NOT NULL,
      requested_by_user uuid GENERATED ALWAYS AS (CASE WHEN requested_by_type='user' THEN requested_by END) STORED,
      requested_by_agent uuid GENERATED ALWAYS AS (CASE WHEN requested_by_type='agent' THEN requested_by END) STORED,
      status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected')),
      decision text CHECK (decision IN ('approved','rejected')),
      decided_by uuid, decided_at timestamptz,
      expires_at timestamptz NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, id),
      FOREIGN KEY (organization_id, task_id) REFERENCES tasks(organization_id, id),
      FOREIGN KEY (organization_id, policy_version_id) REFERENCES policy_versions(organization_id, id),
      FOREIGN KEY (organization_id, requested_by_user) REFERENCES memberships(organization_id, user_id),
      FOREIGN KEY (organization_id, requested_by_agent) REFERENCES agents(organization_id, id),
      -- decided_by is always a human member: the FK targets memberships, never agents.
      FOREIGN KEY (organization_id, decided_by) REFERENCES memberships(organization_id, user_id),
      CHECK (decided_by IS NULL OR decided_by <> requested_by),
      -- A decided approval must carry the full decision: who, what and when. Every operand is
      -- NOT NULL-guarded so the CHECK always evaluates to TRUE or FALSE, never NULL.
      CHECK ((status = 'pending' AND decision IS NULL AND decided_by IS NULL AND decided_at IS NULL)
          OR (status <> 'pending' AND decision IS NOT NULL AND decision = status
              AND decided_by IS NOT NULL AND decided_at IS NOT NULL)),
      CHECK (expires_at > created_at)
    );
    CREATE FUNCTION check_approval_change() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'pending' THEN
          RAISE EXCEPTION 'approval must start pending' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
      END IF;
      IF OLD.status <> 'pending' THEN
        RAISE EXCEPTION 'decided approval is immutable' USING ERRCODE = '42501';
      END IF;
      IF (NEW.id, NEW.organization_id, NEW.task_id, NEW.action_type, NEW.action_payload,
          NEW.action_hash, NEW.policy_version_id, NEW.requested_by_type, NEW.requested_by,
          NEW.expires_at, NEW.created_at)
         IS DISTINCT FROM
         (OLD.id, OLD.organization_id, OLD.task_id, OLD.action_type, OLD.action_payload,
          OLD.action_hash, OLD.policy_version_id, OLD.requested_by_type, OLD.requested_by,
          OLD.expires_at, OLD.created_at) THEN
        RAISE EXCEPTION 'only the decision may change' USING ERRCODE = '42501';
      END IF;
      IF OLD.expires_at <= now() THEN
        RAISE EXCEPTION 'approval expired' USING ERRCODE = '23514';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER approval_change BEFORE INSERT OR UPDATE ON approvals
      FOR EACH ROW EXECUTE FUNCTION check_approval_change();
    CREATE TRIGGER approvals_no_delete BEFORE DELETE ON approvals
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

    CREATE TABLE outbound_actions (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      approval_id uuid NOT NULL, execution_key uuid NOT NULL, channel varchar(50) NOT NULL,
      status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending','sending','sent','failed','needs_reconciliation')),
      claimed_by uuid, lease_expires_at timestamptz, provider_message_id varchar(255),
      attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0), last_error_code varchar(100),
      created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, approval_id), UNIQUE (organization_id, execution_key),
      FOREIGN KEY (organization_id, approval_id) REFERENCES approvals(organization_id, id)
    );
    CREATE FUNCTION check_outbound_change() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'pending' THEN
          RAISE EXCEPTION 'outbound action must start pending' USING ERRCODE = '23514';
        END IF;
        PERFORM 1 FROM approvals WHERE id = NEW.approval_id
          AND organization_id = NEW.organization_id AND status = 'approved'
          AND decision = 'approved' AND decided_by IS NOT NULL AND decided_at IS NOT NULL
          AND expires_at > now();
        IF NOT FOUND THEN
          RAISE EXCEPTION 'approval is not approved' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
      END IF;
      IF (NEW.approval_id, NEW.execution_key, NEW.organization_id, NEW.channel)
         IS DISTINCT FROM (OLD.approval_id, OLD.execution_key, OLD.organization_id, OLD.channel) THEN
        RAISE EXCEPTION 'outbound identity is immutable' USING ERRCODE = '42501';
      END IF;
      IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
           (OLD.status = 'pending' AND NEW.status = 'sending')
        OR (OLD.status = 'sending' AND NEW.status IN ('sent','failed','needs_reconciliation'))
        OR (OLD.status = 'failed' AND NEW.status = 'sending')
        OR (OLD.status = 'needs_reconciliation' AND NEW.status IN ('sent','failed'))) THEN
        RAISE EXCEPTION 'invalid outbound transition % -> %', OLD.status, NEW.status
          USING ERRCODE = '23514';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER outbound_change BEFORE INSERT OR UPDATE ON outbound_actions
      FOR EACH ROW EXECUTE FUNCTION check_outbound_change();
    CREATE TRIGGER outbound_no_delete BEFORE DELETE ON outbound_actions
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

    REVOKE ALL ON audit_events, policy_versions, agents, approvals, outbound_actions FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON audit_events, policy_versions TO one_app;
    GRANT SELECT ON agents TO one_app;
    GRANT SELECT, INSERT, UPDATE ON approvals, outbound_actions TO one_app;
    """)
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        predicate = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
        op.execute(f"CREATE POLICY tenant_isolation ON {table} USING ({predicate}) WITH CHECK ({predicate})")


def downgrade():
    # Rollback destroys audit and approval history; run only after backup and Founder approval.
    op.execute("""
    DROP TABLE outbound_actions, approvals, agents, policy_versions, audit_events;
    DROP FUNCTION check_outbound_change(), check_approval_change(), check_policy_version(), forbid_mutation();
    """)

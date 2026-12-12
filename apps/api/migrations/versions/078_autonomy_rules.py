"""ONE-149 (ADR-0007 C12, GOVERNANCE v0.5 "Gửi theo quy tắc tự quyền (A+)", ADR-0005 D9): rules the owner approves
before any message is sent without his approval of that message. This PR runs them as a dry run only: ONE records
which AI-written messages a rule would have sent; nothing leaves ONE.

- `autonomy_rules`: one rule = kind, template keys + their hashes, channel, daily limit, amount cap, sending hours,
  days of validity. Proposed by the department agent as an `autonomy.rule` approval (hash of the whole rule) that only
  the owner decides. pending -> active | rejected; active -> paused | expired. A rule never becomes active again: a
  new approval makes a new rule. Its content cannot change after it is created.
- `autonomy_sends`: append-only record of each message a rule took (dry run now; real channel later), with the hash
  of the text. One per draft.
"""
from alembic import op

revision = "078_autonomy_rules"
down_revision = "077_draft_original_guard"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    CREATE TABLE autonomy_rules (
      id uuid PRIMARY KEY,
      organization_id uuid NOT NULL REFERENCES organizations(id),
      kind varchar(30) NOT NULL CHECK (kind IN ('collect_remind')),
      template_hashes jsonb NOT NULL CHECK (jsonb_typeof(template_hashes) = 'object'),
      channel varchar(20) NOT NULL CHECK (channel IN ('dry_run')),
      daily_limit integer NOT NULL CHECK (daily_limit BETWEEN 1 AND 200),
      max_amount_minor bigint NOT NULL CHECK (max_amount_minor BETWEEN 1 AND 5000000),
      send_from_hour smallint NOT NULL CHECK (send_from_hour BETWEEN 8 AND 19),
      send_to_hour smallint NOT NULL CHECK (send_to_hour BETWEEN 9 AND 20),
      valid_days smallint NOT NULL CHECK (valid_days BETWEEN 1 AND 30),
      rule_hash char(64) NOT NULL,
      task_id uuid NOT NULL,
      approval_id uuid NOT NULL,
      status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'active', 'rejected', 'paused', 'expired')),
      created_by uuid NOT NULL,
      approved_by uuid,
      approved_at timestamptz,
      valid_until timestamptz,
      stopped_reason varchar(30),
      stopped_at timestamptz,
      created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, id),
      UNIQUE (approval_id),
      FOREIGN KEY (organization_id, task_id) REFERENCES tasks(organization_id, id),
      FOREIGN KEY (organization_id, approval_id) REFERENCES approvals(organization_id, id),
      FOREIGN KEY (organization_id, created_by) REFERENCES memberships(organization_id, user_id),
      FOREIGN KEY (organization_id, approved_by) REFERENCES memberships(organization_id, user_id),
      CHECK (send_from_hour < send_to_hour),
      CHECK ((approved_by IS NULL) = (approved_at IS NULL)),
      CHECK ((approved_at IS NULL) = (valid_until IS NULL)),
      CHECK (status IN ('pending', 'rejected') OR approved_at IS NOT NULL),
      CHECK (valid_until IS NULL OR valid_until <= approved_at + make_interval(days => valid_days)),
      CHECK ((status IN ('paused', 'expired', 'rejected')) = (stopped_at IS NOT NULL))
    );
    -- One running rule per kind (review #316 I3): limits never add up across rules.
    CREATE UNIQUE INDEX autonomy_rules_active ON autonomy_rules (organization_id, kind) WHERE status = 'active';
    REVOKE ALL ON autonomy_rules FROM PUBLIC, one_app;
    GRANT SELECT ON autonomy_rules TO one_app;
    GRANT INSERT (id, organization_id, kind, template_hashes, channel, daily_limit, max_amount_minor, send_from_hour,
      send_to_hour, valid_days, rule_hash, task_id, approval_id, created_by) ON autonomy_rules TO one_app;
    GRANT UPDATE (status, approved_by, approved_at, valid_until, stopped_reason, stopped_at) ON autonomy_rules TO one_app;
    ALTER TABLE autonomy_rules ENABLE ROW LEVEL SECURITY;
    ALTER TABLE autonomy_rules FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON autonomy_rules USING ({TENANT}) WITH CHECK ({TENANT});

    -- pending -> active | rejected (once); active -> paused | expired; nothing comes back to active.
    CREATE FUNCTION autonomy_rules_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'autonomy rules are kept';
      END IF;
      IF NEW.status = OLD.status THEN
        IF NEW.approved_by IS DISTINCT FROM OLD.approved_by OR NEW.approved_at IS DISTINCT FROM OLD.approved_at
            OR NEW.valid_until IS DISTINCT FROM OLD.valid_until OR NEW.stopped_reason IS DISTINCT FROM OLD.stopped_reason
            OR NEW.stopped_at IS DISTINCT FROM OLD.stopped_at THEN
          RAISE EXCEPTION 'autonomy rule cannot change';
        END IF;
        RETURN NEW;
      END IF;
      IF NOT ((OLD.status = 'pending' AND NEW.status IN ('active', 'rejected'))
              OR (OLD.status = 'active' AND NEW.status IN ('paused', 'expired'))) THEN
        RAISE EXCEPTION 'autonomy rule cannot go from % to %', OLD.status, NEW.status;
      END IF;
      -- Review #316 I2: a rule runs only behind the owner's own approved decision on its exact hash.
      IF NEW.status = 'active' AND NOT EXISTS (
          SELECT 1 FROM approvals a JOIN memberships m
            ON m.organization_id = a.organization_id AND m.user_id = a.decided_by
          WHERE a.id = NEW.approval_id AND a.organization_id = NEW.organization_id
            AND a.action_type = 'autonomy.rule' AND a.status = 'approved' AND a.action_hash = NEW.rule_hash
            AND a.decided_by = NEW.approved_by AND m.role = 'owner'
            AND NEW.valid_until <= now() + make_interval(days => NEW.valid_days)) THEN
        RAISE EXCEPTION 'autonomy rule needs the owner approval';
      END IF;
      IF OLD.status = 'active' AND (NEW.approved_by IS DISTINCT FROM OLD.approved_by
          OR NEW.approved_at IS DISTINCT FROM OLD.approved_at OR NEW.valid_until IS DISTINCT FROM OLD.valid_until) THEN
        RAISE EXCEPTION 'autonomy rule approval cannot change';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER autonomy_rules_once BEFORE UPDATE OR DELETE ON autonomy_rules
      FOR EACH ROW EXECUTE FUNCTION autonomy_rules_guard();

    CREATE TABLE autonomy_sends (
      id uuid PRIMARY KEY,
      organization_id uuid NOT NULL REFERENCES organizations(id),
      rule_id uuid NOT NULL,
      draft_id uuid NOT NULL,
      case_id uuid NOT NULL,
      template_key varchar(60) NOT NULL,
      content_hash char(64) NOT NULL,
      mode varchar(20) NOT NULL CHECK (mode IN ('dry_run')),
      amount_minor bigint NOT NULL CHECK (amount_minor >= 0),
      created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (draft_id),  -- no FK: drafts are purged after 90 days, this record stays
      FOREIGN KEY (organization_id, rule_id) REFERENCES autonomy_rules(organization_id, id),
      FOREIGN KEY (organization_id, case_id) REFERENCES cases(organization_id, id)
    );
    CREATE INDEX autonomy_sends_rule_day ON autonomy_sends (rule_id, created_at);
    REVOKE ALL ON autonomy_sends FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON autonomy_sends TO one_app;
    ALTER TABLE autonomy_sends ENABLE ROW LEVEL SECURITY;
    ALTER TABLE autonomy_sends FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON autonomy_sends USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER autonomy_sends_no_update BEFORE UPDATE ON autonomy_sends
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER autonomy_sends_no_delete BEFORE DELETE ON autonomy_sends
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    """)


def downgrade():
    op.execute("""
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM autonomy_rules) THEN
        RAISE EXCEPTION 'autonomy rules would be lost';
      END IF;
    END $$;
    DROP TABLE autonomy_sends;
    DROP TABLE autonomy_rules;
    DROP FUNCTION autonomy_rules_guard();
    """)

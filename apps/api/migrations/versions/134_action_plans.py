"""ONE-239 (ADR-0010): nothing ONE plans reaches an app before the owner approved the plan (DATA-CONTRACT §161).

- action_plans: one row per plan ONE made by itself that hands work to the apps (month, top-up), with its deadline and
  the owner's answer. A plan is decided once; the row is never deleted.
- content_plan_items.status 'proposed': an item of a plan that waits. Every query on 'planned' leaves it out, so an app
  never sees it. `action_plan_id` says which plan it came with (NULL: a person made it, or it is older than this).
- staff_targets.action_plan_id: the plan whose split wrote the target; the app reads it once the plan is approved.

Rows from before this migration belong to no plan and stay as they are: they were handed over already.
"""
import migration_sql
from alembic import op

revision = "134_action_plans"
down_revision = "133_platform_notices"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    CREATE TABLE action_plans (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      kind varchar(10) NOT NULL CHECK (kind IN ('month', 'topup')),
      period_start date NOT NULL,
      expires_on date NOT NULL CHECK (expires_on >= period_start),
      status varchar(10) NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected', 'expired', 'empty')),
      with_targets boolean NOT NULL DEFAULT false CHECK (NOT with_targets OR status = 'approved'),
      decided_by uuid, decided_at timestamptz,
      created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, id), UNIQUE (organization_id, kind, period_start),
      FOREIGN KEY (organization_id, decided_by) REFERENCES memberships(organization_id, user_id),
      CHECK ((status IN ('approved', 'rejected')) = (decided_by IS NOT NULL)),
      CHECK ((status = 'pending') = (decided_at IS NULL))
    );
    ALTER TABLE action_plans ENABLE ROW LEVEL SECURITY;
    ALTER TABLE action_plans FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON action_plans USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE FUNCTION action_plans_once() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF OLD.status <> 'pending' THEN RAISE EXCEPTION 'action plan already decided'; END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER action_plans_once BEFORE UPDATE ON action_plans FOR EACH ROW EXECUTE FUNCTION action_plans_once();
    CREATE TRIGGER action_plans_no_delete BEFORE DELETE ON action_plans FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER action_plans_no_truncate BEFORE TRUNCATE ON action_plans
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    REVOKE ALL ON action_plans FROM PUBLIC, one_app;
    GRANT SELECT ON action_plans TO one_app;
    GRANT INSERT (id, organization_id, kind, period_start, expires_on) ON action_plans TO one_app;
    GRANT UPDATE (status, with_targets, decided_by, decided_at) ON action_plans TO one_app;

    ALTER TABLE content_plan_items ADD COLUMN action_plan_id uuid;
    ALTER TABLE content_plan_items DROP CONSTRAINT content_plan_items_status_check;
    ALTER TABLE content_plan_items
      ADD CONSTRAINT content_plan_items_status_check CHECK (status IN ('planned', 'skipped', 'proposed')),
      ADD CONSTRAINT content_plan_items_proposed_check
        CHECK (status <> 'proposed' OR (action_plan_id IS NOT NULL AND app_id IS NULL)),
      ADD CONSTRAINT content_plan_items_action_plan_fk FOREIGN KEY (organization_id, action_plan_id)
        REFERENCES action_plans(organization_id, id);
    CREATE INDEX content_plan_items_action_plan ON content_plan_items (action_plan_id) WHERE action_plan_id IS NOT NULL;

    ALTER TABLE staff_targets ADD COLUMN action_plan_id uuid;
    ALTER TABLE staff_targets ADD CONSTRAINT staff_targets_action_plan_fk FOREIGN KEY (organization_id, action_plan_id)
      REFERENCES action_plans(organization_id, id);
    GRANT INSERT (action_plan_id), UPDATE (action_plan_id) ON staff_targets TO one_app;
    """)
    migration_sql.change_reset_tables(op, add={"action_plans"})


def downgrade():
    migration_sql.change_reset_tables(op, drop={"action_plans"})
    op.execute("""
    ALTER TABLE action_plans NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      -- Without the gate, a waiting or refused plan would be handed to the apps.
      IF EXISTS (SELECT 1 FROM action_plans) THEN RAISE EXCEPTION 'action plans would be lost'; END IF;
    END $$;
    ALTER TABLE staff_targets DROP COLUMN action_plan_id;
    ALTER TABLE content_plan_items
      DROP CONSTRAINT content_plan_items_proposed_check,
      DROP CONSTRAINT content_plan_items_status_check,
      DROP COLUMN action_plan_id;
    ALTER TABLE content_plan_items
      ADD CONSTRAINT content_plan_items_status_check CHECK (status IN ('planned', 'skipped'));
    DROP TABLE action_plans;
    DROP FUNCTION action_plans_once();
    """)

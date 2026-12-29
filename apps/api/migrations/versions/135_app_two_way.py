"""ONE-240 (ADR-0010 đợt 3): what the apps answer to ONE's work, and what they plan by themselves (DATA-CONTRACT §162).

- app_outbox.status 'skipped' with skip_reason: the app did not send a message ONE handed over (its own message went
  first, the owner turned ONE's lane off in the app, or the lane's daily cap was reached).
- content_plan_items.skip_reason: why the app that took an item dropped it. NULL: an older app gave none, or the item is
  not dropped by an app.
- app_schedules: the days ahead each app planned by itself (one row per app, replaced as a whole by each sync), so ONE
  does not propose a post for a day and channel the app fills already. Channel, day and topic only.
"""
import migration_sql
from alembic import op

revision = "135_app_two_way"
down_revision = "134_action_plans"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
STATUSES = "'queued', 'claimed', 'sent', 'no_chat', 'failed', 'cancelled'"
# The guard of migration 125; a message the app left unsent is closed like a sent one.
GUARD = """
    CREATE OR REPLACE FUNCTION app_outbox_guard() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
    BEGIN
      IF (NEW.id, NEW.organization_id, NEW.draft_id, NEW.case_id, NEW.app_id, NEW.customer_code, NEW.source_id,
          NEW.template_key, NEW.body, NEW.body_hash, NEW.queued_by, NEW.queued_at, NEW.rule_id)
         IS DISTINCT FROM (OLD.id, OLD.organization_id, OLD.draft_id, OLD.case_id, OLD.app_id, OLD.customer_code,
          OLD.source_id, OLD.template_key, OLD.body, OLD.body_hash, OLD.queued_by, OLD.queued_at, OLD.rule_id) THEN
        RAISE EXCEPTION 'app_outbox message is fixed';
      END IF;
      IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
           (OLD.status = 'queued' AND NEW.status IN ('claimed', 'cancelled'))
        OR (OLD.status = 'claimed' AND NEW.status IN ('claimed', 'sent', 'no_chat', 'failed'{skipped}))) THEN
        RAISE EXCEPTION 'app_outbox status % -> % not allowed', OLD.status, NEW.status;
      END IF;
      IF OLD.status IN ('sent', 'no_chat', 'failed', 'cancelled'{skipped}) THEN
        RAISE EXCEPTION 'app_outbox row is closed';
      END IF;
      -- A message of a rule that stopped never reaches the app.
      IF NEW.rule_id IS NOT NULL AND NEW.status = 'claimed' AND NOT EXISTS (
          SELECT 1 FROM autonomy_rules r WHERE r.id = NEW.rule_id AND r.organization_id = NEW.organization_id
            AND r.status = 'active' AND r.channel = 'app_zalo' AND r.valid_until > now()) THEN
        RAISE EXCEPTION 'the autonomy rule of this message is not running';
      END IF;
      RETURN NEW;
    END $$;"""


def upgrade():
    op.execute(f"""
    ALTER TABLE app_outbox DROP CONSTRAINT app_outbox_status_check;
    ALTER TABLE app_outbox ADD COLUMN skip_reason varchar(12),
      ADD CONSTRAINT app_outbox_status_check CHECK (status IN ({STATUSES}, 'skipped')),
      ADD CONSTRAINT app_outbox_skip_reason_check CHECK ((status = 'skipped') = (skip_reason IS NOT NULL)
        AND (skip_reason IS NULL OR skip_reason IN ('app_sent', 'app_off', 'over_cap')));
    GRANT UPDATE (skip_reason) ON app_outbox TO one_app;
    {GUARD.format(skipped=", 'skipped'")}

    ALTER TABLE content_plan_items ADD COLUMN skip_reason varchar(12),
      ADD CONSTRAINT content_plan_items_skip_reason_check CHECK (skip_reason IS NULL
        OR (skipped_by_app AND skip_reason IN ('app_taken', 'over_cap', 'app_user')));
    GRANT UPDATE (skip_reason) ON content_plan_items TO one_app;

    CREATE TABLE app_schedules (
      organization_id uuid NOT NULL REFERENCES organizations(id),
      app_id uuid NOT NULL,
      from_on date NOT NULL,
      days integer NOT NULL CHECK (days BETWEEN 1 AND 31),
      items jsonb NOT NULL CHECK (jsonb_typeof(items) = 'array'),
      off_channels text[] NOT NULL DEFAULT '{{}}',
      received_at timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY (organization_id, app_id),
      FOREIGN KEY (organization_id, app_id) REFERENCES connected_apps(organization_id, id)
    );
    REVOKE ALL ON app_schedules FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON app_schedules TO one_app;
    GRANT UPDATE (from_on, days, items, off_channels, received_at) ON app_schedules TO one_app;
    ALTER TABLE app_schedules ENABLE ROW LEVEL SECURITY;
    ALTER TABLE app_schedules FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON app_schedules USING ({TENANT}) WITH CHECK ({TENANT});
    """)
    migration_sql.change_reset_tables(op, add={"app_schedules"})


def downgrade():
    migration_sql.change_reset_tables(op, drop={"app_schedules"})
    # The owner role does not bypass FORCE ROW LEVEL SECURITY: without this the update would see no rows.
    op.execute(f"""
    DROP TABLE app_schedules;
    ALTER TABLE content_plan_items DROP COLUMN skip_reason;
    ALTER TABLE app_outbox NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE app_outbox DISABLE TRIGGER USER;
    ALTER TABLE app_outbox DROP CONSTRAINT app_outbox_skip_reason_check, DROP CONSTRAINT app_outbox_status_check;
    UPDATE app_outbox SET status = 'failed' WHERE status = 'skipped';
    ALTER TABLE app_outbox DROP COLUMN skip_reason,
      ADD CONSTRAINT app_outbox_status_check CHECK (status IN ({STATUSES}));
    ALTER TABLE app_outbox ENABLE TRIGGER USER;
    ALTER TABLE app_outbox FORCE ROW LEVEL SECURITY;
    {GUARD.format(skipped="")}
    """)

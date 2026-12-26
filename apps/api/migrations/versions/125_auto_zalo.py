"""ONE-225: a rule the owner approved may send its debt reminders by Zalo through the connected sales app.

Founder 26/12/2026 06:57 VN chose "Cho làm, mặc định tắt". Nothing is turned on here: a rule for the channel `app_zalo`
runs only after the owner approves it (078), and any rule that exists stays the dry run it was.

- autonomy_rules.channel / autonomy_sends.mode gain `app_zalo`; a draft is taken once per mode, so a message only
  recorded by a dry run may still be sent by a real rule.
- app_outbox.rule_id: the message was queued by this rule, not by the owner's own click. The database itself checks
  that the rule is running, that autonomy_sends holds the same draft and text hash (the technical approval), and that
  the rule still runs when the app takes the message.
- outbox_reactions: the app says a customer complained or asked for no more messages after one of ONE's messages
  (no text, no name). connected_apps.reactions_at: when the app last reported, even nothing; without a recent report no
  rule may send, because a complaint would go unseen.
"""
import migration_sql
from alembic import op

revision = "125_auto_zalo"
down_revision = "124_more_agent_work"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
GUARD = """
    CREATE OR REPLACE FUNCTION app_outbox_guard() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
    BEGIN
      IF (NEW.id, NEW.organization_id, NEW.draft_id, NEW.case_id, NEW.app_id, NEW.customer_code, NEW.source_id,
          NEW.template_key, NEW.body, NEW.body_hash, NEW.queued_by, NEW.queued_at{new})
         IS DISTINCT FROM (OLD.id, OLD.organization_id, OLD.draft_id, OLD.case_id, OLD.app_id, OLD.customer_code,
          OLD.source_id, OLD.template_key, OLD.body, OLD.body_hash, OLD.queued_by, OLD.queued_at{old}) THEN
        RAISE EXCEPTION 'app_outbox message is fixed';
      END IF;
      IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
           (OLD.status = 'queued' AND NEW.status IN ('claimed', 'cancelled'))
        OR (OLD.status = 'claimed' AND NEW.status IN ('claimed', 'sent', 'no_chat', 'failed'))) THEN
        RAISE EXCEPTION 'app_outbox status % -> % not allowed', OLD.status, NEW.status;
      END IF;
      IF OLD.status IN ('sent', 'no_chat', 'failed', 'cancelled') THEN
        RAISE EXCEPTION 'app_outbox row is closed';
      END IF;{rule}
      RETURN NEW;
    END $$;"""
RUNNING = """SELECT 1 FROM autonomy_rules r WHERE r.id = NEW.rule_id AND r.organization_id = NEW.organization_id
            AND r.status = 'active' AND r.channel = 'app_zalo' AND r.valid_until > now()"""


def _channels(values):
    op.execute(f"""
    ALTER TABLE autonomy_rules DROP CONSTRAINT autonomy_rules_channel_check;
    ALTER TABLE autonomy_rules ADD CONSTRAINT autonomy_rules_channel_check CHECK (channel IN ({values}));
    ALTER TABLE autonomy_sends DROP CONSTRAINT autonomy_sends_mode_check;
    ALTER TABLE autonomy_sends ADD CONSTRAINT autonomy_sends_mode_check CHECK (mode IN ({values}));
    """)


def upgrade():
    _channels("'dry_run', 'app_zalo'")
    op.execute(f"""
    ALTER TABLE autonomy_sends DROP CONSTRAINT autonomy_sends_draft_id_key;
    ALTER TABLE autonomy_sends ADD CONSTRAINT autonomy_sends_draft_mode_key UNIQUE (draft_id, mode);

    ALTER TABLE connected_apps ADD COLUMN reactions_at timestamptz;
    GRANT UPDATE (reactions_at) ON connected_apps TO one_app;

    ALTER TABLE app_outbox ADD COLUMN rule_id uuid;
    ALTER TABLE app_outbox ADD CONSTRAINT app_outbox_rule_fk
      FOREIGN KEY (organization_id, rule_id) REFERENCES autonomy_rules(organization_id, id);
    GRANT INSERT (rule_id) ON app_outbox TO one_app;
    CREATE INDEX app_outbox_rule ON app_outbox (rule_id, status) WHERE rule_id IS NOT NULL;
    {GUARD.format(new=", NEW.rule_id", old=", OLD.rule_id", rule=f'''
      -- A message of a rule that stopped never reaches the app.
      IF NEW.rule_id IS NOT NULL AND NEW.status = 'claimed' AND NOT EXISTS ({RUNNING}) THEN
        RAISE EXCEPTION 'the autonomy rule of this message is not running';
      END IF;''')}
    CREATE FUNCTION app_outbox_rule_guard() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
    BEGIN
      IF NOT EXISTS ({RUNNING} AND r.approved_by = NEW.queued_by) OR NOT EXISTS (
          SELECT 1 FROM autonomy_sends s WHERE s.organization_id = NEW.organization_id AND s.rule_id = NEW.rule_id
            AND s.draft_id = NEW.draft_id AND s.case_id = NEW.case_id AND s.mode = 'app_zalo'
            AND s.template_key = NEW.template_key AND s.content_hash = NEW.body_hash) THEN
        RAISE EXCEPTION 'app_outbox rule message needs a running rule and its record';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER app_outbox_rule_guard BEFORE INSERT ON app_outbox FOR EACH ROW WHEN (NEW.rule_id IS NOT NULL)
      EXECUTE FUNCTION app_outbox_rule_guard();

    CREATE TABLE outbox_reactions (
      id uuid PRIMARY KEY,
      organization_id uuid NOT NULL REFERENCES organizations(id),
      outbox_id uuid NOT NULL,
      kind varchar(10) NOT NULL CHECK (kind IN ('complaint', 'opt_out')),
      created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, outbox_id, kind),
      FOREIGN KEY (organization_id, outbox_id) REFERENCES app_outbox(organization_id, id) ON DELETE CASCADE
    );
    CREATE INDEX outbox_reactions_time ON outbox_reactions (organization_id, created_at);
    REVOKE ALL ON outbox_reactions FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON outbox_reactions TO one_app;
    ALTER TABLE outbox_reactions ENABLE ROW LEVEL SECURITY;
    ALTER TABLE outbox_reactions FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON outbox_reactions USING ({TENANT}) WITH CHECK ({TENANT});
    """)
    # A platform reset empties it too (tenant_tables.RESET, migration 102's platform_reset_tables).
    migration_sql.change_reset_tables(op, add={"outbox_reactions"})


def downgrade():
    # The owner role does not bypass FORCE ROW LEVEL SECURITY: without this the check would see no rows.
    op.execute("""
    ALTER TABLE autonomy_rules NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE outbox_reactions NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM autonomy_rules WHERE channel = 'app_zalo') OR EXISTS (SELECT 1 FROM outbox_reactions) THEN
        RAISE EXCEPTION 'rules that sent messages, or what customers answered, would be lost';
      END IF;
    END $$;
    ALTER TABLE autonomy_rules FORCE ROW LEVEL SECURITY;
    """)
    migration_sql.change_reset_tables(op, drop={"outbox_reactions"})
    op.execute(f"""
    DROP TABLE outbox_reactions;
    DROP TRIGGER app_outbox_rule_guard ON app_outbox;
    DROP FUNCTION app_outbox_rule_guard();
    {GUARD.format(new="", old="", rule="")}
    ALTER TABLE app_outbox DROP COLUMN rule_id;
    ALTER TABLE connected_apps DROP COLUMN reactions_at;
    ALTER TABLE autonomy_sends DROP CONSTRAINT autonomy_sends_draft_mode_key;
    ALTER TABLE autonomy_sends ADD CONSTRAINT autonomy_sends_draft_id_key UNIQUE (draft_id);
    """)
    _channels("'dry_run'")

"""ONE-161: switches per kind of outgoing message, and the log of what the apps sent (DATA-CONTRACT §110).

Founder 15/12/2026 14:11 VN approved the "Tin gửi đi" page: ONE decides what goes out; the sales app and the marketing
app only send, read the owner's switches before each round and report what they sent.

- `send_switches`: one row per kind the owner has switched (no row = on, as before this page). The kind
  `customer_all` is the master switch: off stops every kind sent to customers (not the owner's own morning brief).
- `sent_messages`: what a connected app sent (or did not send, with a reason) that ONE did not queue itself. ONE's own
  queued messages stay in app_outbox. A row names the customer by its code in the app's software, never by text;
  broadcasts carry only a count. Rows are kept 90 days.
- `connected_apps.scopes` gains `sends.log`: read the switches and write the log.
"""
from alembic import op

revision = "087_send_switches"
down_revision = "086_app_reviews"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
SCOPES_OLD = ("ARRAY['inquiries.read', 'tasks.write', 'results.write', 'briefs.read', 'inquiries.write', "
              "'messages.send', 'content.read', 'reports.read', 'reviews.write', 'reviews.reply']")
SCOPES_NEW = ("ARRAY['inquiries.read', 'tasks.write', 'results.write', 'briefs.read', 'inquiries.write', "
              "'messages.send', 'content.read', 'reports.read', 'reviews.write', 'reviews.reply', 'sends.log']")
KINDS = ("'customer_all', 'debt_reminder', 'repurchase', 'other_message', 'oa_broadcast', 'zns_debt', "
         "'zns_repair_done', 'zns_followup', 'morning_brief', 'morning_brief_backup'")


def upgrade():
    op.execute(f"""
    ALTER TABLE connected_apps DROP CONSTRAINT connected_apps_scopes_check;
    ALTER TABLE connected_apps ADD CONSTRAINT connected_apps_scopes_check
      CHECK (cardinality(scopes) > 0 AND scopes <@ {SCOPES_NEW});

    CREATE TABLE send_switches (
      organization_id uuid NOT NULL REFERENCES organizations(id),
      kind varchar(40) NOT NULL CHECK (kind IN ({KINDS})),
      enabled boolean NOT NULL,
      changed_by uuid NOT NULL,
      changed_at timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY (organization_id, kind),
      FOREIGN KEY (organization_id, changed_by) REFERENCES memberships(organization_id, user_id)
    );
    REVOKE ALL ON send_switches FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON send_switches TO one_app;
    GRANT UPDATE (enabled, changed_by, changed_at) ON send_switches TO one_app;
    ALTER TABLE send_switches ENABLE ROW LEVEL SECURITY;
    ALTER TABLE send_switches FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON send_switches USING ({TENANT}) WITH CHECK ({TENANT});

    CREATE TABLE sent_messages (
      id uuid PRIMARY KEY,
      organization_id uuid NOT NULL REFERENCES organizations(id),
      app_id uuid NOT NULL,
      app_ref varchar(80) NOT NULL CHECK (app_ref ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{{0,79}}$'),
      kind varchar(40) NOT NULL CHECK (kind IN ({KINDS}) AND kind <> 'customer_all'),
      channel text NOT NULL CHECK (channel IN ('zalo_bot', 'zns', 'zalo_oa', 'zalo', 'email')),
      customer_code varchar(200) CHECK (customer_code IS NULL OR length(customer_code) > 0),
      recipients integer CHECK (recipients IS NULL OR recipients BETWEEN 0 AND 1000000),
      status text NOT NULL CHECK (status IN ('sent', 'failed', 'blocked')),
      reason varchar(30) CHECK (reason IS NULL OR reason ~ '^[a-z][a-z0-9_]{{0,29}}$'),
      sent_at timestamptz NOT NULL,
      created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, app_id, app_ref),
      FOREIGN KEY (organization_id, app_id) REFERENCES connected_apps(organization_id, id)
    );
    CREATE INDEX sent_messages_day ON sent_messages (organization_id, sent_at);
    REVOKE ALL ON sent_messages FROM PUBLIC, one_app;
    GRANT SELECT, INSERT, DELETE ON sent_messages TO one_app;
    ALTER TABLE sent_messages ENABLE ROW LEVEL SECURITY;
    ALTER TABLE sent_messages FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON sent_messages USING ({TENANT}) WITH CHECK ({TENANT});
    """)


def downgrade():
    op.execute(f"""
    ALTER TABLE connected_apps NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM connected_apps WHERE NOT scopes <@ {SCOPES_OLD}) THEN
        RAISE EXCEPTION 'sends.log scopes would be lost';
      END IF;
    END $$;
    ALTER TABLE connected_apps FORCE ROW LEVEL SECURITY;
    DROP TABLE sent_messages;
    DROP TABLE send_switches;
    ALTER TABLE connected_apps DROP CONSTRAINT connected_apps_scopes_check;
    ALTER TABLE connected_apps ADD CONSTRAINT connected_apps_scopes_check
      CHECK (cardinality(scopes) > 0 AND scopes <@ {SCOPES_OLD});
    """)

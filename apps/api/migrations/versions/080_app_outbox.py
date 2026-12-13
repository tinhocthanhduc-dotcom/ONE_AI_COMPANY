"""ONE-153: messages the owner approved in ONE are sent by a connected app (Zalo of the sales app).

Founder 13/12/2026 13:23 VN: ONE decides who is reminded and writes the message; the department app only sends it.

- `connected_apps.scopes` gains `messages.send`: the app may take the owner's queued messages and report the result.
- `app_outbox`: one row per "Gửi qua Zalo" the owner pressed on an AI-written message (case_drafts). The text is the
  one the owner saw (hash kept). queued -> claimed (the app took it) -> sent | no_chat | failed, or queued ->
  cancelled (the owner took it back before the app did). At most one live (queued/claimed) row per draft.
  The customer code is the customer's id in the business's own software; the text holds the customer's name and
  amount (level R), as the draft does. Rows are deleted with the draft's retention (90 days after done).
"""
from alembic import op

revision = "080_app_outbox"
down_revision = "079_collection_receipts"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
SCOPES_OLD = "ARRAY['inquiries.read', 'tasks.write', 'results.write', 'briefs.read', 'inquiries.write']"
SCOPES_NEW = "ARRAY['inquiries.read', 'tasks.write', 'results.write', 'briefs.read', 'inquiries.write', 'messages.send']"


def upgrade():
    op.execute(f"""
    ALTER TABLE connected_apps DROP CONSTRAINT connected_apps_scopes_check;
    ALTER TABLE connected_apps ADD CONSTRAINT connected_apps_scopes_check
      CHECK (cardinality(scopes) > 0 AND scopes <@ {SCOPES_NEW});

    -- Review #324 M1: the app sends to the customer with this code in ITS software, so only customers synced from the
    -- data source the owner ties to the app are ever queued (codes from other sources may name someone else).
    ALTER TABLE connected_apps ADD COLUMN customer_source_id uuid;
    ALTER TABLE connected_apps ADD CONSTRAINT connected_apps_customer_source_fk
      FOREIGN KEY (organization_id, customer_source_id) REFERENCES data_sources(organization_id, id);
    GRANT UPDATE (customer_source_id) ON connected_apps TO one_app;

    CREATE TABLE app_outbox (
      id uuid PRIMARY KEY,
      organization_id uuid NOT NULL REFERENCES organizations(id),
      draft_id uuid NOT NULL,
      case_id uuid NOT NULL,
      app_id uuid NOT NULL,
      customer_code varchar(200) NOT NULL CHECK (length(customer_code) > 0),
      template_key varchar(60) NOT NULL,
      body text NOT NULL CHECK (length(body) BETWEEN 1 AND 1500),
      body_hash char(64) NOT NULL CHECK (body_hash ~ '^[0-9a-f]{{64}}$'),
      status text NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'claimed', 'sent', 'no_chat', 'failed', 'cancelled')),
      source_id uuid NOT NULL,
      queued_by uuid NOT NULL,
      queued_at timestamptz NOT NULL DEFAULT now(),
      claimed_at timestamptz,
      done_at timestamptz,
      app_ref varchar(60),
      UNIQUE (organization_id, id),
      FOREIGN KEY (organization_id, draft_id) REFERENCES case_drafts(organization_id, id) ON DELETE CASCADE,
      FOREIGN KEY (organization_id, case_id) REFERENCES cases(organization_id, id),
      FOREIGN KEY (organization_id, app_id) REFERENCES connected_apps(organization_id, id),
      FOREIGN KEY (organization_id, source_id) REFERENCES data_sources(organization_id, id),
      FOREIGN KEY (organization_id, queued_by) REFERENCES memberships(organization_id, user_id),
      CHECK ((status = 'queued') = (claimed_at IS NULL AND done_at IS NULL) OR status = 'cancelled'),
      CHECK ((status IN ('queued', 'claimed')) = (done_at IS NULL))
    );
    CREATE UNIQUE INDEX app_outbox_one_live ON app_outbox (draft_id) WHERE status IN ('queued', 'claimed');
    CREATE INDEX app_outbox_app ON app_outbox (organization_id, app_id, status, queued_at);
    REVOKE ALL ON app_outbox FROM PUBLIC, one_app;
    GRANT SELECT, DELETE ON app_outbox TO one_app;
    GRANT INSERT (id, organization_id, draft_id, case_id, app_id, customer_code, source_id, template_key, body, body_hash,
      queued_by)
      ON app_outbox TO one_app;
    GRANT UPDATE (status, claimed_at, done_at, app_ref) ON app_outbox TO one_app;
    ALTER TABLE app_outbox ENABLE ROW LEVEL SECURITY;
    ALTER TABLE app_outbox FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON app_outbox USING ({TENANT}) WITH CHECK ({TENANT});

    -- Status moves one way only; the message itself never changes.
    CREATE FUNCTION app_outbox_guard() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
    BEGIN
      IF (NEW.id, NEW.organization_id, NEW.draft_id, NEW.case_id, NEW.app_id, NEW.customer_code, NEW.source_id,
          NEW.template_key, NEW.body, NEW.body_hash, NEW.queued_by, NEW.queued_at)
         IS DISTINCT FROM (OLD.id, OLD.organization_id, OLD.draft_id, OLD.case_id, OLD.app_id, OLD.customer_code,
          OLD.source_id, OLD.template_key, OLD.body, OLD.body_hash, OLD.queued_by, OLD.queued_at) THEN
        RAISE EXCEPTION 'app_outbox message is fixed';
      END IF;
      IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
           (OLD.status = 'queued' AND NEW.status IN ('claimed', 'cancelled'))
        OR (OLD.status = 'claimed' AND NEW.status IN ('claimed', 'sent', 'no_chat', 'failed'))) THEN
        RAISE EXCEPTION 'app_outbox status % -> % not allowed', OLD.status, NEW.status;
      END IF;
      IF OLD.status IN ('sent', 'no_chat', 'failed', 'cancelled') THEN
        RAISE EXCEPTION 'app_outbox row is closed';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER app_outbox_guard BEFORE UPDATE ON app_outbox FOR EACH ROW EXECUTE FUNCTION app_outbox_guard();
    -- Review #324 I6: a message the app may be sending is never deleted (only closed rows go with their draft).
    CREATE FUNCTION app_outbox_keep_live() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
    BEGIN
      IF OLD.status IN ('queued', 'claimed') THEN
        RAISE EXCEPTION 'app_outbox message is still with the app';
      END IF;
      RETURN OLD;
    END $$;
    CREATE TRIGGER app_outbox_keep_live BEFORE DELETE ON app_outbox FOR EACH ROW EXECUTE FUNCTION app_outbox_keep_live();
    """)


def downgrade():
    op.execute(f"""
    ALTER TABLE app_outbox NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE connected_apps NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM app_outbox) OR EXISTS (SELECT 1 FROM connected_apps WHERE NOT scopes <@ {SCOPES_OLD}) THEN
        RAISE EXCEPTION 'app outbox or messages.send scopes would be lost';
      END IF;
    END $$;
    ALTER TABLE connected_apps FORCE ROW LEVEL SECURITY;
    DROP TABLE app_outbox;
    DROP FUNCTION app_outbox_guard();
    DROP FUNCTION app_outbox_keep_live();
    ALTER TABLE connected_apps DROP COLUMN customer_source_id;
    ALTER TABLE connected_apps DROP CONSTRAINT connected_apps_scopes_check;
    ALTER TABLE connected_apps ADD CONSTRAINT connected_apps_scopes_check
      CHECK (cardinality(scopes) > 0 AND scopes <@ {SCOPES_OLD});
    """)

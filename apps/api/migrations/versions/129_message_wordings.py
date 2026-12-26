"""ONE-229: ONE learns from the messages the owner rewrites.

- `case_drafts.facts`: the message as a pattern ({khach}, {so_tien}…) and the values put in it, so a rewritten message
  can be compared without its customer and amount. Same row, same retention (90 days) and access as the message.
- `message_wordings`: changes of a template's sentences for one organization. `proposed` by ONE when the owner made the
  same change for several customers, or written by the owner; only `active` ones change new messages, and only the owner
  makes one active. The two texts never change; at most one active change per sentence.
"""
from alembic import op

revision = "129_message_wordings"
down_revision = "128_answers_read"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    ALTER TABLE case_drafts ADD COLUMN facts jsonb
      CHECK (facts IS NULL OR (jsonb_typeof(facts) = 'object' AND length(facts::text) <= 8000));
    GRANT INSERT (facts), UPDATE (facts) ON case_drafts TO one_app;
    CREATE FUNCTION case_drafts_facts_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF NEW.status <> 'pending' THEN
        RAISE EXCEPTION 'case draft facts cannot change when it is decided';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER case_drafts_facts BEFORE UPDATE ON case_drafts FOR EACH ROW
      WHEN (NEW.facts IS DISTINCT FROM OLD.facts) EXECUTE FUNCTION case_drafts_facts_guard();

    CREATE TABLE message_wordings (
      id uuid PRIMARY KEY,
      organization_id uuid NOT NULL REFERENCES organizations(id),
      template_key varchar(60) NOT NULL CHECK (template_key ~ '^[a-z0-9_.]{{1,60}}$'),
      from_text text NOT NULL CHECK (length(from_text) BETWEEN 1 AND 1500),
      to_text text NOT NULL CHECK (length(to_text) <= 1000 AND to_text <> from_text),
      status text NOT NULL CHECK (status IN ('proposed', 'active', 'off')),
      seen integer NOT NULL DEFAULT 0 CHECK (seen >= 0),
      decided_by uuid,
      decided_at timestamptz,
      created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, id),
      CHECK ((status = 'proposed') = (decided_by IS NULL)),
      CHECK ((decided_by IS NULL) = (decided_at IS NULL))
    );
    CREATE UNIQUE INDEX message_wordings_once ON message_wordings
      (organization_id, template_key, md5(from_text), md5(to_text));
    CREATE UNIQUE INDEX message_wordings_active ON message_wordings
      (organization_id, template_key, md5(from_text)) WHERE status = 'active';
    REVOKE ALL ON message_wordings FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON message_wordings TO one_app;
    GRANT UPDATE (status, seen, decided_by, decided_at) ON message_wordings TO one_app;
    ALTER TABLE message_wordings ENABLE ROW LEVEL SECURITY;
    ALTER TABLE message_wordings FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON message_wordings USING ({TENANT}) WITH CHECK ({TENANT});
    """)


def downgrade():
    op.execute("""
    ALTER TABLE message_wordings NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM message_wordings WHERE decided_by IS NOT NULL) THEN
        RAISE EXCEPTION 'message wordings the owner decided would be lost';
      END IF;
    END $$;
    DROP TABLE message_wordings;
    DROP TRIGGER case_drafts_facts ON case_drafts;
    DROP FUNCTION case_drafts_facts_guard();
    ALTER TABLE case_drafts DROP COLUMN facts;
    """)

"""ONE-118: requests from the business's own website become inquiries (DATA-CONTRACT §88, Founder 12/12/2026).

A customer who asks for a quote, or orders, on the business's website or a campaign landing page must reach the
five-minute answering case without anybody typing it again. The owner connects the site's inquiry feed once
(channel "web_form": the feed's https address in config, its key sealed with the channel key, opened only by the
worker); the worker reads the feed every minute and records each new request as an inquiry.

- channel_connections accepts "web_form";
- web_form_secret(): the live web_form connection of the current organization (sealed key; only the worker's
  private key opens it), for the worker;
- web_form_organizations(): organizations with a live web_form connection, for the worker's pass;
- inquiries.ext_ref: the feed's id of the request, unique per organization, so a request read twice is recorded
  once; set only at insert;
- web_form_status: per organization, when the feed was last read, last read without error, the error code and
  how many inquiries it opened (codes and counts only, never values).
"""
from alembic import op

revision = "065_web_form_intake"
down_revision = "064_connected_apps"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    ALTER TABLE channel_connections DROP CONSTRAINT channel_connections_channel_check;
    ALTER TABLE channel_connections ADD CONSTRAINT channel_connections_channel_check
      CHECK (channel IN ('wordpress', 'facebook_page', 'brevo', 'web_form'));

    CREATE FUNCTION web_form_secret()
      RETURNS TABLE(connection_id uuid, config jsonb, secret_ciphertext bytea, secret_key_id varchar, created_by uuid)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public AS $$
      SELECT c.id, c.config, c.secret_ciphertext, c.secret_key_id, c.created_by
      FROM public.channel_connections c
      WHERE c.organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid
        AND c.channel = 'web_form' AND c.deleted_at IS NULL
    $$;
    REVOKE ALL ON FUNCTION web_form_secret() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION web_form_secret() TO one_app;

    -- Both functions run as one_owner; policy channel_secret_read (027) lets it read every connection.
    CREATE FUNCTION web_form_organizations() RETURNS TABLE(organization_id uuid)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT DISTINCT o.id FROM public.organizations o
      JOIN public.channel_connections c ON c.organization_id = o.id
      WHERE o.status = 'active' AND o.deleted_at IS NULL AND c.channel = 'web_form' AND c.deleted_at IS NULL
    $$;
    REVOKE ALL ON FUNCTION web_form_organizations() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION web_form_organizations() TO one_app;

    ALTER TABLE inquiries ADD COLUMN ext_ref varchar(80)
      CHECK (ext_ref IS NULL OR ext_ref ~ '^[a-z0-9][a-z0-9:_-]{{0,79}}$');
    CREATE UNIQUE INDEX inquiries_ext_ref ON inquiries (organization_id, ext_ref) WHERE ext_ref IS NOT NULL;
    GRANT INSERT (ext_ref) ON inquiries TO one_app;

    CREATE TABLE web_form_status (
      organization_id uuid PRIMARY KEY REFERENCES organizations(id),
      checked_at timestamptz NOT NULL, ok_at timestamptz,
      error_code varchar(40) CHECK (error_code IS NULL OR error_code ~ '^[a-z_]{{1,40}}$'),
      last_created integer NOT NULL DEFAULT 0 CHECK (last_created >= 0),
      total_created integer NOT NULL DEFAULT 0 CHECK (total_created >= 0)
    );
    REVOKE ALL ON web_form_status FROM PUBLIC;
    GRANT SELECT, INSERT, UPDATE ON web_form_status TO one_app;
    ALTER TABLE web_form_status ENABLE ROW LEVEL SECURITY;
    ALTER TABLE web_form_status FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON web_form_status USING ({TENANT}) WITH CHECK ({TENANT});
    """)


def downgrade():
    # Refuse to drop web inquiries' ids or live connections silently; RLS would hide other tenants' rows.
    op.execute("""
    ALTER TABLE inquiries NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE channel_connections NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM inquiries WHERE ext_ref IS NOT NULL)
         OR EXISTS (SELECT 1 FROM channel_connections WHERE channel = 'web_form') THEN
        RAISE EXCEPTION 'web form inquiries or connections would be lost';
      END IF;
    END $$;
    ALTER TABLE inquiries FORCE ROW LEVEL SECURITY;
    ALTER TABLE channel_connections FORCE ROW LEVEL SECURITY;
    DROP TABLE web_form_status;
    REVOKE INSERT (ext_ref) ON inquiries FROM one_app;
    DROP INDEX inquiries_ext_ref;
    ALTER TABLE inquiries DROP COLUMN ext_ref;
    DROP FUNCTION web_form_organizations();
    DROP FUNCTION web_form_secret();
    ALTER TABLE channel_connections DROP CONSTRAINT channel_connections_channel_check;
    ALTER TABLE channel_connections ADD CONSTRAINT channel_connections_channel_check
      CHECK (channel IN ('wordpress', 'facebook_page', 'brevo'));
    """)

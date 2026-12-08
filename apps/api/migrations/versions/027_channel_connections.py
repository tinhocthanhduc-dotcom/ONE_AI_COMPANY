"""Per-organization credentials of outbound channels (ONE-046, ADR-0006 D3).

One connection per channel and organization (WordPress first). The secret (an application
password) is sealed with ONE_CHANNEL_PUBLIC_KEY in the API; only the worker holds the private
key. one_app cannot SELECT the ciphertext: the worker obtains it through
outbound_channel_secret(), which answers only for an outbound action of the current tenant that
is being sent right now on that channel.
"""
from alembic import op

revision = "027_channel_connections"
down_revision = "026_strategy_product_engineering"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
READ = ("id, organization_id, channel, config, secret_key_id, status, created_by, created_at, updated_at, "
        "deleted_at")


def upgrade():
    op.execute(f"""
    CREATE TABLE channel_connections (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      channel text NOT NULL CHECK (channel IN ('wordpress')),
      config jsonb NOT NULL CHECK (jsonb_typeof(config) = 'object' AND pg_column_size(config) <= 2048),
      secret_ciphertext bytea CHECK (secret_ciphertext IS NULL OR length(secret_ciphertext) <= 8192),
      secret_key_id varchar(32),
      status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'deleted')),
      created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
      updated_at timestamptz NOT NULL DEFAULT now(), deleted_at timestamptz,
      UNIQUE (organization_id, id),
      CHECK ((secret_ciphertext IS NULL) = (secret_key_id IS NULL)),
      CHECK ((status = 'deleted') = (deleted_at IS NOT NULL)),
      CHECK (status = 'deleted' OR secret_ciphertext IS NOT NULL),
      CHECK (status <> 'deleted' OR secret_ciphertext IS NULL),
      FOREIGN KEY (organization_id, created_by) REFERENCES memberships(organization_id, user_id)
    );
    CREATE UNIQUE INDEX channel_connections_live ON channel_connections (organization_id, channel)
      WHERE deleted_at IS NULL;
    REVOKE ALL ON channel_connections FROM PUBLIC, one_app;
    GRANT SELECT ({READ}) ON channel_connections TO one_app;
    GRANT INSERT (id, organization_id, channel, config, secret_ciphertext, secret_key_id, created_by)
      ON channel_connections TO one_app;
    GRANT UPDATE (status, secret_ciphertext, secret_key_id, updated_at, deleted_at) ON channel_connections TO one_app;
    ALTER TABLE channel_connections ENABLE ROW LEVEL SECURITY;
    ALTER TABLE channel_connections FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON channel_connections USING ({TENANT}) WITH CHECK ({TENANT});
    -- The function below runs as one_owner, which FORCE RLS binds too; it filters the tenant itself.
    CREATE POLICY channel_secret_read ON channel_connections FOR SELECT TO one_owner USING (true);

    CREATE FUNCTION outbound_channel_secret(p_execution_key uuid)
      RETURNS TABLE(connection_id uuid, config jsonb, secret_ciphertext bytea, secret_key_id varchar)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public AS $$
      SELECT c.id, c.config, c.secret_ciphertext, c.secret_key_id
      FROM public.channel_connections c
      JOIN public.outbound_actions a ON a.organization_id = c.organization_id AND a.channel = c.channel
      WHERE a.execution_key = p_execution_key
        AND a.organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid
        AND a.status = 'sending' AND a.lease_expires_at > clock_timestamp()
        AND c.status = 'active' AND c.deleted_at IS NULL
    $$;
    REVOKE ALL ON FUNCTION outbound_channel_secret(uuid) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION outbound_channel_secret(uuid) TO one_app;
    """)


def downgrade():
    op.execute("""
    ALTER TABLE channel_connections NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM channel_connections WHERE deleted_at IS NULL) THEN
        RAISE EXCEPTION 'channel connections would be lost';
      END IF;
    END $$;
    DROP FUNCTION outbound_channel_secret(uuid);
    DROP TABLE channel_connections;
    """)

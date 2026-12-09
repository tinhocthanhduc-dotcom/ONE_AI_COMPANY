"""Facebook Page outbound channel (ONE-049, ADR-0006 D2, D3).

channel_connections may now hold one live `facebook_page` connection per organization (Page id
and a sealed Page access token). outbound_channel_secret() already serves any channel to the
action being sent on that channel, so nothing else changes.
"""
from alembic import op

revision = "031_facebook_channel"
down_revision = "030_sapo_source"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE channel_connections DROP CONSTRAINT channel_connections_channel_check;
    ALTER TABLE channel_connections ADD CONSTRAINT channel_connections_channel_check
      CHECK (channel IN ('wordpress', 'facebook_page'));
    """)


def downgrade():
    op.execute("""
    ALTER TABLE channel_connections NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM channel_connections WHERE channel = 'facebook_page' AND deleted_at IS NULL) THEN
        RAISE EXCEPTION 'facebook connections would be lost';
      END IF;
    END $$;
    DELETE FROM channel_connections WHERE channel = 'facebook_page';
    ALTER TABLE channel_connections FORCE ROW LEVEL SECURITY;
    ALTER TABLE channel_connections DROP CONSTRAINT channel_connections_channel_check;
    ALTER TABLE channel_connections ADD CONSTRAINT channel_connections_channel_check CHECK (channel IN ('wordpress'));
    """)

"""ONE-203 (ADR-0009 D2.3, chỗ chồng 5): a connected app can hold the public channels of its organization.

- `connected_apps.scopes` gains `channels.public`: the app (the marketing app) posts to the web site, Facebook (posts and
  Messenger), Google and sends bulk e-mail for this organization. While an active app holds the scope, ONE refuses to
  create or send an outbound action on these channels (wordpress, facebook_page, brevo); the owner gives the app a
  brief instead. Nothing else changes: switching the scope off gives the channels back to ONE.
"""
from alembic import op

revision = "115_app_holds_channel"
down_revision = "114_day_plans"
branch_labels = None
depends_on = None

SCOPES_OLD = ("ARRAY['inquiries.read', 'tasks.write', 'results.write', 'briefs.read', 'inquiries.write', "
              "'messages.send', 'content.read', 'reports.read', 'reviews.write', 'reviews.reply', 'sends.log']")
SCOPES_NEW = ("ARRAY['inquiries.read', 'tasks.write', 'results.write', 'briefs.read', 'inquiries.write', "
              "'messages.send', 'content.read', 'reports.read', 'reviews.write', 'reviews.reply', 'sends.log', "
              "'channels.public']")


def upgrade():
    op.execute(f"""
    ALTER TABLE connected_apps DROP CONSTRAINT connected_apps_scopes_check;
    ALTER TABLE connected_apps ADD CONSTRAINT connected_apps_scopes_check
      CHECK (cardinality(scopes) > 0 AND scopes <@ {SCOPES_NEW});
    """)


def downgrade():
    op.execute(f"""
    ALTER TABLE connected_apps NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM connected_apps WHERE NOT scopes <@ {SCOPES_OLD}) THEN
        RAISE EXCEPTION 'channels.public scopes would be lost';
      END IF;
    END $$;
    ALTER TABLE connected_apps FORCE ROW LEVEL SECURITY;
    ALTER TABLE connected_apps DROP CONSTRAINT connected_apps_scopes_check;
    ALTER TABLE connected_apps ADD CONSTRAINT connected_apps_scopes_check
      CHECK (cardinality(scopes) > 0 AND scopes <@ {SCOPES_OLD});
    """)

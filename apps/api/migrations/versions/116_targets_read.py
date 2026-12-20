"""ONE-204 (ADR-0009 D4 chỗ chồng 1, Founder 20/12/2026 08:27 VN "ONE chia, app QL nhận"): the sales app reads the targets
ONE shared among the sales people.

- `connected_apps.scopes` gains `targets.read`: GET /ext/v1/staff-targets gives, for one month, each person's target by
  their seller code (the person's id in the sales app); the app writes it in its own KPI table and locks the cells.
"""
from alembic import op

revision = "116_targets_read"
down_revision = "115_app_holds_channel"
branch_labels = None
depends_on = None

SCOPES_OLD = ("ARRAY['inquiries.read', 'tasks.write', 'results.write', 'briefs.read', 'inquiries.write', "
              "'messages.send', 'content.read', 'reports.read', 'reviews.write', 'reviews.reply', 'sends.log', "
              "'channels.public']")
SCOPES_NEW = ("ARRAY['inquiries.read', 'tasks.write', 'results.write', 'briefs.read', 'inquiries.write', "
              "'messages.send', 'content.read', 'reports.read', 'reviews.write', 'reviews.reply', 'sends.log', "
              "'channels.public', 'targets.read']")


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
        RAISE EXCEPTION 'targets.read scopes would be lost';
      END IF;
    END $$;
    ALTER TABLE connected_apps FORCE ROW LEVEL SECURITY;
    ALTER TABLE connected_apps DROP CONSTRAINT connected_apps_scopes_check;
    ALTER TABLE connected_apps ADD CONSTRAINT connected_apps_scopes_check
      CHECK (cardinality(scopes) > 0 AND scopes <@ {SCOPES_OLD});
    """)

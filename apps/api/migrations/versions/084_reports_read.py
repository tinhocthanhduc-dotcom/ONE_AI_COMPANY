"""ONE-158: the sales app reads the owner's morning brief to send it to his Zalo (DATA-CONTRACT §107).

Founder 14/12/2026 23:24 VN (decision card, "Chỉ giữ bản ONE"): one morning report, ONE's, delivered on Zalo by the
sales app; the app's own 07:30 report is switched off there.

- `connected_apps.scopes` gains `reports.read`: the app may read today's stored morning brief as text.
"""
from alembic import op

revision = "084_reports_read"
down_revision = "083_content_plan_video"
branch_labels = None
depends_on = None

SCOPES_OLD = ("ARRAY['inquiries.read', 'tasks.write', 'results.write', 'briefs.read', 'inquiries.write', "
              "'messages.send', 'content.read']")
SCOPES_NEW = ("ARRAY['inquiries.read', 'tasks.write', 'results.write', 'briefs.read', 'inquiries.write', "
              "'messages.send', 'content.read', 'reports.read']")


def upgrade():
    op.execute(f"""
    ALTER TABLE connected_apps DROP CONSTRAINT connected_apps_scopes_check;
    ALTER TABLE connected_apps ADD CONSTRAINT connected_apps_scopes_check
      CHECK (cardinality(scopes) > 0 AND scopes <@ {SCOPES_NEW});
    """)


def downgrade():
    # An app holding reports.read would break the old check; the owner removes the scope first.
    op.execute(f"""
    ALTER TABLE connected_apps NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM connected_apps WHERE NOT scopes <@ {SCOPES_OLD}) THEN
        RAISE EXCEPTION 'reports.read scopes would be lost';
      END IF;
    END $$;
    ALTER TABLE connected_apps FORCE ROW LEVEL SECURITY;
    ALTER TABLE connected_apps DROP CONSTRAINT connected_apps_scopes_check;
    ALTER TABLE connected_apps ADD CONSTRAINT connected_apps_scopes_check
      CHECK (cardinality(scopes) > 0 AND scopes <@ {SCOPES_OLD});
    """)

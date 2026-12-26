"""ONE-228: `connected_apps.scopes` gains `answers.read`: POST /ext/v1/ask, the sales app asks one question of the fixed
catalogue (ask.py) for the company's directors on Zalo. A scope of its own because answers name customers and debts."""
from alembic import op

revision = "128_answers_read"
down_revision = "127_repair_jobs"
branch_labels = None
depends_on = None

SCOPES_OLD = ("ARRAY['inquiries.read', 'tasks.write', 'results.write', 'briefs.read', 'inquiries.write', "
              "'messages.send', 'content.read', 'reports.read', 'reviews.write', 'reviews.reply', 'sends.log', "
              "'channels.public', 'targets.read']")
SCOPES_NEW = SCOPES_OLD[:-1] + ", 'answers.read']"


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
        RAISE EXCEPTION 'answers.read scopes would be lost';
      END IF;
    END $$;
    ALTER TABLE connected_apps FORCE ROW LEVEL SECURITY;
    ALTER TABLE connected_apps DROP CONSTRAINT connected_apps_scopes_check;
    ALTER TABLE connected_apps ADD CONSTRAINT connected_apps_scopes_check
      CHECK (cardinality(scopes) > 0 AND scopes <@ {SCOPES_OLD});
    """)

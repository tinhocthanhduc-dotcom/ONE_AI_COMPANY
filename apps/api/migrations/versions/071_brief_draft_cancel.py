"""ONE-124: a draft brief can be cancelled (DATA-CONTRACT §93).

070 asked every brief that is not a draft to carry `sent_at`, so cancelling a draft that was never sent broke the
check and the request failed. A cancelled brief may now have no `sent_at`.
"""
from alembic import op

revision = "071_brief_draft_cancel"
down_revision = "070_app_results_briefs"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE app_briefs DROP CONSTRAINT app_briefs_check2;
    ALTER TABLE app_briefs ADD CONSTRAINT app_briefs_sent_check
      CHECK (status IN ('draft', 'cancelled') OR sent_at IS NOT NULL);
    """)


def downgrade():
    op.execute("""
    ALTER TABLE app_briefs NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM app_briefs WHERE status = 'cancelled' AND sent_at IS NULL) THEN
        RAISE EXCEPTION 'cancelled draft briefs would break the old check';
      END IF;
    END $$;
    ALTER TABLE app_briefs FORCE ROW LEVEL SECURITY;
    ALTER TABLE app_briefs DROP CONSTRAINT app_briefs_sent_check;
    ALTER TABLE app_briefs ADD CONSTRAINT app_briefs_check2 CHECK (status = 'draft' OR sent_at IS NOT NULL);
    """)

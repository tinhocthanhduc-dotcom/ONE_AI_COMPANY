"""ONE-188: who skipped a content plan item (DATA-CONTRACT §106).

Founder 19/12/2026 (decision card, "Chỉ khôi phục mục app tự bỏ"): the marketing app may restore only an item that it
skipped itself; an item the owner skipped on ONE stays skipped until the owner restores it.

- content_plan_items.skipped_by_app: true only while the item is skipped and the app that took it skipped it. Rows
  skipped before this migration count as skipped by the owner (false), the safe side.
"""
from alembic import op

revision = "110_content_skipped_by_app"
down_revision = "109_owner_requests"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE content_plan_items ADD COLUMN skipped_by_app boolean NOT NULL DEFAULT false;
    ALTER TABLE content_plan_items ADD CONSTRAINT content_plan_items_skipped_by_app_check
      CHECK (NOT skipped_by_app OR (status = 'skipped' AND app_id IS NOT NULL));
    GRANT UPDATE (skipped_by_app) ON content_plan_items TO one_app;
    """)


def downgrade():
    op.execute("""
    REVOKE UPDATE (skipped_by_app) ON content_plan_items FROM one_app;
    ALTER TABLE content_plan_items DROP CONSTRAINT content_plan_items_skipped_by_app_check;
    ALTER TABLE content_plan_items DROP COLUMN skipped_by_app;
    """)

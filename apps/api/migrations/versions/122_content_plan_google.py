"""ONE-214: Google Business posts in the monthly content plan, read by the marketing app (DATA-CONTRACT §141).

Founder 24/12/2026: Zalo OA and Google Business get a post every day. content_plan_items gains the channel
`google_business`; an item has the same texts as a Zalo OA post (product, key message, call to action), no platforms and
no broadcast, and is taken and posted by the marketing app after the owner approves it there.
"""
from alembic import op

revision = "122_content_plan_google"
down_revision = "121_order_confirm_kind"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE content_plan_items
      DROP CONSTRAINT content_plan_items_channel_check,
      DROP CONSTRAINT content_plan_items_video_fields_check;
    ALTER TABLE content_plan_items
      ADD CONSTRAINT content_plan_items_channel_check
        CHECK (channel IN ('wordpress', 'facebook_page', 'video', 'zalo_oa', 'google_business')),
      ADD CONSTRAINT content_plan_items_video_fields_check CHECK (channel IN ('video', 'zalo_oa', 'google_business')
        OR (product IS NULL AND key_message IS NULL AND cta IS NULL));
    """)


def downgrade():
    op.execute("""
    ALTER TABLE content_plan_items NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM content_plan_items WHERE channel = 'google_business') THEN
        RAISE EXCEPTION 'Google Business plan items would be lost';
      END IF;
    END $$;
    ALTER TABLE content_plan_items FORCE ROW LEVEL SECURITY;
    ALTER TABLE content_plan_items
      DROP CONSTRAINT content_plan_items_channel_check,
      DROP CONSTRAINT content_plan_items_video_fields_check;
    ALTER TABLE content_plan_items
      ADD CONSTRAINT content_plan_items_channel_check
        CHECK (channel IN ('wordpress', 'facebook_page', 'video', 'zalo_oa')),
      ADD CONSTRAINT content_plan_items_video_fields_check CHECK (channel IN ('video', 'zalo_oa')
        OR (product IS NULL AND key_message IS NULL AND cta IS NULL));
    """)

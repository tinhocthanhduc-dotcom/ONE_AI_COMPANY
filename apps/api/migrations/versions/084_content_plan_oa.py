"""ONE-159: Zalo OA posts and broadcasts in the monthly content plan, read by the marketing app (DATA-CONTRACT §107).

Founder 15/12/2026: the marketing app posts Zalo OA articles and sends the broadcasts the owner approves; ONE still
plans them and counts the results.

- content_plan_items gains the channel `zalo_oa`. An OA item has the same texts as a video (product, key message, call
  to action; no platforms) and may be taken by a connected app like a video.
- `broadcast`: the owner marks which OA items go out as the month's broadcasts. Only an OA item can carry it.
"""
from alembic import op

revision = "084_content_plan_oa"
down_revision = "083_content_plan_video"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE content_plan_items DROP CONSTRAINT content_plan_items_channel_check;
    ALTER TABLE content_plan_items ADD CONSTRAINT content_plan_items_channel_check
      CHECK (channel IN ('wordpress', 'facebook_page', 'video', 'zalo_oa'));
    ALTER TABLE content_plan_items ADD COLUMN broadcast boolean NOT NULL DEFAULT false;
    ALTER TABLE content_plan_items
      DROP CONSTRAINT content_plan_items_video_fields_check,
      DROP CONSTRAINT content_plan_items_app_check;
    ALTER TABLE content_plan_items
      ADD CONSTRAINT content_plan_items_video_fields_check CHECK (channel IN ('video', 'zalo_oa')
        OR (product IS NULL AND key_message IS NULL AND cta IS NULL)),
      ADD CONSTRAINT content_plan_items_app_check CHECK ((app_id IS NULL) = (app_ref IS NULL)
        AND (app_ref IS NULL) = (accepted_at IS NULL) AND (app_id IS NULL OR channel IN ('video', 'zalo_oa'))),
      ADD CONSTRAINT content_plan_items_broadcast_check CHECK (NOT broadcast OR channel = 'zalo_oa');
    GRANT UPDATE (broadcast) ON content_plan_items TO one_app;
    """)


def downgrade():
    op.execute("""
    ALTER TABLE content_plan_items NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM content_plan_items WHERE channel = 'zalo_oa') THEN
        RAISE EXCEPTION 'Zalo OA plan items would be lost';
      END IF;
    END $$;
    ALTER TABLE content_plan_items FORCE ROW LEVEL SECURITY;
    REVOKE UPDATE (broadcast) ON content_plan_items FROM one_app;
    ALTER TABLE content_plan_items
      DROP CONSTRAINT content_plan_items_broadcast_check,
      DROP CONSTRAINT content_plan_items_app_check,
      DROP CONSTRAINT content_plan_items_video_fields_check;
    ALTER TABLE content_plan_items
      ADD CONSTRAINT content_plan_items_video_fields_check CHECK (channel = 'video'
        OR (product IS NULL AND key_message IS NULL AND cta IS NULL)),
      ADD CONSTRAINT content_plan_items_app_check CHECK ((app_id IS NULL) = (app_ref IS NULL)
        AND (app_ref IS NULL) = (accepted_at IS NULL) AND (app_id IS NULL OR channel = 'video'));
    ALTER TABLE content_plan_items DROP COLUMN broadcast;
    ALTER TABLE content_plan_items DROP CONSTRAINT content_plan_items_channel_check;
    ALTER TABLE content_plan_items ADD CONSTRAINT content_plan_items_channel_check
      CHECK (channel IN ('wordpress', 'facebook_page', 'video'));
    """)

"""ONE-156: short videos in the monthly content plan, read by the marketing app (DATA-CONTRACT §106).

Founder 13/12/2026 18:38 VN: ONE plans the month's videos; the owner writes the script with the video skill, makes the
video and uploads it to the marketing app, which posts it and reports the figures back to ONE.

- content_plan_items gains the channel `video` and, for videos: product, key message, call to action, platforms
  (tiktok/reels/shorts/facebook). The item's campaign code is the content code a customer may quote.
- The connected app that took a video item: app_id, app_ref (its own record), accepted_at; all three or none.
- `connected_apps.scopes` gains `content.read`: the app may read the plan's videos and say which record took each.
"""
from alembic import op

revision = "083_content_plan_video"
down_revision = "082_effect_holdout"
branch_labels = None
depends_on = None

SCOPES_OLD = "ARRAY['inquiries.read', 'tasks.write', 'results.write', 'briefs.read', 'inquiries.write', 'messages.send']"
SCOPES_NEW = ("ARRAY['inquiries.read', 'tasks.write', 'results.write', 'briefs.read', 'inquiries.write', "
              "'messages.send', 'content.read']")


def upgrade():
    op.execute(f"""
    ALTER TABLE connected_apps DROP CONSTRAINT connected_apps_scopes_check;
    ALTER TABLE connected_apps ADD CONSTRAINT connected_apps_scopes_check
      CHECK (cardinality(scopes) > 0 AND scopes <@ {SCOPES_NEW});

    ALTER TABLE content_plan_items DROP CONSTRAINT content_plan_items_channel_check;
    ALTER TABLE content_plan_items ADD CONSTRAINT content_plan_items_channel_check
      CHECK (channel IN ('wordpress', 'facebook_page', 'video'));
    ALTER TABLE content_plan_items
      ADD COLUMN product varchar(200),
      ADD COLUMN key_message varchar(500),
      ADD COLUMN cta varchar(200),
      ADD COLUMN platforms text[],
      ADD COLUMN app_id uuid,
      ADD COLUMN app_ref varchar(80) CHECK (app_ref IS NULL OR app_ref ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{{0,79}}$'),
      ADD COLUMN accepted_at timestamptz;
    ALTER TABLE content_plan_items
      ADD CONSTRAINT content_plan_items_platforms_check CHECK (platforms IS NULL OR (cardinality(platforms) BETWEEN 1 AND 4
        AND platforms <@ ARRAY['tiktok', 'reels', 'shorts', 'facebook'])),
      ADD CONSTRAINT content_plan_items_video_check CHECK ((channel = 'video') = (platforms IS NOT NULL)),
      ADD CONSTRAINT content_plan_items_video_fields_check CHECK (channel = 'video'
        OR (product IS NULL AND key_message IS NULL AND cta IS NULL)),
      ADD CONSTRAINT content_plan_items_app_check CHECK ((app_id IS NULL) = (app_ref IS NULL)
        AND (app_ref IS NULL) = (accepted_at IS NULL) AND (app_id IS NULL OR channel = 'video')),
      ADD CONSTRAINT content_plan_items_app_fk FOREIGN KEY (organization_id, app_id)
        REFERENCES connected_apps(organization_id, id);
    -- One record of an app takes one item: the app's results for that record count for that item only.
    CREATE UNIQUE INDEX content_plan_items_app_ref ON content_plan_items (app_id, app_ref) WHERE app_id IS NOT NULL;
    GRANT UPDATE (product, key_message, cta, platforms, app_id, app_ref, accepted_at) ON content_plan_items TO one_app;
    """)


def downgrade():
    op.execute(f"""
    ALTER TABLE content_plan_items NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE connected_apps NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM content_plan_items WHERE channel = 'video')
         OR EXISTS (SELECT 1 FROM connected_apps WHERE NOT scopes <@ {SCOPES_OLD}) THEN
        RAISE EXCEPTION 'video plan items or content.read scopes would be lost';
      END IF;
    END $$;
    ALTER TABLE content_plan_items FORCE ROW LEVEL SECURITY;
    ALTER TABLE connected_apps FORCE ROW LEVEL SECURITY;
    REVOKE UPDATE (product, key_message, cta, platforms, app_id, app_ref, accepted_at) ON content_plan_items FROM one_app;
    DROP INDEX content_plan_items_app_ref;
    ALTER TABLE content_plan_items
      DROP CONSTRAINT content_plan_items_app_fk,
      DROP CONSTRAINT content_plan_items_app_check,
      DROP CONSTRAINT content_plan_items_video_fields_check,
      DROP CONSTRAINT content_plan_items_video_check,
      DROP CONSTRAINT content_plan_items_platforms_check,
      DROP COLUMN product, DROP COLUMN key_message, DROP COLUMN cta, DROP COLUMN platforms,
      DROP COLUMN app_id, DROP COLUMN app_ref, DROP COLUMN accepted_at;
    ALTER TABLE content_plan_items DROP CONSTRAINT content_plan_items_channel_check;
    ALTER TABLE content_plan_items ADD CONSTRAINT content_plan_items_channel_check
      CHECK (channel IN ('wordpress', 'facebook_page'));
    ALTER TABLE connected_apps DROP CONSTRAINT connected_apps_scopes_check;
    ALTER TABLE connected_apps ADD CONSTRAINT connected_apps_scopes_check
      CHECK (cardinality(scopes) > 0 AND scopes <@ {SCOPES_OLD});
    """)

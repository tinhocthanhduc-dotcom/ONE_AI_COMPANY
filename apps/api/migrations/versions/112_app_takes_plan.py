"""ONE-190 (L4 M1): the marketing app takes every channel of the content plan and reports when it posted.

Founder 19/12/2026: ONE plans on its own, the app only does the work and reports figures; the app's own campaigns stay
untouched. Until now only videos and Zalo OA posts could be taken by an app; ONE prepared website and Facebook posts
itself.

- content_plan_items_app_check no longer limits app_id to video / zalo_oa: an app may take a website or Facebook item
  too (ONE then prepares no post of its own for it, and an item with a live ONE post cannot be taken).
- posted_at, post_url: the taking app says when it posted the item and where (https link, at most 500 characters).
  A link needs a time; only an item an app took carries them.
"""
from alembic import op

revision = "112_app_takes_plan"
down_revision = "111_content_skipped_by_app"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE content_plan_items DROP CONSTRAINT content_plan_items_app_check;
    ALTER TABLE content_plan_items
      ADD COLUMN posted_at timestamptz,
      ADD COLUMN post_url varchar(500) CHECK (post_url IS NULL OR post_url ~ '^https://[^\\s<>"]+$'),
      ADD CONSTRAINT content_plan_items_app_check CHECK ((app_id IS NULL) = (app_ref IS NULL)
        AND (app_ref IS NULL) = (accepted_at IS NULL)),
      ADD CONSTRAINT content_plan_items_posted_check CHECK ((post_url IS NULL OR posted_at IS NOT NULL)
        AND (posted_at IS NULL OR app_id IS NOT NULL));
    GRANT UPDATE (posted_at, post_url) ON content_plan_items TO one_app;
    """)


def downgrade():
    op.execute("""
    ALTER TABLE content_plan_items NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM content_plan_items WHERE posted_at IS NOT NULL
                 OR (app_id IS NOT NULL AND channel NOT IN ('video', 'zalo_oa'))) THEN
        RAISE EXCEPTION 'plan items taken or posted by an app would be lost';
      END IF;
    END $$;
    ALTER TABLE content_plan_items FORCE ROW LEVEL SECURITY;
    REVOKE UPDATE (posted_at, post_url) ON content_plan_items FROM one_app;
    ALTER TABLE content_plan_items
      DROP CONSTRAINT content_plan_items_posted_check,
      DROP CONSTRAINT content_plan_items_app_check;
    ALTER TABLE content_plan_items DROP COLUMN post_url, DROP COLUMN posted_at;
    ALTER TABLE content_plan_items ADD CONSTRAINT content_plan_items_app_check CHECK ((app_id IS NULL) = (app_ref IS NULL)
        AND (app_ref IS NULL) = (accepted_at IS NULL) AND (app_id IS NULL OR channel IN ('video', 'zalo_oa')));
    """)

"""ONE-162: inquiry sources for the content channels Zalo OA, TikTok and YouTube (DATA-CONTRACT §111).

Founder 15/12/2026 20:27 VN ("làm"): one board per marketing channel (posts, views, inquiries, new customers,
first-order revenue). Until now an inquiry from the Zalo OA, a TikTok or a YouTube video had no source of its own
(`zalo` is a personal Zalo chat or call; the videos landed in `other`). The board itself reads existing tables.
"""
from alembic import op

revision = "088_channel_sources"
down_revision = "087_send_switches"
branch_labels = None
depends_on = None

OLD_SOURCES = ("'phone_call', 'zalo', 'facebook', 'website', 'google_maps', 'google_ads', 'walk_in', 'referral', "
               "'field_visit', 'other', 'new_business'")
NEW_SOURCES = "'zalo_oa', 'tiktok', 'youtube'"


def upgrade():
    op.execute(f"""
    ALTER TABLE inquiries DROP CONSTRAINT inquiries_source_check;
    ALTER TABLE inquiries ADD CONSTRAINT inquiries_source_check CHECK (source IN ({OLD_SOURCES}, {NEW_SOURCES}));
    """)


def downgrade():
    op.execute(f"""
    ALTER TABLE inquiries NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM inquiries WHERE source IN ({NEW_SOURCES})) THEN
        RAISE EXCEPTION 'inquiries with the new sources would be lost';
      END IF;
    END $$;
    ALTER TABLE inquiries DROP CONSTRAINT inquiries_source_check;
    ALTER TABLE inquiries ADD CONSTRAINT inquiries_source_check CHECK (source IN ({OLD_SOURCES}));
    ALTER TABLE inquiries FORCE ROW LEVEL SECURITY;
    """)

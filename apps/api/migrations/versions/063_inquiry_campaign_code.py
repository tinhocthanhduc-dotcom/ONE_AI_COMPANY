"""ONE-113: the campaign code a person read out when asking (DATA-CONTRACT §86, Founder 11/12/2026).

A business's own marketing software (for Thành Đức: its SEO/campaign app) gives every campaign a short code that the
customer reads out ("TD136X"). Staff record inquiries only in ONE from now on, so the code is kept on the inquiry
and goes, with the source and the first order, to that software through the read-only inquiry feed (no name,
phone, tax code or need). Optional; set once when the inquiry is recorded. It must contain a letter, so a phone
number typed into the wrong box is refused instead of leaving ONE (review #244 L1).
"""
from alembic import op

revision = "063_inquiry_campaign_code"
down_revision = "062_staff_accounts"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE inquiries ADD COLUMN campaign_code varchar(24)
      CHECK (campaign_code IS NULL OR (campaign_code ~ '^[A-Z0-9][A-Z0-9-]{1,23}$' AND campaign_code ~ '[A-Z]'));
    GRANT INSERT (campaign_code) ON inquiries TO one_app;
    """)


def downgrade():
    # Refuse to drop recorded campaign codes silently (review #244 L3); RLS would hide other tenants' rows.
    op.execute("""
    ALTER TABLE inquiries NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM inquiries WHERE campaign_code IS NOT NULL) THEN
        RAISE EXCEPTION 'inquiry campaign codes would be lost';
      END IF;
    END $$;
    ALTER TABLE inquiries FORCE ROW LEVEL SECURITY;
    REVOKE INSERT (campaign_code) ON inquiries FROM one_app;
    ALTER TABLE inquiries DROP COLUMN campaign_code;
    """)

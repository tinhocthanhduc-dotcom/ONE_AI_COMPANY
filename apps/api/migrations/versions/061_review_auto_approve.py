"""ONE-105: a new-customer list not approved within 7 days of its case is approved by ONE (Founder, 11/12/2026).

`new_customer_reviews.auto_approved`: true when ONE approved the whole list (no one left out, no person); then
`approved_by` is empty. Still written once.
"""
from alembic import op

revision = "061_review_auto_approve"
down_revision = "060_new_customer_fee"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE new_customer_reviews ALTER COLUMN approved_by DROP NOT NULL;
    ALTER TABLE new_customer_reviews ADD COLUMN auto_approved boolean NOT NULL DEFAULT false;
    ALTER TABLE new_customer_reviews ADD CONSTRAINT new_customer_reviews_who
      CHECK ((approved_by IS NULL) = auto_approved AND (NOT auto_approved OR cardinality(excluded_ids) = 0));
    GRANT INSERT (auto_approved) ON new_customer_reviews TO one_app;
    """)


def downgrade():
    op.execute("""
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM new_customer_reviews WHERE auto_approved) THEN
        RAISE EXCEPTION 'automatic approvals would be lost';
      END IF;
    END $$;
    REVOKE INSERT (auto_approved) ON new_customer_reviews FROM one_app;
    ALTER TABLE new_customer_reviews DROP CONSTRAINT new_customer_reviews_who;
    ALTER TABLE new_customer_reviews DROP COLUMN auto_approved;
    ALTER TABLE new_customer_reviews ALTER COLUMN approved_by SET NOT NULL;
    """)

"""ONE-152 (issue #321): a collection case closes on the payment that settled it.

The app API lists only documents still owed (/one/v1/receivables), so a receivable the customer paid in full leaves the
source and its row is removed: the "Thu nợ" case then closed as not_needed with no amount. Now:

- `biz_receivables.source_type`, `source_external_id`: the document owed (order, service ticket, opening debt), named
  as receipts (biz_receipts) name it.
- `collection_subjects`: what a collection case collects, written when the case opens (the receivable may disappear
  later): receivable external id, document, amount open at opening, and the confirmed receipts for the document at
  opening (`receipts_at_open_minor`, review #322 M1: a payment made before the case opened but confirmed after it
  counts, by difference, whatever its received_on). `missing_since` is set by the case check the first
  time the receivable is gone without a confirmed receipt for the document (receipts sync on their own schedule).
"""
from alembic import op

revision = "079_collection_receipts"
down_revision = "078_autonomy_rules"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
SOURCE_TYPES = "'order', 'service_ticket', 'opening_debt'"


def upgrade():
    op.execute(f"""
    ALTER TABLE biz_receivables
      ADD COLUMN source_type varchar(20) CHECK (source_type IS NULL OR source_type IN ({SOURCE_TYPES})),
      ADD COLUMN source_external_id varchar(200);
    CREATE INDEX biz_receipts_document ON biz_receipts (organization_id, source_type, source_external_id)
      WHERE source_external_id IS NOT NULL;

    CREATE TABLE collection_subjects (
      case_id uuid PRIMARY KEY,
      organization_id uuid NOT NULL REFERENCES organizations(id),
      receivable_external_id varchar(200) NOT NULL CHECK (length(receivable_external_id) > 0),
      source_type varchar(20) CHECK (source_type IS NULL OR source_type IN ({SOURCE_TYPES})),
      source_external_id varchar(200),
      open_minor bigint NOT NULL CHECK (open_minor >= 0),
      receipts_at_open_minor bigint NOT NULL DEFAULT 0 CHECK (receipts_at_open_minor >= 0),
      missing_since timestamptz,
      created_at timestamptz NOT NULL DEFAULT now(),
      FOREIGN KEY (organization_id, case_id) REFERENCES cases(organization_id, id),
      CHECK ((source_type IS NULL) = (source_external_id IS NULL))
    );
    REVOKE ALL ON collection_subjects FROM PUBLIC, one_app;
    GRANT SELECT ON collection_subjects TO one_app;
    GRANT INSERT (case_id, organization_id, receivable_external_id, source_type, source_external_id, open_minor,
      receipts_at_open_minor) ON collection_subjects TO one_app;
    GRANT UPDATE (missing_since) ON collection_subjects TO one_app;
    ALTER TABLE collection_subjects ENABLE ROW LEVEL SECURITY;
    ALTER TABLE collection_subjects FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON collection_subjects USING ({TENANT}) WITH CHECK ({TENANT});
    """)


def downgrade():
    # Review #322 L2: open collection cases would lose their document and close the old way.
    op.execute("""
    ALTER TABLE collection_subjects NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM collection_subjects) THEN
        RAISE EXCEPTION 'collection subjects would be lost';
      END IF;
    END $$;
    DROP TABLE collection_subjects;
    DROP INDEX biz_receipts_document;
    ALTER TABLE biz_receivables DROP COLUMN source_external_id, DROP COLUMN source_type;
    """)

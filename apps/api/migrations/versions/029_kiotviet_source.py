"""KiotViet source kind (ONE-048, ADR-0006 D4).

The sync service reads a KiotViet shop (products, stock, customers, invoices with lines, debt) with
the shop's own API key, sealed like every source secret (ADR-0003 D5). Only the kind is new: the
rows go into the existing biz_* tables.
"""
from alembic import op

revision = "029_kiotviet_source"
down_revision = "028_search_terms"
branch_labels = None
depends_on = None

KINDS_OLD = "'google_sheets', 'xlsx_upload', 'fake', 'gsc'"


def upgrade():
    op.execute(f"""
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_kind_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_kind_check CHECK (kind IN ({KINDS_OLD}, 'kiotviet'));
    -- A KiotViet source always carries its sealed key, fills a shop entity, and never a search term.
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_kiotviet_shape CHECK (kind <> 'kiotviet' OR (
      entity IN ('products', 'inventory', 'customers', 'orders', 'receivables') AND source_ref IS NULL
      AND (status = 'deleted' OR secret_ciphertext IS NOT NULL)));
    """)


def downgrade():
    op.execute(f"""
    ALTER TABLE data_sources NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM data_sources WHERE kind = 'kiotviet') THEN
        RAISE EXCEPTION 'kiotviet sources would be lost';
      END IF;
    END $$;
    ALTER TABLE data_sources FORCE ROW LEVEL SECURITY;
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_kiotviet_shape;
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_kind_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_kind_check CHECK (kind IN ({KINDS_OLD}));
    """)

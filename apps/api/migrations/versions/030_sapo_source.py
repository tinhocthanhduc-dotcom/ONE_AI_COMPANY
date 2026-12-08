"""Sapo source kind (ONE-048 PR2, ADR-0006 D4).

The sync service reads a Sapo store (variants, stock, customers, orders with lines) with a private
app key the customer gives read-only access; sealed like every source secret (ADR-0003 D5).
"""
from alembic import op

revision = "030_sapo_source"
down_revision = "029_kiotviet_source"
branch_labels = None
depends_on = None

KINDS_OLD = "'google_sheets', 'xlsx_upload', 'fake', 'gsc', 'kiotviet'"


def upgrade():
    op.execute(f"""
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_kind_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_kind_check CHECK (kind IN ({KINDS_OLD}, 'sapo'));
    -- Sapo has no customer debt in its API: no receivables. Always carries its sealed key.
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_sapo_shape CHECK (kind <> 'sapo' OR (
      entity IN ('products', 'inventory', 'customers', 'orders') AND source_ref IS NULL
      AND (status = 'deleted' OR secret_ciphertext IS NOT NULL)));
    """)


def downgrade():
    op.execute(f"""
    ALTER TABLE data_sources NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM data_sources WHERE kind = 'sapo') THEN
        RAISE EXCEPTION 'sapo sources would be lost';
      END IF;
    END $$;
    ALTER TABLE data_sources FORCE ROW LEVEL SECURITY;
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_sapo_shape;
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_kind_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_kind_check CHECK (kind IN ({KINDS_OLD}));
    """)

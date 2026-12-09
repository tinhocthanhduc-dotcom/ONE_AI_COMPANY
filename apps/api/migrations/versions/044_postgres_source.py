"""Read-only PostgreSQL source kind (ONE-067, ADR-0003 D3).

New source kind `postgres_ro`: the sync service reads fixed views one_export.<entity> of a customer's own
PostgreSQL database with a role that may only SELECT, inside a READ ONLY transaction with a statement
timeout. The host must be on the operator's allowlist (ONE_PG_SOURCE_HOSTS of the sync service); the
role and password are sealed like every source secret (ADR-0003 D5) and are the proof of control.
"""
from alembic import op

revision = "044_postgres_source"
down_revision = "043_messenger_inbox"
branch_labels = None
depends_on = None

KINDS_OLD = "'google_sheets', 'xlsx_upload', 'fake', 'gsc', 'kiotviet', 'sapo', 'facebook_page', 'google_business', 'facebook_messenger'"


def upgrade():
    op.execute(f"""
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_kind_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_kind_check CHECK (kind IN ({KINDS_OLD}, 'postgres_ro'));
    -- One fixed view per entity; the connection lives in config, the role and password in the sealed secret.
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_postgres_ro_shape CHECK (kind <> 'postgres_ro' OR (
      entity IN ('products', 'customers', 'orders', 'order_lines', 'inventory', 'receivables') AND source_ref IS NULL
      AND (status = 'deleted' OR secret_ciphertext IS NOT NULL)));
    """)


def downgrade():
    op.execute(f"""
    ALTER TABLE data_sources NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM data_sources WHERE kind = 'postgres_ro') THEN
        RAISE EXCEPTION 'postgres_ro sources would be lost';
      END IF;
    END $$;
    ALTER TABLE data_sources FORCE ROW LEVEL SECURITY;
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_postgres_ro_shape;
    ALTER TABLE data_sources DROP CONSTRAINT data_sources_kind_check;
    ALTER TABLE data_sources ADD CONSTRAINT data_sources_kind_check CHECK (kind IN ({KINDS_OLD}));
    """)

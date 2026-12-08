"""Common business data model and data sources (ONE-034 PR1, ADR-0003 D2, D3, D5).

Schema only: the sync service and its role (one_sync) come in PR2. one_app reads biz_* tables,
registers sources and queues sync runs; it can write a sealed secret but never read it back.
"""
from alembic import op

revision = "018_biz_data"
down_revision = "017_business_profiles"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
BIZ_TABLES = ("biz_receivables", "biz_inventory", "biz_order_lines", "biz_orders", "biz_customers", "biz_products")
# Columns of data_sources that one_app may read: everything except the sealed secret.
SOURCE_READ = ("id, organization_id, kind, entity, name, source_ref, config, mapping, schedule_minutes, status, "
               "verify_code, secret_key_id, created_by, created_at, updated_at, verified_at, last_synced_at, deleted_at")


def _rls(table):
    return f"""
    ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
    ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON {table} USING ({TENANT}) WITH CHECK ({TENANT});
    """


def _biz(table, columns):
    # Every canonical row belongs to one source of the same organization (composite keys, ADR-0001 D1.3).
    return f"""
    CREATE TABLE {table} (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      source_id uuid NOT NULL, external_id varchar(200) NOT NULL CHECK (length(external_id) > 0),
      {columns},
      extra jsonb NOT NULL DEFAULT '{{}}'::jsonb CHECK (jsonb_typeof(extra) = 'object' AND pg_column_size(extra) <= 4096),
      synced_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, id), UNIQUE (organization_id, source_id, external_id),
      FOREIGN KEY (organization_id, source_id) REFERENCES data_sources(organization_id, id)
    );
    REVOKE ALL ON {table} FROM PUBLIC, one_app;
    GRANT SELECT ON {table} TO one_app;
    """ + _rls(table)


def upgrade():
    op.execute(f"""
    CREATE TABLE data_sources (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      kind text NOT NULL CHECK (kind IN ('google_sheets', 'xlsx_upload', 'fake')),
      entity text NOT NULL CHECK (entity IN ('products', 'customers', 'orders', 'order_lines', 'inventory', 'receivables')),
      name varchar(200) NOT NULL CHECK (length(name) > 0),
      -- Identifier at the source (e.g. spreadsheet id); one live binding per source across all tenants.
      source_ref varchar(200) CHECK (source_ref IS NULL OR length(source_ref) > 0),
      config jsonb NOT NULL DEFAULT '{{}}'::jsonb CHECK (jsonb_typeof(config) = 'object' AND pg_column_size(config) <= 4096),
      mapping jsonb NOT NULL CHECK (jsonb_typeof(mapping) = 'object' AND pg_column_size(mapping) <= 4096),
      schedule_minutes integer NOT NULL DEFAULT 60 CHECK (schedule_minutes BETWEEN 15 AND 1440),
      status text NOT NULL DEFAULT 'pending_verification'
        CHECK (status IN ('pending_verification', 'active', 'paused', 'failed', 'deleted')),
      verify_code varchar(64) NOT NULL CHECK (verify_code ~ '^ONE-[A-Za-z0-9_-]{{24,59}}$'),
      secret_ciphertext bytea CHECK (secret_ciphertext IS NULL OR length(secret_ciphertext) <= 8192),
      secret_key_id varchar(32),
      created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
      updated_at timestamptz NOT NULL DEFAULT now(), verified_at timestamptz, last_synced_at timestamptz,
      deleted_at timestamptz,
      UNIQUE (organization_id, id), UNIQUE (verify_code),
      CHECK ((secret_ciphertext IS NULL) = (secret_key_id IS NULL)),
      CHECK ((status = 'deleted') = (deleted_at IS NOT NULL)),
      CHECK (status <> 'deleted' OR secret_ciphertext IS NULL),
      CHECK (status <> 'active' OR verified_at IS NOT NULL),
      FOREIGN KEY (organization_id, created_by) REFERENCES memberships(organization_id, user_id)
    );
    -- A spreadsheet is bound to one organization only once the ONE_VERIFY code has been read from
    -- it (sync sets verified_at); unverified sources reserve nothing, so nobody can squat on an id.
    CREATE UNIQUE INDEX data_sources_live_ref ON data_sources (kind, source_ref)
      WHERE source_ref IS NOT NULL AND deleted_at IS NULL AND verified_at IS NOT NULL;
    REVOKE ALL ON data_sources FROM PUBLIC, one_app;
    GRANT SELECT ({SOURCE_READ}) ON data_sources TO one_app;
    -- No status, verified_at or last_synced_at: a new source always starts unverified.
    GRANT INSERT (id, organization_id, kind, entity, name, source_ref, config, mapping, schedule_minutes,
      verify_code, secret_ciphertext, secret_key_id, created_by) ON data_sources TO one_app;
    GRANT UPDATE (name, mapping, schedule_minutes, status, secret_ciphertext, secret_key_id, updated_at, deleted_at)
      ON data_sources TO one_app;
    {_rls("data_sources")}

    CREATE TABLE sync_runs (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      source_id uuid NOT NULL,
      trigger text NOT NULL CHECK (trigger IN ('schedule', 'manual')),
      status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
      requested_by uuid, created_at timestamptz NOT NULL DEFAULT now(),
      started_at timestamptz, finished_at timestamptz, lease_owner uuid, lease_expires_at timestamptz,
      rows_received integer NOT NULL DEFAULT 0 CHECK (rows_received >= 0),
      rows_written integer NOT NULL DEFAULT 0 CHECK (rows_written >= 0),
      rows_skipped integer NOT NULL DEFAULT 0 CHECK (rows_skipped >= 0),
      error_code varchar(64) CHECK (error_code IS NULL OR error_code ~ '^[a-z_]{{1,64}}$'),
      skip_reasons jsonb NOT NULL DEFAULT '{{}}'::jsonb CHECK (jsonb_typeof(skip_reasons) = 'object' AND pg_column_size(skip_reasons) <= 2048),
      UNIQUE (organization_id, id),
      CHECK (trigger = 'schedule' OR requested_by IS NOT NULL),
      FOREIGN KEY (organization_id, source_id) REFERENCES data_sources(organization_id, id)
    );
    -- At most one queued or running sync per source.
    CREATE UNIQUE INDEX sync_runs_one_open ON sync_runs (source_id) WHERE status IN ('queued', 'running');
    CREATE INDEX sync_runs_source_time ON sync_runs (organization_id, source_id, created_at);
    REVOKE ALL ON sync_runs FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON sync_runs TO one_app;
    {_rls("sync_runs")}
    """)
    op.execute(_biz("biz_products", """code varchar(100), name varchar(300) NOT NULL, category varchar(200), unit varchar(50),
      price_minor bigint CHECK (price_minor IS NULL OR price_minor >= 0),
      cost_minor bigint CHECK (cost_minor IS NULL OR cost_minor >= 0),
      status varchar(50)"""))
    # ADR-0003 point 1: no phone, email or street address for customers in v1.
    op.execute(_biz("biz_customers", """code varchar(100), display_name varchar(300) NOT NULL, segment varchar(200),
      province varchar(100)"""))
    op.execute(_biz("biz_orders", """customer_id uuid, ordered_at timestamptz NOT NULL, status varchar(50),
      total_minor bigint NOT NULL CHECK (total_minor >= 0),
      discount_minor bigint NOT NULL DEFAULT 0 CHECK (discount_minor >= 0), channel varchar(100),
      FOREIGN KEY (organization_id, customer_id) REFERENCES biz_customers(organization_id, id)"""))
    op.execute(_biz("biz_order_lines", """order_id uuid NOT NULL, product_id uuid,
      quantity numeric(14,3) NOT NULL CHECK (quantity >= 0),
      unit_price_minor bigint NOT NULL CHECK (unit_price_minor >= 0),
      line_total_minor bigint NOT NULL CHECK (line_total_minor >= 0),
      FOREIGN KEY (organization_id, order_id) REFERENCES biz_orders(organization_id, id),
      FOREIGN KEY (organization_id, product_id) REFERENCES biz_products(organization_id, id)"""))
    op.execute(_biz("biz_inventory", """product_id uuid, warehouse varchar(200),
      quantity numeric(14,3) NOT NULL, snapshot_at timestamptz NOT NULL,
      FOREIGN KEY (organization_id, product_id) REFERENCES biz_products(organization_id, id)"""))
    op.execute(_biz("biz_receivables", """customer_id uuid, amount_minor bigint NOT NULL CHECK (amount_minor >= 0),
      paid_minor bigint NOT NULL DEFAULT 0 CHECK (paid_minor >= 0), due_date date, status varchar(50),
      FOREIGN KEY (organization_id, customer_id) REFERENCES biz_customers(organization_id, id)"""))


def downgrade():
    # Refuse to drop synced data or configured sources; RLS would hide other tenants' rows.
    tables = ("data_sources",) + BIZ_TABLES
    op.execute("".join(f"ALTER TABLE {t} NO FORCE ROW LEVEL SECURITY;\n" for t in tables) + """
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM data_sources) THEN
        RAISE EXCEPTION 'data sources would be lost';
      END IF;
    END $$;
    """ + "".join(f"DROP TABLE {t};\n" for t in BIZ_TABLES) + "DROP TABLE sync_runs;\nDROP TABLE data_sources;\n")

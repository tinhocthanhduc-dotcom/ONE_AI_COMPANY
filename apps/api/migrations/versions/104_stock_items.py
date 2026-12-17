"""ONE-180: per-SKU settings of the shop's stock book, edited on the stock list (Founder 18/12/2026: "khách phản hồi
khó dùng, làm giao diện trực quan hơn, vd như việc bấm sửa ngay trên danh sách").

stock_items keeps what a SKU is, not how many there are: its display name and the shop's own selling price. Quantity
and cost stay in the append-only stock_moves (an edit on the list writes a count there). One row per SKU, updated in
place by admin+; nothing is sent outside ONE and no model reads it.
"""
from alembic import op
from sqlalchemy import text

revision = "104_stock_items"
down_revision = "102_platform_org_reset"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    CREATE TABLE stock_items (
      organization_id uuid NOT NULL REFERENCES organizations(id),
      sku varchar(100) NOT NULL CHECK (btrim(sku) <> '' AND sku = btrim(sku)),
      name varchar(300) NOT NULL DEFAULT '',
      sale_price_minor bigint CHECK (sale_price_minor IS NULL OR sale_price_minor BETWEEN 0 AND 1000000000000),
      updated_by uuid NOT NULL, updated_at timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY (organization_id, sku),
      FOREIGN KEY (organization_id, updated_by) REFERENCES memberships(organization_id, user_id)
    );
    ALTER TABLE stock_items ENABLE ROW LEVEL SECURITY;
    ALTER TABLE stock_items FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON stock_items USING ({TENANT}) WITH CHECK ({TENANT});
    REVOKE ALL ON stock_items FROM PUBLIC, one_app;
    GRANT SELECT, INSERT, UPDATE ON stock_items TO one_app;
    """)
    _reset_tables(add="stock_items")


def _reset_tables(add=None, drop=None):
    """A platform reset empties stock_items too (tenant_tables.RESET, migration 102's platform_reset_tables)."""
    current = set(op.get_bind().scalar(text("SELECT platform_reset_tables()")))
    tables = sorted((current | {add}) - {drop, None})
    listed = ", ".join(f"'{t}'" for t in tables)
    op.execute(f"""CREATE OR REPLACE FUNCTION platform_reset_tables() RETURNS text[] LANGUAGE sql IMMUTABLE
      AS $$ SELECT ARRAY[{listed}]::text[] $$;
    REVOKE ALL ON FUNCTION platform_reset_tables() FROM PUBLIC;""")


def downgrade():
    _reset_tables(drop="stock_items")
    op.execute("""
    ALTER TABLE stock_items NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM stock_items) THEN RAISE EXCEPTION 'stock item settings would be lost'; END IF;
    END $$;
    DROP TABLE stock_items;
    """)

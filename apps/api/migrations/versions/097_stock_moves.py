"""ONE-170: the shop's own stock book (Founder 17/12/2026: "cảnh báo sản phẩm bán chậm + quản lý kho").

A shop that sells only on Shopee / TikTok Shop (sales_model "marketplace", ONE-166) has no sales software that keeps
stock, so the owner or an admin writes it in ONE: a stock count (kiểm kho), goods received (nhập hàng, with unit cost)
or an adjustment (hỏng, mất, quà tặng). Stock on hand is computed by code: the last count, plus moves after it, minus
units sold on synced orders after it (cancelled and returned orders excluded). Rows are append-only: a mistake is
corrected by a new adjustment or count, never by editing or deleting.
"""
from alembic import op

revision = "097_stock_moves"
down_revision = "096_platform_org_manage"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    CREATE TABLE stock_moves (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      kind varchar(10) NOT NULL CHECK (kind IN ('count', 'receive', 'adjust')),
      sku varchar(100) NOT NULL CHECK (btrim(sku) <> '' AND sku = btrim(sku)),
      name varchar(300) NOT NULL DEFAULT '',
      quantity numeric(14,3) NOT NULL CHECK (quantity BETWEEN -1000000000 AND 1000000000),
      unit_cost_minor bigint CHECK (unit_cost_minor IS NULL OR unit_cost_minor BETWEEN 0 AND 1000000000000),
      moved_on date NOT NULL CHECK (moved_on BETWEEN DATE '2000-01-01' AND DATE '2100-12-31'),
      note varchar(300) NOT NULL DEFAULT '',
      batch_id uuid NOT NULL,
      created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
      CHECK ((kind = 'count' AND quantity >= 0) OR (kind = 'receive' AND quantity > 0)
          OR (kind = 'adjust' AND quantity <> 0 AND unit_cost_minor IS NULL)),
      UNIQUE (organization_id, id),
      FOREIGN KEY (organization_id, created_by) REFERENCES memberships(organization_id, user_id)
    );
    CREATE INDEX stock_moves_sku ON stock_moves (organization_id, sku, moved_on, created_at);
    ALTER TABLE stock_moves ENABLE ROW LEVEL SECURITY;
    ALTER TABLE stock_moves FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON stock_moves USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER stock_moves_append_only BEFORE UPDATE OR DELETE ON stock_moves
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER stock_moves_no_truncate BEFORE TRUNCATE ON stock_moves
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    REVOKE ALL ON stock_moves FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON stock_moves TO one_app;
    """)


def downgrade():
    op.execute("""
    ALTER TABLE stock_moves NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM stock_moves) THEN RAISE EXCEPTION 'stock moves would be lost'; END IF;
    END $$;
    DROP TABLE stock_moves;
    """)

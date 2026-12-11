"""ONE-120 (issue #257): the CEO split goes down to each person; the owner can change any person's target.

- staff_targets: the target of one person for one KPI of one month. `formula` rows are written by the CEO split
  (code: the department target shared among the people of that department by capacity, and by their own sales of
  the three previous months when orders carry a seller code); `owner` rows are set by hand and a later split never
  overwrites them. A person who left the department keeps their formula row at 0 with basis rule "left" (rows are
  never deleted, like kpi_targets). Personal data of employees: the owner reads every row, a person only their own.
- staff_profiles.seller_code: the code of the person in the business's sales software, matched (case-insensitive)
  to biz_orders.extra.seller, the optional "seller" column of an order source. Unique per organization.
"""
from alembic import op

revision = "067_staff_targets"
down_revision = "066_quote_link"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    CREATE TABLE staff_targets (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      month date NOT NULL CHECK (extract(day FROM month) = 1),
      user_id uuid NOT NULL,
      kpi_key varchar(60) NOT NULL CHECK (kpi_key ~ '^[a-z][a-z_]*\\.[a-z][a-z0-9_]*$'),
      target bigint NOT NULL CHECK (target BETWEEN 0 AND 1000000000000000),
      source text NOT NULL CHECK (source IN ('formula', 'owner')),
      basis jsonb NOT NULL DEFAULT '{{}}'::jsonb CHECK (jsonb_typeof(basis) = 'object' AND pg_column_size(basis) <= 4096),
      set_by uuid NOT NULL, updated_at timestamptz NOT NULL DEFAULT now(),
      version integer NOT NULL DEFAULT 1,
      UNIQUE (organization_id, month, user_id, kpi_key),
      FOREIGN KEY (organization_id, user_id) REFERENCES memberships(organization_id, user_id),
      FOREIGN KEY (organization_id, set_by) REFERENCES memberships(organization_id, user_id)
    );
    ALTER TABLE staff_targets ENABLE ROW LEVEL SECURITY;
    ALTER TABLE staff_targets FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON staff_targets USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER staff_targets_no_delete BEFORE DELETE ON staff_targets FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER staff_targets_no_truncate BEFORE TRUNCATE ON staff_targets
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER staff_targets_version BEFORE UPDATE ON staff_targets FOR EACH ROW EXECUTE FUNCTION versioned_row();
    REVOKE ALL ON staff_targets FROM PUBLIC, one_app;
    GRANT SELECT ON staff_targets TO one_app;
    GRANT INSERT (id, organization_id, month, user_id, kpi_key, target, source, basis, set_by) ON staff_targets TO one_app;
    GRANT UPDATE (target, source, basis, set_by, updated_at, version) ON staff_targets TO one_app;

    ALTER TABLE staff_profiles ADD COLUMN seller_code varchar(100)
      CHECK (seller_code IS NULL OR (seller_code = btrim(seller_code) AND seller_code <> ''));
    CREATE UNIQUE INDEX staff_profiles_seller ON staff_profiles (organization_id, lower(seller_code))
      WHERE seller_code IS NOT NULL;
    GRANT INSERT (seller_code), UPDATE (seller_code) ON staff_profiles TO one_app;
    CREATE INDEX biz_orders_seller ON biz_orders (organization_id, lower(extra->>'seller'), ordered_at)
      WHERE extra ? 'seller';
    """)


def downgrade():
    op.execute("""
    ALTER TABLE staff_targets NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE staff_profiles NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM staff_targets) OR EXISTS (SELECT 1 FROM staff_profiles WHERE seller_code IS NOT NULL) THEN
        RAISE EXCEPTION 'staff targets or seller codes would be lost';
      END IF;
    END $$;
    ALTER TABLE staff_profiles FORCE ROW LEVEL SECURITY;
    DROP INDEX biz_orders_seller;
    DROP INDEX staff_profiles_seller;
    ALTER TABLE staff_profiles DROP COLUMN seller_code;
    DROP TABLE staff_targets;
    """)

"""ONE-155: how much money the ONE cases bring, against a control group (Founder 13/12/2026, "10%, chỉ khách cũ, trừ
thu nợ").

- `effect_settings`: per organization, the share of eligible old customers kept as a control group (0–20 %, no row =
  effect.DEFAULT_PCT). Only the owner changes it (web Hiệu quả ONE); every change is audited.
- `effect_assignments`: one row each time a customer is eligible for an old-customer sales case (repurchase, winback,
  upsell): arm "one" (the case was opened, case_id set) or "control" (no case, on purpose). The report compares what
  each arm bought in the 30 days after. Debt collection and new customers have no control group.
Rows are written by the case passes (one_app, tenant transaction) and never updated or deleted.
"""
from alembic import op

revision = "082_effect_holdout"
down_revision = "081_ink_contracts"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    CREATE TABLE effect_settings (
      organization_id uuid PRIMARY KEY REFERENCES organizations(id),
      holdout_pct smallint NOT NULL CHECK (holdout_pct BETWEEN 0 AND 20),
      updated_by uuid NOT NULL,
      updated_at timestamptz NOT NULL DEFAULT now()
    );
    REVOKE ALL ON effect_settings FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON effect_settings TO one_app;
    GRANT UPDATE (holdout_pct, updated_by, updated_at) ON effect_settings TO one_app;
    ALTER TABLE effect_settings ENABLE ROW LEVEL SECURITY;
    ALTER TABLE effect_settings FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON effect_settings USING ({TENANT}) WITH CHECK ({TENANT});

    CREATE TABLE effect_assignments (
      id uuid PRIMARY KEY,
      organization_id uuid NOT NULL REFERENCES organizations(id),
      process_key varchar(40) NOT NULL CHECK (process_key IN ('repurchase', 'winback', 'upsell')),
      customer_id uuid NOT NULL,
      arm varchar(10) NOT NULL CHECK (arm IN ('one', 'control')),
      holdout_pct smallint NOT NULL CHECK (holdout_pct BETWEEN 0 AND 20),
      eligible_at timestamptz NOT NULL,
      case_id uuid,
      created_at timestamptz NOT NULL DEFAULT now(),
      CHECK ((arm = 'one') = (case_id IS NOT NULL)),
      FOREIGN KEY (organization_id, case_id) REFERENCES cases(organization_id, id)
    );
    CREATE INDEX effect_assignments_lookup ON effect_assignments (organization_id, process_key, customer_id, eligible_at);
    CREATE INDEX effect_assignments_time ON effect_assignments (organization_id, eligible_at);
    REVOKE ALL ON effect_assignments FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON effect_assignments TO one_app;
    ALTER TABLE effect_assignments ENABLE ROW LEVEL SECURITY;
    ALTER TABLE effect_assignments FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON effect_assignments USING ({TENANT}) WITH CHECK ({TENANT});
    """)


def downgrade():
    op.execute("""
    ALTER TABLE effect_assignments NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE effect_settings NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM effect_assignments) OR EXISTS (SELECT 1 FROM effect_settings) THEN
        RAISE EXCEPTION 'control group data would be lost: export effect_assignments first';
      END IF;
    END $$;
    DROP TABLE effect_assignments; DROP TABLE effect_settings;
    """)

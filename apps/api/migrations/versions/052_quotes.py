"""ONE-086 (ADR-0007 C06 PR2): quotes on a case (process "quote", quote_p2.py; PROCESSES.md P2).

- case_quotes: append-only versions of the quote a person enters on a quote case: lines (product, quantity, unit
  price, list price and cost at that time), totals, margin and the flags that sent it to the owner (C) or to a
  plain approval (B). ONE never sends the quote: the person sends it after the owner approved, and the order is
  still created in the business's own software.
"""
from alembic import op

revision = "052_quotes"
down_revision = "051_repurchase"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    CREATE TABLE case_quotes (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      case_id uuid NOT NULL,
      lines jsonb NOT NULL CHECK (jsonb_typeof(lines) = 'array' AND jsonb_array_length(lines) BETWEEN 1 AND 20),
      total_minor bigint NOT NULL CHECK (total_minor BETWEEN 0 AND 1000000000000000),
      cost_minor bigint CHECK (cost_minor BETWEEN 0 AND 1000000000000000),
      margin_bp integer CHECK (margin_bp BETWEEN -1000000 AND 10000),
      flags varchar(30)[] NOT NULL DEFAULT '{{}}' CHECK (cardinality(flags) <= 10),
      route varchar(20) NOT NULL CHECK (route IN ('approve', 'owner_price', 'owner')),
      created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
      FOREIGN KEY (organization_id, case_id) REFERENCES cases(organization_id, id),
      FOREIGN KEY (organization_id, created_by) REFERENCES memberships(organization_id, user_id)
    );
    CREATE INDEX case_quotes_case ON case_quotes (organization_id, case_id, created_at);
    ALTER TABLE case_quotes ENABLE ROW LEVEL SECURITY;
    ALTER TABLE case_quotes FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON case_quotes USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER case_quotes_no_update BEFORE UPDATE ON case_quotes FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER case_quotes_no_delete BEFORE DELETE ON case_quotes FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER case_quotes_no_truncate BEFORE TRUNCATE ON case_quotes
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    REVOKE ALL ON case_quotes FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON case_quotes TO one_app;
    """)


def downgrade():
    op.execute("""
    ALTER TABLE case_quotes NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE cases NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM case_quotes) OR EXISTS (SELECT 1 FROM cases WHERE process_key = 'quote') THEN
        RAISE EXCEPTION 'quotes would be lost';
      END IF;
    END $$;
    ALTER TABLE cases FORCE ROW LEVEL SECURITY;
    DROP TABLE case_quotes;
    """)

"""ONE-096: contracts with customers and their schedule (owner's request 10/12/2026; DATA-CONTRACT §77).

The business's sales software keeps orders, not contracts, so the owner (or an admin) enters each contract on the
web: one of five common kinds, its value and dates, and its schedule (deliveries, payments, milestones). Progress
is computed by code: items done, money collected, and for framework contracts the synced orders of the customer
against the committed value. Rows are never deleted; ONE never writes back to the source.
"""
from alembic import op

revision = "054_contracts"
down_revision = "053_recurring_plans"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def _guard(table):
    return f"""
    ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
    ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON {table} USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER {table}_version BEFORE UPDATE ON {table} FOR EACH ROW EXECUTE FUNCTION versioned_row();
    REVOKE ALL ON {table} FROM PUBLIC, one_app;
    GRANT SELECT ON {table} TO one_app;
    """


def upgrade():
    op.execute(f"""
    CREATE TABLE contracts (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      kind varchar(20) NOT NULL CHECK (kind IN ('sale', 'framework', 'service', 'rental', 'project')),
      code varchar(50) NOT NULL DEFAULT '', title varchar(200) NOT NULL CHECK (btrim(title) <> ''),
      customer_id uuid, customer_name varchar(200) NOT NULL DEFAULT '',
      value_minor bigint NOT NULL CHECK (value_minor BETWEEN 0 AND 1000000000000000),
      signed_on date, starts_on date NOT NULL, ends_on date CHECK (ends_on IS NULL OR ends_on >= starts_on),
      status varchar(20) NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'done', 'cancelled')),
      note varchar(1000) NOT NULL DEFAULT '',
      created_by uuid NOT NULL, updated_by uuid,
      created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
      version integer NOT NULL DEFAULT 1,
      UNIQUE (organization_id, id),
      FOREIGN KEY (organization_id, created_by) REFERENCES memberships(organization_id, user_id),
      FOREIGN KEY (organization_id, updated_by) REFERENCES memberships(organization_id, user_id)
    );
    CREATE INDEX contracts_status ON contracts (organization_id, status, ends_on);
    {_guard("contracts")}
    GRANT INSERT (id, organization_id, kind, code, title, customer_id, customer_name, value_minor, signed_on, starts_on,
      ends_on, note, created_by) ON contracts TO one_app;
    GRANT UPDATE (status, note, ends_on, updated_by, updated_at, version) ON contracts TO one_app;

    CREATE TABLE contract_items (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id), contract_id uuid NOT NULL,
      kind varchar(20) NOT NULL CHECK (kind IN ('delivery', 'payment', 'milestone')),
      title varchar(200) NOT NULL CHECK (btrim(title) <> ''), due_on date NOT NULL,
      amount_minor bigint NOT NULL DEFAULT 0 CHECK (amount_minor BETWEEN 0 AND 1000000000000000),
      done_on date, done_by uuid,
      created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
      version integer NOT NULL DEFAULT 1,
      FOREIGN KEY (organization_id, contract_id) REFERENCES contracts(organization_id, id),
      FOREIGN KEY (organization_id, done_by) REFERENCES memberships(organization_id, user_id)
    );
    CREATE INDEX contract_items_contract ON contract_items (organization_id, contract_id, due_on);
    {_guard("contract_items")}
    GRANT INSERT (id, organization_id, contract_id, kind, title, due_on, amount_minor) ON contract_items TO one_app;
    GRANT UPDATE (done_on, done_by, updated_at, version) ON contract_items TO one_app;
    """)


def downgrade():
    op.execute("""
    ALTER TABLE contracts NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM contracts) THEN RAISE EXCEPTION 'contracts would be lost'; END IF;
    END $$;
    DROP TABLE contract_items;
    DROP TABLE contracts;
    """)

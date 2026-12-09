"""E-invoice drafts for ONE's own invoices (ONE-058 PR1, ADR-0006 wave 5, level C).

ONE only prepares a file the owner imports into the e-invoice software (MISA, Viettel, ...); the owner
issues the e-invoice there. Nothing here talks to the tax authority or a provider.

- `ledger_customers` gains the buyer details an e-invoice needs (legal name, tax code, address, e-mail
  that receives the invoice). Only the owner changes them.
- `ledger_einvoice_refs`: after issuing in the software, the owner records its symbol/number against the
  ONE invoice. Insert-only, one per invoice (a mistake is fixed by voiding the ONE invoice, the same rule
  as the rest of the ledger), so an invoice is never exported twice by accident.
"""
from alembic import op

revision = "040_einvoice_drafts"
down_revision = "039_one_leads"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    ALTER TABLE ledger_customers
      ADD COLUMN legal_name varchar(400) NOT NULL DEFAULT '',
      -- Vietnamese tax code: 10 digits, or 10 digits + '-' + 3 for a dependent unit. Empty = buyer without one.
      ADD COLUMN tax_code varchar(14) NOT NULL DEFAULT '' CHECK (tax_code = '' OR tax_code ~ '^[0-9]{{10}}(-[0-9]{{3}})?$'),
      ADD COLUMN address varchar(400) NOT NULL DEFAULT '',
      ADD COLUMN invoice_email varchar(254) NOT NULL DEFAULT ''
        CHECK (invoice_email = '' OR invoice_email ~ '^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$');
    GRANT UPDATE (legal_name, tax_code, address, invoice_email) ON ledger_customers TO one_app;

    CREATE TABLE ledger_einvoice_refs (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      invoice_id uuid NOT NULL,
      -- Symbol and number as the software shows them, e.g. 1C26TAA-0000123.
      ref varchar(60) NOT NULL CHECK (ref ~ '^[A-Za-z0-9][A-Za-z0-9/._-]{{0,59}}$'),
      issued_on date NOT NULL,
      created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, invoice_id),
      UNIQUE (organization_id, ref),
      FOREIGN KEY (organization_id, invoice_id) REFERENCES ledger_invoices(organization_id, id),
      FOREIGN KEY (organization_id, created_by) REFERENCES memberships(organization_id, user_id)
    );
    ALTER TABLE ledger_einvoice_refs ENABLE ROW LEVEL SECURITY;
    ALTER TABLE ledger_einvoice_refs FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON ledger_einvoice_refs USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER ledger_einvoice_refs_no_update BEFORE UPDATE ON ledger_einvoice_refs
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER ledger_einvoice_refs_no_delete BEFORE DELETE ON ledger_einvoice_refs
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER ledger_einvoice_refs_no_truncate BEFORE TRUNCATE ON ledger_einvoice_refs
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    REVOKE ALL ON ledger_einvoice_refs FROM PUBLIC, one_app;
    GRANT SELECT ON ledger_einvoice_refs TO one_app;
    GRANT INSERT (id, organization_id, invoice_id, ref, issued_on, created_by) ON ledger_einvoice_refs TO one_app;

    -- Only a live ONE invoice gets an e-invoice reference.
    CREATE FUNCTION ledger_einvoice_ref_live() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF NOT EXISTS (SELECT 1 FROM ledger_invoices i WHERE i.organization_id = NEW.organization_id
                     AND i.id = NEW.invoice_id AND i.status IN ('draft', 'issued') FOR SHARE) THEN
        RAISE EXCEPTION 'e-invoice references go to live invoices only' USING ERRCODE = '23514';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER ledger_einvoice_refs_live BEFORE INSERT ON ledger_einvoice_refs
      FOR EACH ROW EXECUTE FUNCTION ledger_einvoice_ref_live();
    """)


def downgrade():
    # Refuse rather than lose recorded e-invoice references or buyer details.
    op.execute("""
    ALTER TABLE ledger_einvoice_refs NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE ledger_customers NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM ledger_einvoice_refs) OR EXISTS (SELECT 1 FROM ledger_customers
          WHERE legal_name <> '' OR tax_code <> '' OR address <> '' OR invoice_email <> '') THEN
        RAISE EXCEPTION 'e-invoice data exists; downgrade refused';
      END IF;
    END $$;
    DROP TABLE ledger_einvoice_refs;
    DROP FUNCTION ledger_einvoice_ref_live();
    ALTER TABLE ledger_customers DROP COLUMN legal_name, DROP COLUMN tax_code, DROP COLUMN address,
      DROP COLUMN invoice_email;
    ALTER TABLE ledger_customers FORCE ROW LEVEL SECURITY;
    """)

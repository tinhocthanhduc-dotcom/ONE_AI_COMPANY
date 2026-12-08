"""ONE's own company ledger (ONE-038, ADR-0004): plans, customers, subscriptions, invoices, payments,
expenses and capital.

Documents are immutable: one_app may INSERT and UPDATE only status columns (column grants), never
DELETE; triggers enforce the allowed status changes, block deletes and keep payments within the
invoice amount even under concurrent requests. Mistakes are voided with a reason, not edited.
"""
from alembic import op

revision = "022_one_ledger"
down_revision = "021_sales_reports"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
TABLES = ("ledger_capital", "ledger_expenses", "ledger_payments", "ledger_invoices", "ledger_subscriptions",
          "ledger_customers", "ledger_plans")
# Who created a row, and voiding: the same shape on every document table.
CREATED = """created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, id),
      FOREIGN KEY (organization_id, created_by) REFERENCES memberships(organization_id, user_id)"""
VOID = """status text NOT NULL DEFAULT 'recorded' CHECK (status IN ('recorded', 'void')),
      voided_at timestamptz, voided_by uuid,
      void_reason varchar(300) CHECK (void_reason IS NULL OR length(btrim(void_reason)) > 0),
      CHECK ((status = 'void') = (voided_at IS NOT NULL AND voided_by IS NOT NULL AND void_reason IS NOT NULL))"""
VOID_COLUMNS = "status, voided_at, voided_by, void_reason"
MONTH = "CHECK ({col} IS NULL OR extract(day FROM {col}) = 1)"


def _guard(table):
    return f"""
    ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
    ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON {table} USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    REVOKE ALL ON {table} FROM PUBLIC, one_app;
    GRANT SELECT ON {table} TO one_app;
    """


def upgrade():
    op.execute(f"""
    -- recorded -> void is the only change a voidable document allows.
    CREATE FUNCTION ledger_void_only() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF OLD.status = 'recorded' AND NEW.status = 'void' THEN
        RETURN NEW;
      END IF;
      RAISE EXCEPTION '% may only change from recorded to void', TG_TABLE_NAME USING ERRCODE = '42501';
    END $$;

    CREATE TABLE ledger_plans (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      code varchar(50) NOT NULL CHECK (code ~ '^[A-Z0-9][A-Z0-9_-]{{0,49}}$'),
      name varchar(200) NOT NULL CHECK (length(btrim(name)) > 0),
      monthly_price_minor bigint NOT NULL CHECK (monthly_price_minor BETWEEN 0 AND 1000000000000),
      currency char(3) NOT NULL DEFAULT 'VND' CHECK (currency = 'VND'),
      active boolean NOT NULL DEFAULT true,
      {CREATED},
      UNIQUE (organization_id, code)
    );
    {_guard("ledger_plans")}
    GRANT INSERT (id, organization_id, code, name, monthly_price_minor, created_by) ON ledger_plans TO one_app;
    GRANT UPDATE (active) ON ledger_plans TO one_app;

    CREATE TABLE ledger_customers (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      name varchar(200) NOT NULL CHECK (length(btrim(name)) > 0),
      -- The platform organization this customer uses, when it has one (source of its AI cost, ADR-0004 D4).
      client_org_id uuid REFERENCES organizations(id),
      note varchar(500) NOT NULL DEFAULT '',
      {CREATED},
      UNIQUE (organization_id, client_org_id),
      CHECK (client_org_id IS NULL OR client_org_id <> organization_id)
    );
    {_guard("ledger_customers")}
    GRANT INSERT (id, organization_id, name, client_org_id, note, created_by) ON ledger_customers TO one_app;
    GRANT UPDATE (name, note) ON ledger_customers TO one_app;

    CREATE TABLE ledger_subscriptions (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      customer_id uuid NOT NULL, plan_id uuid NOT NULL,
      monthly_price_minor bigint NOT NULL CHECK (monthly_price_minor BETWEEN 0 AND 1000000000000),
      start_month date NOT NULL, end_month date,
      {CREATED},
      {MONTH.format(col="start_month")}, {MONTH.format(col="end_month")},
      CHECK (end_month IS NULL OR end_month >= start_month),
      FOREIGN KEY (organization_id, customer_id) REFERENCES ledger_customers(organization_id, id),
      FOREIGN KEY (organization_id, plan_id) REFERENCES ledger_plans(organization_id, id)
    );
    {_guard("ledger_subscriptions")}
    GRANT INSERT (id, organization_id, customer_id, plan_id, monthly_price_minor, start_month, created_by)
      ON ledger_subscriptions TO one_app;
    GRANT UPDATE (end_month) ON ledger_subscriptions TO one_app;
    -- A subscription can be ended once; the last billed month never moves.
    CREATE FUNCTION ledger_subscription_end_once() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF OLD.end_month IS NULL AND NEW.end_month IS NOT NULL THEN
        RETURN NEW;
      END IF;
      RAISE EXCEPTION 'a subscription can be ended only once' USING ERRCODE = '42501';
    END $$;
    CREATE TRIGGER ledger_subscriptions_end_once BEFORE UPDATE ON ledger_subscriptions
      FOR EACH ROW EXECUTE FUNCTION ledger_subscription_end_once();

    CREATE TABLE ledger_invoices (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      number varchar(30) NOT NULL CHECK (number ~ '^ONE-[0-9]{{4}}-[0-9]{{4,6}}$'),
      customer_id uuid NOT NULL, subscription_id uuid, period_month date,
      description varchar(300) NOT NULL CHECK (length(btrim(description)) > 0),
      amount_minor bigint NOT NULL CHECK (amount_minor BETWEEN 1 AND 1000000000000),
      currency char(3) NOT NULL DEFAULT 'VND' CHECK (currency = 'VND'),
      issue_date date NOT NULL, due_date date NOT NULL CHECK (due_date >= issue_date),
      status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'issued', 'void')),
      issued_at timestamptz, issued_by uuid,
      voided_at timestamptz, voided_by uuid,
      void_reason varchar(300) CHECK (void_reason IS NULL OR length(btrim(void_reason)) > 0),
      {CREATED},
      UNIQUE (organization_id, number),
      {MONTH.format(col="period_month")},
      CHECK ((subscription_id IS NULL) = (period_month IS NULL)),
      CHECK ((issued_at IS NULL) = (issued_by IS NULL)),
      CHECK (status <> 'issued' OR issued_at IS NOT NULL),
      CHECK ((status = 'void') = (voided_at IS NOT NULL AND voided_by IS NOT NULL AND void_reason IS NOT NULL)),
      FOREIGN KEY (organization_id, customer_id) REFERENCES ledger_customers(organization_id, id),
      FOREIGN KEY (organization_id, subscription_id) REFERENCES ledger_subscriptions(organization_id, id)
    );
    -- At most one live invoice per subscription and month (drafts from subscriptions are idempotent).
    CREATE UNIQUE INDEX ledger_invoices_one_per_month ON ledger_invoices (organization_id, subscription_id, period_month)
      WHERE subscription_id IS NOT NULL AND status <> 'void';
    {_guard("ledger_invoices")}
    -- No status column: a new invoice is always a draft.
    GRANT INSERT (id, organization_id, number, customer_id, subscription_id, period_month, description, amount_minor,
      issue_date, due_date, created_by) ON ledger_invoices TO one_app;
    GRANT UPDATE (status, issued_at, issued_by, voided_at, voided_by, void_reason) ON ledger_invoices TO one_app;

    CREATE TABLE ledger_payments (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      invoice_id uuid NOT NULL,
      amount_minor bigint NOT NULL CHECK (amount_minor BETWEEN 1 AND 1000000000000),
      received_on date NOT NULL,
      method text NOT NULL CHECK (method IN ('bank', 'cash', 'other')),
      reference varchar(100) NOT NULL DEFAULT '',
      {VOID},
      {CREATED},
      FOREIGN KEY (organization_id, invoice_id) REFERENCES ledger_invoices(organization_id, id)
    );
    {_guard("ledger_payments")}
    GRANT INSERT (id, organization_id, invoice_id, amount_minor, received_on, method, reference, created_by)
      ON ledger_payments TO one_app;
    GRANT UPDATE ({VOID_COLUMNS}) ON ledger_payments TO one_app;
    CREATE TRIGGER ledger_payments_void_only BEFORE UPDATE ON ledger_payments
      FOR EACH ROW EXECUTE FUNCTION ledger_void_only();

    -- Invoice: draft -> issued, draft -> void, issued -> void (only without live payments); nothing else.
    CREATE FUNCTION ledger_invoice_transition() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF OLD.status = 'draft' AND NEW.status = 'issued' AND NEW.voided_at IS NULL THEN
        RETURN NEW;
      END IF;
      IF OLD.status IN ('draft', 'issued') AND NEW.status = 'void' AND NEW.issued_at IS NOT DISTINCT FROM OLD.issued_at
         AND NEW.issued_by IS NOT DISTINCT FROM OLD.issued_by THEN
        IF EXISTS (SELECT 1 FROM ledger_payments p WHERE p.organization_id = OLD.organization_id
                   AND p.invoice_id = OLD.id AND p.status = 'recorded') THEN
          RAISE EXCEPTION 'void the payments first' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
      END IF;
      RAISE EXCEPTION 'invalid invoice status change' USING ERRCODE = '42501';
    END $$;
    CREATE TRIGGER ledger_invoices_transition BEFORE UPDATE ON ledger_invoices
      FOR EACH ROW EXECUTE FUNCTION ledger_invoice_transition();

    -- A payment goes to an issued invoice and live payments never exceed it. The invoice row is locked
    -- first, so two concurrent payments (or a payment racing a void) are serialized.
    CREATE FUNCTION ledger_payment_fits() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE inv record; paid bigint;
    BEGIN
      SELECT status, amount_minor INTO inv FROM ledger_invoices
        WHERE organization_id = NEW.organization_id AND id = NEW.invoice_id FOR UPDATE;
      IF inv.status IS DISTINCT FROM 'issued' THEN
        RAISE EXCEPTION 'payments go to issued invoices only' USING ERRCODE = '23514';
      END IF;
      SELECT coalesce(sum(amount_minor), 0) INTO paid FROM ledger_payments
        WHERE organization_id = NEW.organization_id AND invoice_id = NEW.invoice_id AND status = 'recorded';
      IF paid + NEW.amount_minor > inv.amount_minor THEN
        RAISE EXCEPTION 'payment exceeds the invoice balance' USING ERRCODE = '23514';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER ledger_payments_fit BEFORE INSERT ON ledger_payments
      FOR EACH ROW EXECUTE FUNCTION ledger_payment_fits();

    CREATE TABLE ledger_expenses (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      category text NOT NULL CHECK (category IN ('ai', 'server', 'other')),
      amount_minor bigint NOT NULL CHECK (amount_minor BETWEEN 0 AND 1000000000000),
      spent_on date NOT NULL,
      description varchar(300) NOT NULL CHECK (length(btrim(description)) > 0),
      source text NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'cost_report')),
      -- cost_report rows: the platform organization whose AI cost this is, and the month (ADR-0004 D4).
      source_org_id uuid REFERENCES organizations(id), period_month date,
      {VOID},
      {CREATED},
      {MONTH.format(col="period_month")},
      CHECK (source = 'cost_report' OR amount_minor > 0),
      CHECK ((source = 'cost_report') = (source_org_id IS NOT NULL AND period_month IS NOT NULL)),
      CHECK (source = 'manual' OR category = 'ai')
    );
    CREATE UNIQUE INDEX ledger_expenses_one_import ON ledger_expenses (organization_id, source_org_id, period_month)
      WHERE source = 'cost_report' AND status = 'recorded';
    {_guard("ledger_expenses")}
    GRANT INSERT (id, organization_id, category, amount_minor, spent_on, description, source, source_org_id,
      period_month, created_by) ON ledger_expenses TO one_app;
    GRANT UPDATE ({VOID_COLUMNS}) ON ledger_expenses TO one_app;
    CREATE TRIGGER ledger_expenses_void_only BEFORE UPDATE ON ledger_expenses
      FOR EACH ROW EXECUTE FUNCTION ledger_void_only();

    CREATE TABLE ledger_capital (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      kind text NOT NULL CHECK (kind IN ('contribution', 'withdrawal')),
      amount_minor bigint NOT NULL CHECK (amount_minor BETWEEN 1 AND 1000000000000),
      occurred_on date NOT NULL,
      note varchar(300) NOT NULL DEFAULT '',
      {VOID},
      {CREATED}
    );
    {_guard("ledger_capital")}
    GRANT INSERT (id, organization_id, kind, amount_minor, occurred_on, note, created_by) ON ledger_capital TO one_app;
    GRANT UPDATE ({VOID_COLUMNS}) ON ledger_capital TO one_app;
    CREATE TRIGGER ledger_capital_void_only BEFORE UPDATE ON ledger_capital
      FOR EACH ROW EXECUTE FUNCTION ledger_void_only();

    CREATE INDEX ledger_invoices_customer ON ledger_invoices (organization_id, customer_id);
    CREATE INDEX ledger_payments_invoice ON ledger_payments (organization_id, invoice_id);
    CREATE INDEX ledger_expenses_spent ON ledger_expenses (organization_id, spent_on);
    """)


def downgrade():
    # Refuse to drop a company's books; RLS would hide other tenants' rows from the check.
    op.execute("".join(f"ALTER TABLE {t} NO FORCE ROW LEVEL SECURITY;\n" for t in TABLES) + """
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM ledger_plans) OR EXISTS (SELECT 1 FROM ledger_customers)
         OR EXISTS (SELECT 1 FROM ledger_expenses) OR EXISTS (SELECT 1 FROM ledger_capital) THEN
        RAISE EXCEPTION 'ledger data would be lost';
      END IF;
    END $$;
    """ + "".join(f"DROP TABLE {t};\n" for t in TABLES) + """
    DROP FUNCTION ledger_payment_fits();
    DROP FUNCTION ledger_invoice_transition();
    DROP FUNCTION ledger_subscription_end_once();
    DROP FUNCTION ledger_void_only();
    """)

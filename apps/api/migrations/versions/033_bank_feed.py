"""ONE-051: money arriving in ONE's bank account (SePay/Casso webhooks), matched to ONE's own invoices.

A row is written once per (provider, provider transaction id) when a signed webhook arrives; the
transfer facts (amount, time, content) can never change afterwards (no UPDATE grant on them, no
DELETE). Only status columns move, along the transitions in bank_transaction_transition(). A row is
"matched"/"assigned" only together with the ledger payment it produced, so the same money is
never recorded twice.
"""
from alembic import op

revision = "033_bank_feed"
down_revision = "032_content_plan"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    CREATE TABLE bank_transactions (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      provider text NOT NULL CHECK (provider IN ('sepay', 'casso')),
      provider_txn_id varchar(20) NOT NULL CHECK (provider_txn_id ~ '^[0-9]{{1,20}}$'),
      amount_minor bigint NOT NULL CHECK (amount_minor BETWEEN 1 AND 1000000000000),
      occurred_on date NOT NULL,
      -- Transfer content as the bank shows it (the invoice number is read from it); last 4 digits of
      -- the receiving account only.
      content varchar(500) NOT NULL DEFAULT '',
      account_tail varchar(4) NOT NULL DEFAULT '' CHECK (account_tail ~ '^[0-9]{{0,4}}$'),
      status text NOT NULL DEFAULT 'received'
        CHECK (status IN ('received', 'matched', 'unmatched', 'rejected', 'assigned', 'ignored')),
      reason varchar(40) CHECK (reason IS NULL OR reason ~ '^[a-z_]{{1,40}}$'),
      note varchar(300),
      invoice_id uuid, payment_id uuid,
      confirm_attempts integer NOT NULL DEFAULT 0 CHECK (confirm_attempts BETWEEN 0 AND 1000),
      next_attempt_at timestamptz NOT NULL DEFAULT now(),
      confirmed_at timestamptz,
      resolved_at timestamptz, resolved_by uuid,
      received_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, id),
      UNIQUE (organization_id, provider, provider_txn_id),
      FOREIGN KEY (organization_id, invoice_id) REFERENCES ledger_invoices(organization_id, id),
      FOREIGN KEY (organization_id, payment_id) REFERENCES ledger_payments(organization_id, id),
      FOREIGN KEY (organization_id, resolved_by) REFERENCES memberships(organization_id, user_id),
      CHECK ((status IN ('matched', 'assigned')) = (payment_id IS NOT NULL)),
      CHECK (status <> 'matched' OR confirmed_at IS NOT NULL),
      CHECK ((status IN ('assigned', 'ignored')) = (resolved_at IS NOT NULL AND resolved_by IS NOT NULL)),
      CHECK (status <> 'ignored' OR length(btrim(coalesce(note, ''))) > 0)
    );
    CREATE INDEX bank_transactions_pending ON bank_transactions (organization_id, next_attempt_at)
      WHERE status = 'received';
    CREATE UNIQUE INDEX bank_transactions_one_payment ON bank_transactions (organization_id, payment_id)
      WHERE payment_id IS NOT NULL;
    ALTER TABLE bank_transactions ENABLE ROW LEVEL SECURITY;
    ALTER TABLE bank_transactions FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON bank_transactions USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER bank_transactions_no_delete BEFORE DELETE ON bank_transactions
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER bank_transactions_no_truncate BEFORE TRUNCATE ON bank_transactions
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    REVOKE ALL ON bank_transactions FROM PUBLIC, one_app;
    GRANT SELECT ON bank_transactions TO one_app;
    -- No status column: a new transaction always waits for confirmation.
    GRANT INSERT (id, organization_id, provider, provider_txn_id, amount_minor, occurred_on, content, account_tail)
      ON bank_transactions TO one_app;
    GRANT UPDATE (status, reason, note, invoice_id, payment_id, confirm_attempts, next_attempt_at, confirmed_at,
      resolved_at, resolved_by) ON bank_transactions TO one_app;

    -- received -> received (retry), matched, unmatched, rejected; unmatched -> assigned, ignored;
    -- matched/assigned -> assigned again only after the owner voided the payment it produced.
    CREATE FUNCTION bank_transaction_transition() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE old_payment text;
    BEGIN
      IF OLD.status = 'received' AND NEW.status IN ('received', 'matched', 'unmatched', 'rejected')
         AND NEW.resolved_at IS NULL THEN
        RETURN NEW;
      END IF;
      IF OLD.status = 'unmatched' AND NEW.status IN ('assigned', 'ignored')
         AND NEW.confirmed_at IS NOT DISTINCT FROM OLD.confirmed_at AND NEW.confirm_attempts = OLD.confirm_attempts THEN
        RETURN NEW;
      END IF;
      IF OLD.status IN ('matched', 'assigned') AND NEW.status = 'assigned' AND NEW.payment_id <> OLD.payment_id
         AND NEW.confirmed_at IS NOT DISTINCT FROM OLD.confirmed_at THEN
        SELECT status INTO old_payment FROM ledger_payments
          WHERE organization_id = OLD.organization_id AND id = OLD.payment_id;
        IF old_payment = 'void' THEN
          RETURN NEW;
        END IF;
      END IF;
      RAISE EXCEPTION 'invalid bank transaction status change' USING ERRCODE = '42501';
    END $$;
    CREATE TRIGGER bank_transactions_transition BEFORE UPDATE ON bank_transactions
      FOR EACH ROW EXECUTE FUNCTION bank_transaction_transition();

    -- The payment a transaction points at must be for the same amount and come from the same
    -- invoice the transaction names.
    CREATE FUNCTION bank_transaction_payment_fits() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE pay record;
    BEGIN
      IF NEW.payment_id IS NULL OR NEW.payment_id IS NOT DISTINCT FROM OLD.payment_id THEN
        RETURN NEW;
      END IF;
      SELECT invoice_id, amount_minor, status, method INTO pay FROM ledger_payments
        WHERE organization_id = NEW.organization_id AND id = NEW.payment_id;
      IF pay.status IS DISTINCT FROM 'recorded' OR pay.method <> 'bank' OR pay.amount_minor <> NEW.amount_minor
         OR pay.invoice_id IS DISTINCT FROM NEW.invoice_id THEN
        RAISE EXCEPTION 'payment does not match the bank transaction' USING ERRCODE = '23514';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER bank_transactions_payment_fits BEFORE UPDATE ON bank_transactions
      FOR EACH ROW EXECUTE FUNCTION bank_transaction_payment_fits();
    """)


def downgrade():
    # Refuse to drop received money; RLS would hide other tenants' rows from the check.
    op.execute("""
    ALTER TABLE bank_transactions NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM bank_transactions) THEN
        RAISE EXCEPTION 'bank transactions would be lost';
      END IF;
    END $$;
    DROP TABLE bank_transactions;
    DROP FUNCTION bank_transaction_payment_fits();
    DROP FUNCTION bank_transaction_transition();
    """)

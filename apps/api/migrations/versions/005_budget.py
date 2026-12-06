"""Budget accounts, append-only usage ledger, and reservation snapshots."""
from alembic import op

revision = "005_budget"
down_revision = "004_audit_approvals"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE agents ADD COLUMN business_unit_id uuid;
    ALTER TABLE agents ADD CONSTRAINT agents_unit_fk FOREIGN KEY (organization_id, business_unit_id)
      REFERENCES business_units(organization_id,id);
    CREATE TABLE budget_accounts (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      scope text NOT NULL CHECK (scope IN ('org','business_unit','agent')),
      scope_id uuid NOT NULL, period text NOT NULL CHECK (period IN ('day','month')),
      period_start date NOT NULL, currency char(3) NOT NULL DEFAULT 'VND' CHECK (currency='VND'),
      limit_minor bigint NOT NULL CHECK (limit_minor >= 0),
      reserved_minor bigint NOT NULL DEFAULT 0 CHECK (reserved_minor >= 0),
      spent_minor bigint NOT NULL DEFAULT 0 CHECK (spent_minor >= 0), overrun_at timestamptz,
      created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id,id), UNIQUE (organization_id,scope,scope_id,period,period_start),
      CHECK (period='day' OR extract(day from period_start)=1)
    );
    CREATE TABLE usage_ledger (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      task_run_id uuid NOT NULL, call_id uuid NOT NULL, provider text NOT NULL, model text NOT NULL,
      kind text NOT NULL CHECK (kind IN ('reserve','actual','release')),
      amount_minor bigint NOT NULL CHECK (amount_minor >= 0), currency char(3) NOT NULL DEFAULT 'VND' CHECK (currency='VND'),
      tokens_in bigint CHECK (tokens_in >= 0), tokens_out bigint CHECK (tokens_out >= 0),
      created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id,id), UNIQUE (organization_id,call_id,kind),
      FOREIGN KEY (organization_id,task_run_id) REFERENCES task_runs(organization_id,id)
    );
    CREATE TABLE budget_reservations (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      call_id uuid NOT NULL, budget_account_id uuid NOT NULL, amount_minor bigint NOT NULL CHECK (amount_minor >= 0),
      reserve_kind text GENERATED ALWAYS AS ('reserve'::text) STORED,
      created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id,id), UNIQUE (organization_id,call_id,budget_account_id),
      FOREIGN KEY (organization_id,budget_account_id) REFERENCES budget_accounts(organization_id,id),
      FOREIGN KEY (organization_id,call_id,reserve_kind) REFERENCES usage_ledger(organization_id,call_id,kind)
    );
    CREATE FUNCTION budget_scope_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF (NEW.scope='org' AND NEW.scope_id <> NEW.organization_id)
         OR (NEW.scope='business_unit' AND NOT EXISTS (SELECT 1 FROM business_units WHERE organization_id=NEW.organization_id AND id=NEW.scope_id))
         OR (NEW.scope='agent' AND NOT EXISTS (SELECT 1 FROM agents WHERE organization_id=NEW.organization_id AND id=NEW.scope_id)) THEN
        RAISE EXCEPTION 'invalid budget scope' USING ERRCODE='23503';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER budget_scope BEFORE INSERT ON budget_accounts
      FOR EACH ROW EXECUTE FUNCTION budget_scope_guard();
    CREATE FUNCTION budget_account_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF (NEW.id,NEW.organization_id,NEW.scope,NEW.scope_id,NEW.period,NEW.period_start)
         IS DISTINCT FROM (OLD.id,OLD.organization_id,OLD.scope,OLD.scope_id,OLD.period,OLD.period_start) THEN
        RAISE EXCEPTION 'budget identity is immutable' USING ERRCODE='42501';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER budget_account_identity BEFORE UPDATE ON budget_accounts
      FOR EACH ROW EXECUTE FUNCTION budget_account_guard();
    CREATE FUNCTION budget_spent_nondecreasing() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF NEW.spent_minor < OLD.spent_minor THEN
        RAISE EXCEPTION 'budget spent cannot decrease' USING ERRCODE='23514';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER budget_spent_nondecreasing BEFORE UPDATE OF spent_minor ON budget_accounts
      FOR EACH ROW EXECUTE FUNCTION budget_spent_nondecreasing();
    CREATE TRIGGER ledger_immutable BEFORE UPDATE OR DELETE ON usage_ledger
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER ledger_no_truncate BEFORE TRUNCATE ON usage_ledger
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER reservations_immutable BEFORE UPDATE OR DELETE ON budget_reservations
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER reservations_no_truncate BEFORE TRUNCATE ON budget_reservations
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    REVOKE ALL ON budget_accounts,usage_ledger,budget_reservations FROM PUBLIC,one_app;
    GRANT SELECT, INSERT, UPDATE ON budget_accounts TO one_app;
    GRANT SELECT, INSERT ON usage_ledger,budget_reservations TO one_app;
    """)
    for table in ("budget_accounts", "usage_ledger", "budget_reservations"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        predicate = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
        op.execute(f"CREATE POLICY tenant_isolation ON {table} USING ({predicate}) WITH CHECK ({predicate})")


def downgrade():
    op.execute("""
    DROP TABLE budget_reservations,usage_ledger,budget_accounts;
    DROP FUNCTION IF EXISTS budget_account_guard(),budget_scope_guard(),budget_spent_nondecreasing();
    ALTER TABLE agents DROP CONSTRAINT agents_unit_fk;
    ALTER TABLE agents DROP COLUMN business_unit_id;
    """)

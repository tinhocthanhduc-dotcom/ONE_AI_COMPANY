"""ONE-079 (ADR-0007 D4, C02): monthly goals set by the owner and the KPI targets of each department.

- goals: what the owner wants this month for the whole company (revenue, gross profit, ceiling on overdue debt).
  One row per organization, month and goal key; the owner may change it (version +1, audited). Never deleted.
- kpi_targets: the target of one KPI (`kpis.py`) for one month. `formula` rows are written by the CEO split
  (code, from the goals and the three previous months); `owner` rows are set by hand and a later split never
  overwrites them. Never deleted.
Months are the first day of the month in the business profile's timezone.
"""
from alembic import op

revision = "046_goals"
down_revision = "045_cases"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    CREATE FUNCTION versioned_row() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF NEW.version <> OLD.version + 1 THEN
        RAISE EXCEPTION 'version must increase by one' USING ERRCODE = '42501';
      END IF;
      RETURN NEW;
    END $$;

    CREATE TABLE goals (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      month date NOT NULL CHECK (extract(day FROM month) = 1),
      goal_key varchar(40) NOT NULL CHECK (goal_key IN ('revenue', 'gross_profit', 'overdue_debt_max')),
      target_minor bigint NOT NULL CHECK (target_minor BETWEEN 0 AND 1000000000000000),
      note varchar(300) NOT NULL DEFAULT '',
      set_by uuid NOT NULL, set_at timestamptz NOT NULL DEFAULT now(),
      version integer NOT NULL DEFAULT 1,
      UNIQUE (organization_id, month, goal_key),
      FOREIGN KEY (organization_id, set_by) REFERENCES memberships(organization_id, user_id)
    );
    ALTER TABLE goals ENABLE ROW LEVEL SECURITY;
    ALTER TABLE goals FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON goals USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER goals_no_delete BEFORE DELETE ON goals FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER goals_no_truncate BEFORE TRUNCATE ON goals FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER goals_version BEFORE UPDATE ON goals FOR EACH ROW EXECUTE FUNCTION versioned_row();
    REVOKE ALL ON goals FROM PUBLIC, one_app;
    GRANT SELECT ON goals TO one_app;
    GRANT INSERT (id, organization_id, month, goal_key, target_minor, note, set_by) ON goals TO one_app;
    GRANT UPDATE (target_minor, note, set_by, set_at, version) ON goals TO one_app;

    CREATE TABLE kpi_targets (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      month date NOT NULL CHECK (extract(day FROM month) = 1),
      department varchar(30) NOT NULL CHECK (department ~ '^[a-z][a-z_]*$'),
      kpi_key varchar(60) NOT NULL CHECK (kpi_key ~ '^[a-z][a-z_]*\\.[a-z][a-z0-9_]*$'),
      target bigint NOT NULL CHECK (target BETWEEN 0 AND 1000000000000000),
      source text NOT NULL CHECK (source IN ('formula', 'owner')),
      basis jsonb NOT NULL DEFAULT '{{}}'::jsonb CHECK (jsonb_typeof(basis) = 'object' AND pg_column_size(basis) <= 4096),
      set_by uuid NOT NULL, updated_at timestamptz NOT NULL DEFAULT now(),
      version integer NOT NULL DEFAULT 1,
      UNIQUE (organization_id, month, kpi_key),
      FOREIGN KEY (organization_id, set_by) REFERENCES memberships(organization_id, user_id)
    );
    ALTER TABLE kpi_targets ENABLE ROW LEVEL SECURITY;
    ALTER TABLE kpi_targets FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON kpi_targets USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER kpi_targets_no_delete BEFORE DELETE ON kpi_targets FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER kpi_targets_no_truncate BEFORE TRUNCATE ON kpi_targets
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER kpi_targets_version BEFORE UPDATE ON kpi_targets FOR EACH ROW EXECUTE FUNCTION versioned_row();
    REVOKE ALL ON kpi_targets FROM PUBLIC, one_app;
    GRANT SELECT ON kpi_targets TO one_app;
    GRANT INSERT (id, organization_id, month, department, kpi_key, target, source, basis, set_by) ON kpi_targets TO one_app;
    GRANT UPDATE (target, source, basis, set_by, updated_at, version) ON kpi_targets TO one_app;
    """)


def downgrade():
    op.execute("""
    ALTER TABLE goals NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE kpi_targets NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM goals) OR EXISTS (SELECT 1 FROM kpi_targets) THEN
        RAISE EXCEPTION 'goals would be lost';
      END IF;
    END $$;
    DROP TABLE kpi_targets;
    DROP TABLE goals;
    DROP FUNCTION versioned_row();
    """)

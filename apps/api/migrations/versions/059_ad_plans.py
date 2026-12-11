"""ONE-102: Google Ads plans the owner approves, then runs by hand; weekly spend; cost per new customer (§82).

- `ad_plans`: a campaign ONE drafted (keywords, area, daily budget, days, ad texts, landing page) and the organization
  edited. Only the owner approves or rejects it; the approved cap (daily budget × days) is written once with the
  decision. Once decided, the plan's contents are frozen (a change is a new plan). Status: draft -> approved |
  rejected; approved -> running -> stopped (or approved -> stopped). ONE never calls Google: the person creates the
  campaign in Google Ads from the approved plan.
- `ad_spend`: spend, clicks and impressions per plan and week (Monday), typed in from Google Ads; one row per week,
  correctable (version).
"""
from alembic import op

revision = "059_ad_plans"
down_revision = "058_review_asks"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    CREATE TABLE ad_plans (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      channel varchar(20) NOT NULL DEFAULT 'google_ads' CHECK (channel = 'google_ads'),
      name varchar(100) NOT NULL CHECK (btrim(name) <> ''),
      keywords jsonb NOT NULL CHECK (jsonb_typeof(keywords) = 'array' AND jsonb_array_length(keywords) BETWEEN 1 AND 30),
      area varchar(100) NOT NULL DEFAULT '',
      daily_budget_minor bigint NOT NULL CHECK (daily_budget_minor > 0 AND daily_budget_minor <= 100000000),
      days integer NOT NULL CHECK (days BETWEEN 1 AND 90),
      headlines jsonb NOT NULL CHECK (jsonb_typeof(headlines) = 'array' AND jsonb_array_length(headlines) BETWEEN 3 AND 15),
      descriptions jsonb NOT NULL
        CHECK (jsonb_typeof(descriptions) = 'array' AND jsonb_array_length(descriptions) BETWEEN 2 AND 4),
      landing_url varchar(300) NOT NULL CHECK (landing_url ~ '^https://'),
      status varchar(20) NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'approved', 'rejected', 'running', 'stopped')),
      decided_by uuid, decided_at timestamptz, decision_note varchar(300) NOT NULL DEFAULT '',
      approved_cap_minor bigint,
      started_on date, stopped_on date,
      created_by uuid NOT NULL, updated_by uuid,
      created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
      version integer NOT NULL DEFAULT 1,
      UNIQUE (organization_id, id),
      CHECK ((status = 'draft') = (decided_at IS NULL)),
      CHECK ((status = 'draft') = (decided_by IS NULL)),
      CHECK ((status IN ('approved', 'running', 'stopped')) = (approved_cap_minor IS NOT NULL)),
      CHECK (approved_cap_minor IS NULL OR approved_cap_minor = daily_budget_minor * days),
      CHECK (status <> 'running' OR started_on IS NOT NULL),
      CHECK ((status = 'stopped') = (stopped_on IS NOT NULL)),
      FOREIGN KEY (organization_id, created_by) REFERENCES memberships(organization_id, user_id),
      FOREIGN KEY (organization_id, updated_by) REFERENCES memberships(organization_id, user_id),
      FOREIGN KEY (organization_id, decided_by) REFERENCES memberships(organization_id, user_id)
    );
    CREATE INDEX ad_plans_status ON ad_plans (organization_id, status, created_at DESC);
    ALTER TABLE ad_plans ENABLE ROW LEVEL SECURITY;
    ALTER TABLE ad_plans FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON ad_plans USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER ad_plans_no_delete BEFORE DELETE ON ad_plans FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER ad_plans_no_truncate BEFORE TRUNCATE ON ad_plans FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER ad_plans_version BEFORE UPDATE ON ad_plans FOR EACH ROW EXECUTE FUNCTION versioned_row();
    REVOKE ALL ON ad_plans FROM PUBLIC, one_app;
    GRANT SELECT ON ad_plans TO one_app;
    GRANT INSERT (id, organization_id, name, keywords, area, daily_budget_minor, days, headlines, descriptions,
      landing_url, created_by) ON ad_plans TO one_app;
    GRANT UPDATE (status, decided_by, decided_at, decision_note, approved_cap_minor, started_on, stopped_on, updated_by,
      updated_at, version) ON ad_plans TO one_app;

    CREATE FUNCTION ad_plan_transition() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
    BEGIN
      IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
          (OLD.status = 'draft' AND NEW.status IN ('approved', 'rejected'))
          OR (OLD.status = 'approved' AND NEW.status IN ('running', 'stopped'))
          OR (OLD.status = 'running' AND NEW.status = 'stopped')) THEN
        RAISE EXCEPTION 'ad plan status cannot go from % to %', OLD.status, NEW.status USING ERRCODE = '42501';
      END IF;
      IF OLD.status <> 'draft' AND (NEW.decided_by, NEW.decided_at, NEW.decision_note, NEW.approved_cap_minor)
          IS DISTINCT FROM (OLD.decided_by, OLD.decided_at, OLD.decision_note, OLD.approved_cap_minor) THEN
        RAISE EXCEPTION 'ad plan decision is final' USING ERRCODE = '42501';
      END IF;
      IF OLD.started_on IS NOT NULL AND NEW.started_on IS DISTINCT FROM OLD.started_on THEN
        RAISE EXCEPTION 'ad plan start is final' USING ERRCODE = '42501';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER ad_plans_transition BEFORE UPDATE ON ad_plans FOR EACH ROW EXECUTE FUNCTION ad_plan_transition();

    CREATE TABLE ad_spend (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      plan_id uuid NOT NULL,
      week_start date NOT NULL CHECK (extract(isodow FROM week_start) = 1),
      spend_minor bigint NOT NULL CHECK (spend_minor >= 0 AND spend_minor <= 10000000000),
      clicks integer NOT NULL DEFAULT 0 CHECK (clicks >= 0),
      impressions integer NOT NULL DEFAULT 0 CHECK (impressions >= 0),
      created_by uuid NOT NULL, updated_by uuid,
      created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
      version integer NOT NULL DEFAULT 1,
      UNIQUE (organization_id, plan_id, week_start),
      FOREIGN KEY (organization_id, plan_id) REFERENCES ad_plans(organization_id, id),
      FOREIGN KEY (organization_id, created_by) REFERENCES memberships(organization_id, user_id),
      FOREIGN KEY (organization_id, updated_by) REFERENCES memberships(organization_id, user_id)
    );
    ALTER TABLE ad_spend ENABLE ROW LEVEL SECURITY;
    ALTER TABLE ad_spend FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON ad_spend USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER ad_spend_no_delete BEFORE DELETE ON ad_spend FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER ad_spend_no_truncate BEFORE TRUNCATE ON ad_spend FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER ad_spend_version BEFORE UPDATE ON ad_spend FOR EACH ROW EXECUTE FUNCTION versioned_row();
    REVOKE ALL ON ad_spend FROM PUBLIC, one_app;
    GRANT SELECT ON ad_spend TO one_app;
    GRANT INSERT (id, organization_id, plan_id, week_start, spend_minor, clicks, impressions, created_by)
      ON ad_spend TO one_app;
    GRANT UPDATE (spend_minor, clicks, impressions, updated_by, updated_at, version) ON ad_spend TO one_app;
    """)


def downgrade():
    op.execute("""
    ALTER TABLE ad_plans NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE ad_spend NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM ad_plans) THEN
        RAISE EXCEPTION 'ad plans would be lost';
      END IF;
    END $$;
    DROP TABLE ad_spend;
    DROP TABLE ad_plans;
    DROP FUNCTION ad_plan_transition();
    """)

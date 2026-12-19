"""ONE-181: what became of the work ONE handed an app (DATA-CONTRACT §116).

The loop (Founder 19/12/2026): ONE hands work to an app, the app does it and reports back, ONE analyses the result
and hands out the next work. Until now a brief ended at "accepted": nothing compared what came back with its goals.

- `app_briefs.app_state`: where the app's own record stands (planning, running, paused, ended, reviewed), as the app
  reports it; `app_state_at` when it last changed.
- `app_briefs.outcome`: ONE's verdict, set once by code when the brief is over: met, partly, missed (against
  goal_inquiries / goal_orders), no_goal (the brief had no goal), not_taken (sent, never accepted by the app).
  `outcome_metrics` keeps the figures the verdict was made from. A verdict is final.
- brief_review_due_organizations(before): active organizations with a sent or accepted brief that has no verdict yet
  and may be over (the app reported ended/reviewed, or the due day is before `before`), for the worker's pass. It runs
  as one_owner, which reads app_briefs through the discovery policy (SELECT only, as for cases and daily briefs).
"""
from alembic import op

revision = "106_brief_outcome"
down_revision = "105_platform_org_delete"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE app_briefs
      ADD COLUMN app_state varchar(20) CHECK (app_state IN ('planning', 'running', 'paused', 'ended', 'reviewed')),
      ADD COLUMN app_state_at timestamptz,
      ADD COLUMN outcome varchar(20) CHECK (outcome IN ('met', 'partly', 'missed', 'no_goal', 'not_taken')),
      ADD COLUMN outcome_at timestamptz,
      ADD COLUMN outcome_metrics jsonb CHECK (outcome_metrics IS NULL OR jsonb_typeof(outcome_metrics) = 'object'),
      ADD CONSTRAINT app_briefs_state_at CHECK ((app_state IS NULL) = (app_state_at IS NULL)),
      ADD CONSTRAINT app_briefs_outcome_at CHECK ((outcome IS NULL) = (outcome_at IS NULL)),
      ADD CONSTRAINT app_briefs_outcome_status CHECK (outcome IS NULL OR status IN ('sent', 'accepted'));
    GRANT UPDATE (app_state, app_state_at, outcome, outcome_at, outcome_metrics) ON app_briefs TO one_app;

    CREATE FUNCTION app_brief_outcome_final() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
    BEGIN
      IF OLD.outcome IS NOT NULL AND (NEW.outcome IS DISTINCT FROM OLD.outcome
          OR NEW.outcome_at IS DISTINCT FROM OLD.outcome_at
          OR NEW.outcome_metrics IS DISTINCT FROM OLD.outcome_metrics) THEN
        RAISE EXCEPTION 'a brief verdict is final' USING ERRCODE = '42501';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER app_briefs_outcome_final BEFORE UPDATE ON app_briefs FOR EACH ROW
      EXECUTE FUNCTION app_brief_outcome_final();
    CREATE INDEX app_briefs_open_verdict ON app_briefs (organization_id, due_on)
      WHERE outcome IS NULL AND status IN ('sent', 'accepted');

    CREATE POLICY brief_review_discovery ON app_briefs FOR SELECT TO one_owner USING (true);
    CREATE FUNCTION brief_review_due_organizations(before date) RETURNS TABLE(organization_id uuid)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT o.id FROM public.organizations o
      WHERE o.status = 'active' AND o.deleted_at IS NULL
        AND EXISTS (SELECT 1 FROM public.app_briefs b WHERE b.organization_id = o.id AND b.outcome IS NULL
          AND b.status IN ('sent', 'accepted')
          AND (b.due_on < before OR b.app_state IN ('ended', 'reviewed')))
    $$;
    REVOKE ALL ON FUNCTION brief_review_due_organizations(date) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION brief_review_due_organizations(date) TO one_app;
    """)


def downgrade():
    op.execute("""
    ALTER TABLE app_briefs NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM app_briefs WHERE app_state IS NOT NULL OR outcome IS NOT NULL) THEN
        RAISE EXCEPTION 'brief states or verdicts would be lost';
      END IF;
    END $$;
    ALTER TABLE app_briefs FORCE ROW LEVEL SECURITY;
    DROP FUNCTION brief_review_due_organizations(date);
    DROP POLICY brief_review_discovery ON app_briefs;
    DROP INDEX app_briefs_open_verdict;
    DROP TRIGGER app_briefs_outcome_final ON app_briefs;
    DROP FUNCTION app_brief_outcome_final();
    REVOKE UPDATE (app_state, app_state_at, outcome, outcome_at, outcome_metrics) ON app_briefs FROM one_app;
    ALTER TABLE app_briefs DROP COLUMN outcome_metrics, DROP COLUMN outcome_at, DROP COLUMN outcome,
      DROP COLUMN app_state_at, DROP COLUMN app_state;
    """)

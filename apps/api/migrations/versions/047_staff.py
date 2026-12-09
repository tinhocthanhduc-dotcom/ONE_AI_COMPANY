"""ONE-080 (ADR-0007 D7, C03 PR1): human staff in the operating model.

- staff_profiles: the department, skills and capacity (most open cases at once) of a member, so cases can be
  given to the right person by department and load. One row per member; never deleted (a member who leaves is
  suspended on the membership, which already removes them from assignment).
- case_events: new kinds accept / start / decline for a staff member's own case; `due_at`, the step deadline
  in force when the event was written, and `amount_minor`, money the person says they collected on that step
  (on-time and collected figures for staff KPIs, owner only).
"""
from alembic import op

revision = "047_staff"
down_revision = "046_goals"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
OLD_KINDS = "'created', 'step', 'note', 'assign', 'reminder', 'escalate', 'exception', 'closed', 'cancelled', 'check'"


def upgrade():
    op.execute(f"""
    CREATE TABLE staff_profiles (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      user_id uuid NOT NULL,
      department varchar(30) NOT NULL CHECK (department ~ '^[a-z][a-z_]*$'),
      skills varchar(40)[] NOT NULL DEFAULT '{{}}' CHECK (cardinality(skills) <= 10),
      capacity smallint NOT NULL DEFAULT 10 CHECK (capacity BETWEEN 1 AND 100),
      updated_by uuid NOT NULL, updated_at timestamptz NOT NULL DEFAULT now(),
      version integer NOT NULL DEFAULT 1,
      UNIQUE (organization_id, user_id),
      FOREIGN KEY (organization_id, user_id) REFERENCES memberships(organization_id, user_id),
      FOREIGN KEY (organization_id, updated_by) REFERENCES memberships(organization_id, user_id)
    );
    ALTER TABLE staff_profiles ENABLE ROW LEVEL SECURITY;
    ALTER TABLE staff_profiles FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON staff_profiles USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER staff_profiles_no_delete BEFORE DELETE ON staff_profiles FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER staff_profiles_no_truncate BEFORE TRUNCATE ON staff_profiles
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER staff_profiles_version BEFORE UPDATE ON staff_profiles FOR EACH ROW EXECUTE FUNCTION versioned_row();
    REVOKE ALL ON staff_profiles FROM PUBLIC, one_app;
    GRANT SELECT ON staff_profiles TO one_app;
    GRANT INSERT (id, organization_id, user_id, department, skills, capacity, updated_by) ON staff_profiles TO one_app;
    GRANT UPDATE (department, skills, capacity, updated_by, updated_at, version) ON staff_profiles TO one_app;

    ALTER TABLE case_events DROP CONSTRAINT case_events_kind_check;
    ALTER TABLE case_events ADD CONSTRAINT case_events_kind_check
      CHECK (kind IN ({OLD_KINDS}, 'accept', 'start', 'decline'));
    ALTER TABLE case_events ADD COLUMN due_at timestamptz;
    ALTER TABLE case_events ADD COLUMN amount_minor bigint CHECK (amount_minor BETWEEN 0 AND 1000000000000000);
    CREATE INDEX case_events_actor ON case_events (organization_id, actor_id, created_at) WHERE actor_type = 'user';
    """)


def downgrade():
    op.execute(f"""
    ALTER TABLE staff_profiles NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE case_events NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM staff_profiles) OR EXISTS (SELECT 1 FROM case_events WHERE kind IN ('accept', 'start', 'decline')) THEN
        RAISE EXCEPTION 'staff data would be lost';
      END IF;
    END $$;
    ALTER TABLE case_events FORCE ROW LEVEL SECURITY;
    DROP INDEX case_events_actor;
    ALTER TABLE case_events DROP COLUMN amount_minor;
    ALTER TABLE case_events DROP COLUMN due_at;
    ALTER TABLE case_events DROP CONSTRAINT case_events_kind_check;
    ALTER TABLE case_events ADD CONSTRAINT case_events_kind_check CHECK (kind IN ({OLD_KINDS}));
    DROP TABLE staff_profiles;
    """)

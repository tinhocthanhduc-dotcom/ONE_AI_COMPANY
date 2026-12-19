"""ONE-186 (CC2): the owner's requests to departments (DATA-CONTRACT §120).

Founder 19/12/2026 ("CC1 ngay, CC2 sau L2"): the owner states a goal, the expected result and a deadline; the request is
split into Việc for departments (one manual case each: the department does it, the owner accepts it), its progress is
the share of its Việc done, and the owner accepts the whole request or sends it back for another round.

- owner_requests: one row per request. Only status, rounds and the decision change (column grants); never deleted by
  the app (a platform reset or purge empties it, like every business table).
- request_items: which case belongs to which request and round. Append-only.
"""
import migration_sql
from alembic import op

revision = "109_owner_requests"
down_revision = "108_auto_plan_topup"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    CREATE TABLE owner_requests (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      title varchar(200) NOT NULL CHECK (length(btrim(title)) > 0),
      result varchar(2000) NOT NULL DEFAULT '',
      due_on date NOT NULL,
      status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'accepted', 'cancelled')),
      rounds smallint NOT NULL DEFAULT 1 CHECK (rounds BETWEEN 1 AND 20),
      decision_note varchar(1000) NOT NULL DEFAULT '',
      created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
      updated_at timestamptz NOT NULL DEFAULT now(),
      decided_by uuid, decided_at timestamptz,
      version integer NOT NULL DEFAULT 1,
      UNIQUE (organization_id, id),
      FOREIGN KEY (organization_id, created_by) REFERENCES memberships(organization_id, user_id),
      FOREIGN KEY (organization_id, decided_by) REFERENCES memberships(organization_id, user_id),
      CHECK ((status = 'open') = (decided_at IS NULL))
    );
    CREATE INDEX owner_requests_list ON owner_requests (organization_id, status, due_on);
    ALTER TABLE owner_requests ENABLE ROW LEVEL SECURITY;
    ALTER TABLE owner_requests FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON owner_requests USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER owner_requests_no_delete BEFORE DELETE ON owner_requests FOR EACH ROW
      EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER owner_requests_no_truncate BEFORE TRUNCATE ON owner_requests
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    CREATE FUNCTION owner_request_final() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF OLD.status <> 'open' THEN
        RAISE EXCEPTION 'decided requests are final' USING ERRCODE = '42501';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER owner_requests_final BEFORE UPDATE ON owner_requests FOR EACH ROW
      EXECUTE FUNCTION owner_request_final();
    REVOKE ALL ON owner_requests FROM PUBLIC, one_app;
    GRANT SELECT ON owner_requests TO one_app;
    GRANT INSERT (id, organization_id, title, result, due_on, created_by) ON owner_requests TO one_app;
    GRANT UPDATE (status, rounds, decision_note, decided_by, decided_at, updated_at, version) ON owner_requests TO one_app;

    CREATE TABLE request_items (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      request_id uuid NOT NULL, case_id uuid NOT NULL,
      round smallint NOT NULL CHECK (round BETWEEN 1 AND 20),
      created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, case_id),
      FOREIGN KEY (organization_id, request_id) REFERENCES owner_requests(organization_id, id),
      FOREIGN KEY (organization_id, case_id) REFERENCES cases(organization_id, id)
    );
    CREATE INDEX request_items_request ON request_items (organization_id, request_id);
    ALTER TABLE request_items ENABLE ROW LEVEL SECURITY;
    ALTER TABLE request_items FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON request_items USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER request_items_no_change BEFORE UPDATE OR DELETE ON request_items FOR EACH ROW
      EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER request_items_no_truncate BEFORE TRUNCATE ON request_items
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    REVOKE ALL ON request_items FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON request_items TO one_app;
    """)
    migration_sql.change_reset_tables(op, add={"owner_requests", "request_items"})


def downgrade():
    migration_sql.change_reset_tables(op, drop={"owner_requests", "request_items"})
    op.execute("""
    ALTER TABLE owner_requests NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM owner_requests) THEN
        RAISE EXCEPTION 'owner requests would be lost';
      END IF;
    END $$;
    DROP TABLE request_items;
    DROP TABLE owner_requests;
    DROP FUNCTION owner_request_final();
    """)

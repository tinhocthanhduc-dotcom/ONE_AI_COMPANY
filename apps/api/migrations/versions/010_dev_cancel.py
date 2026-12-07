"""Owner/admin cancel request for a dev ticket; the dispatcher stops the runner."""
from alembic import op

revision = "010_dev_cancel"
down_revision = "009_dev_tickets"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE dev_tickets ADD COLUMN cancel_requested_at timestamptz;
    ALTER TABLE dev_tickets ADD COLUMN cancel_requested_by uuid;
    ALTER TABLE dev_tickets ADD CONSTRAINT dev_tickets_cancel_by_fk FOREIGN KEY (organization_id, cancel_requested_by)
      REFERENCES memberships(organization_id, user_id);
    ALTER TABLE dev_tickets ADD CONSTRAINT dev_tickets_cancel_pair
      CHECK ((cancel_requested_at IS NULL) = (cancel_requested_by IS NULL));
    CREATE FUNCTION check_dev_ticket_cancel() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      -- A cancel request is final: it can be set once and never cleared or rewritten.
      IF OLD.cancel_requested_at IS NOT NULL AND (NEW.cancel_requested_at, NEW.cancel_requested_by)
         IS DISTINCT FROM (OLD.cancel_requested_at, OLD.cancel_requested_by) THEN
        RAISE EXCEPTION 'cancel request is immutable' USING ERRCODE = '42501';
      END IF;
      IF NEW.cancel_requested_by IS NOT NULL AND OLD.cancel_requested_by IS NULL AND NOT EXISTS (
           SELECT 1 FROM memberships WHERE organization_id = NEW.organization_id AND user_id = NEW.cancel_requested_by
             AND role IN ('owner', 'admin') AND status = 'active' AND deleted_at IS NULL) THEN
        RAISE EXCEPTION 'only an active owner or admin may cancel' USING ERRCODE = '42501';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER dev_ticket_cancel BEFORE UPDATE OF cancel_requested_at, cancel_requested_by ON dev_tickets
      FOR EACH ROW EXECUTE FUNCTION check_dev_ticket_cancel();
    GRANT UPDATE (cancel_requested_at, cancel_requested_by) ON dev_tickets TO one_app;
    """)


def downgrade():
    op.execute("""
    ALTER TABLE dev_tickets NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM dev_tickets WHERE cancel_requested_at IS NOT NULL) THEN
        RAISE EXCEPTION 'dev ticket cancel requests would be lost';
      END IF;
    END $$;
    ALTER TABLE dev_tickets FORCE ROW LEVEL SECURITY;
    REVOKE UPDATE (cancel_requested_at, cancel_requested_by) ON dev_tickets FROM one_app;
    DROP TRIGGER dev_ticket_cancel ON dev_tickets;
    DROP FUNCTION check_dev_ticket_cancel();
    ALTER TABLE dev_tickets DROP COLUMN cancel_requested_by;
    ALTER TABLE dev_tickets DROP COLUMN cancel_requested_at;
    """)

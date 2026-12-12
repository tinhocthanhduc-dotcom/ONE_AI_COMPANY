"""ONE-146: the owner edits an AI-written message, or has AI write it again from today's data (Founder 12/12/2026,
card "Cả hai").

- `case_drafts.original_body`: the text the agent wrote, kept when the owner first edits it (to learn from later,
  ADR-0007 D6); NULL while unedited. `edited_by`, `edited_at`: who edited last.
- one_app may UPDATE body/original_body/edited_by/edited_at, but only while the draft is pending and without touching
  its decision or identity; deciding still happens once and leaves the text as it was (case_drafts_guard).
"""
from alembic import op

revision = "076_draft_edit"
down_revision = "075_agent_staff"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE case_drafts
      ADD COLUMN original_body text CHECK (original_body IS NULL OR length(original_body) BETWEEN 1 AND 1500),
      ADD COLUMN edited_by uuid,
      ADD COLUMN edited_at timestamptz,
      ADD CONSTRAINT case_drafts_edited CHECK ((edited_by IS NULL) = (edited_at IS NULL));
    GRANT UPDATE (body, original_body, edited_by, edited_at) ON case_drafts TO one_app;

    -- Pending drafts may change text only; a draft is decided once, with its text as it was.
    CREATE OR REPLACE FUNCTION case_drafts_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_OP = 'UPDATE' THEN
        IF OLD.status <> 'pending' THEN
          RAISE EXCEPTION 'case draft already decided';
        END IF;
        IF NEW.id <> OLD.id OR NEW.organization_id <> OLD.organization_id OR NEW.case_id <> OLD.case_id
            OR NEW.step_key <> OLD.step_key OR NEW.step_started_at <> OLD.step_started_at
            OR NEW.template_key <> OLD.template_key OR NEW.agent_id IS DISTINCT FROM OLD.agent_id
            OR NEW.created_at <> OLD.created_at THEN
          RAISE EXCEPTION 'case draft identity cannot change';
        END IF;
        IF NEW.status = 'pending' THEN
          IF NEW.decided_by IS NOT NULL OR NEW.decided_at IS NOT NULL THEN
            RAISE EXCEPTION 'pending case draft cannot carry a decision';
          END IF;
        ELSIF NEW.body <> OLD.body OR NEW.original_body IS DISTINCT FROM OLD.original_body
            OR NEW.edited_by IS DISTINCT FROM OLD.edited_by OR NEW.edited_at IS DISTINCT FROM OLD.edited_at THEN
          RAISE EXCEPTION 'case draft text cannot change when it is decided';
        END IF;
        RETURN NEW;
      END IF;
      IF OLD.status = 'pending' THEN
        RAISE EXCEPTION 'pending case draft cannot be deleted';
      END IF;
      RETURN OLD;
    END $$;
    """)


def downgrade():
    op.execute("""
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM case_drafts WHERE edited_at IS NOT NULL OR original_body IS NOT NULL) THEN
        RAISE EXCEPTION 'edited case drafts would be lost';
      END IF;
    END $$;
    CREATE OR REPLACE FUNCTION case_drafts_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_OP = 'UPDATE' THEN
        IF OLD.status <> 'pending' OR NEW.status = 'pending' THEN
          RAISE EXCEPTION 'case draft already decided';
        END IF;
        RETURN NEW;
      END IF;
      IF OLD.status = 'pending' THEN
        RAISE EXCEPTION 'pending case draft cannot be deleted';
      END IF;
      RETURN OLD;
    END $$;
    REVOKE UPDATE (body, original_body, edited_by, edited_at) ON case_drafts FROM one_app;
    ALTER TABLE case_drafts DROP CONSTRAINT case_drafts_edited, DROP COLUMN edited_at, DROP COLUMN edited_by,
      DROP COLUMN original_body;
    """)

"""ONE-148 (review #310 L1): `case_drafts.original_body` (the agent's text, kept for learning) is set once, from the
text the first edit replaces, and cannot be rewritten afterwards.
"""
from alembic import op

revision = "077_draft_original_guard"
down_revision = "076_draft_edit"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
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
        -- ONE-148: the agent's first text is written once, from the text it replaces, and never changes after.
        IF NEW.original_body IS DISTINCT FROM OLD.original_body
            AND NOT (OLD.original_body IS NULL AND NEW.original_body = OLD.body) THEN
          RAISE EXCEPTION 'case draft original text cannot change';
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

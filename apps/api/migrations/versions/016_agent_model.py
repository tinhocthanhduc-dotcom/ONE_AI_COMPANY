"""Per-agent model choice (ONE-025). Default 'fake' keeps every existing agent free."""
from alembic import op

revision = "016_agent_model"
down_revision = "015_agent_admin"
branch_labels = None
depends_on = None

# Keep in sync with model_catalog.MODEL_KEYS; changing the list is a reviewed migration.
MODEL_KEYS = ("fake", "anthropic:claude-haiku-5-5", "anthropic:claude-sonnet-5-5",
              "openai:gpt-6-luna", "openai:gpt-6.2-sol")


def upgrade():
    allowed = ", ".join(f"'{key}'" for key in MODEL_KEYS)
    op.execute(f"""
    ALTER TABLE agents ADD COLUMN model_key varchar(100) NOT NULL DEFAULT 'fake'
      CONSTRAINT agents_model_key_check CHECK (model_key IN ({allowed}));
    GRANT UPDATE (model_key) ON agents TO one_app;
    """)


def downgrade():
    # Refuse to silently switch agents back to the fake model: an owner chose a real one.
    # RLS would hide other tenants' rows from the check.
    op.execute("""
    ALTER TABLE agents NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM agents WHERE model_key <> 'fake') THEN
        RAISE EXCEPTION 'agents use real models; set them back to fake before downgrading';
      END IF;
    END $$;
    ALTER TABLE agents FORCE ROW LEVEL SECURITY;
    REVOKE UPDATE (model_key) ON agents FROM one_app;
    ALTER TABLE agents DROP COLUMN model_key;
    """)

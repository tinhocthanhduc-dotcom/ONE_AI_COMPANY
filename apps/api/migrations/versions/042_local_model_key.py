"""Allow the local OpenAI-compatible model as an agent model (ONE-060 PR1).

Keep in sync with model_catalog.MODEL_KEYS; changing the list is a reviewed migration.
"""
from alembic import op

revision = "042_local_model_key"
down_revision = "041_one_leads_privacy"
branch_labels = None
depends_on = None

BEFORE = ("fake", "anthropic:claude-haiku-5-5", "anthropic:claude-sonnet-5-5", "openai:gpt-6-luna", "openai:gpt-6.2-sol")
AFTER = (*BEFORE, "local:openai-compatible")


def _check(keys):
    allowed = ", ".join(f"'{key}'" for key in keys)
    return f"""ALTER TABLE agents DROP CONSTRAINT agents_model_key_check;
    ALTER TABLE agents ADD CONSTRAINT agents_model_key_check CHECK (model_key IN ({allowed}));"""


def upgrade():
    op.execute(_check(AFTER))


def downgrade():
    # Refuse to switch agents silently: an owner chose the local model. RLS would hide other tenants' rows.
    op.execute(f"""
    ALTER TABLE agents NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM agents WHERE model_key = 'local:openai-compatible') THEN
        RAISE EXCEPTION 'agents use the local model; switch them before downgrading';
      END IF;
    END $$;
    ALTER TABLE agents FORCE ROW LEVEL SECURITY;
    {_check(BEFORE)}
    """)

"""ONE-243: every pass that opens cases by itself has a switch per organization (DATA-CONTRACT §164).

Until now only collect, repurchase and review_ask had one (migration 130). Win-back and upsell cases, restock cases,
warranty cases and the plans ONE makes by itself (month/week/top-up, and the CEO's plan of each day) ran for every
organization, and could only be stopped for the whole server. `process_switches` takes five more keys. Every organization
that exists now gets them switched on: nothing changes for it. An organization made later has no row, which means off.
"""
from alembic import op

revision = "136_more_process_switches"
down_revision = "135_app_two_way"
branch_labels = None
depends_on = None

FIRST = "'collect', 'repurchase', 'review_ask'"
MORE = "'sales_push', 'restock', 'repair', 'auto_plan', 'day_plan'"


def upgrade():
    # The table owner is under FORCE ROW LEVEL SECURITY too: lift it for the rows of every organization.
    op.execute(f"""
    ALTER TABLE process_switches NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE process_switches DROP CONSTRAINT process_switches_process_key_check;
    ALTER TABLE process_switches ADD CONSTRAINT process_switches_process_key_check
      CHECK (process_key IN ({FIRST}, {MORE}));
    INSERT INTO process_switches(organization_id, process_key, enabled)
      SELECT o.id, k, true FROM organizations o CROSS JOIN unnest(ARRAY[{MORE}]) k;
    ALTER TABLE process_switches FORCE ROW LEVEL SECURITY;
    """)


def downgrade():
    op.execute(f"""
    ALTER TABLE process_switches NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM process_switches p WHERE p.process_key IN ({MORE}) AND NOT p.enabled) THEN
        RAISE EXCEPTION 'processes switched off would start again';
      END IF;
    END $$;
    DELETE FROM process_switches WHERE process_key IN ({MORE});
    ALTER TABLE process_switches DROP CONSTRAINT process_switches_process_key_check;
    ALTER TABLE process_switches ADD CONSTRAINT process_switches_process_key_check CHECK (process_key IN ({FIRST}));
    ALTER TABLE process_switches FORCE ROW LEVEL SECURITY;
    """)

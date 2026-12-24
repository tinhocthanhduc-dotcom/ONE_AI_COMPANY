"""ONE-213: allow kind 'zns_order_confirm' in send_switches and sent_messages.

ONE-164 (089) added the kind to send_switches.KINDS but not to the two CHECK constraints from 087, so the app's report of a sent
order confirmation (POST /ext/v1/sent-log) and the owner turning that switch on or off both failed with 500.
Downgrade refuses while rows of the kind exist.
"""
from alembic import op

revision = "121_order_confirm_kind"
down_revision = "120_agent_work"
branch_labels = None
depends_on = None

OLD = ("'customer_all', 'debt_reminder', 'repurchase', 'other_message', 'oa_broadcast', 'zns_debt', "
       "'zns_repair_done', 'zns_followup', 'morning_brief', 'morning_brief_backup'")
NEW = OLD + ", 'zns_order_confirm'"


def _set(kinds):
    op.execute(f"""
    ALTER TABLE send_switches DROP CONSTRAINT send_switches_kind_check;
    ALTER TABLE send_switches ADD CONSTRAINT send_switches_kind_check CHECK (kind IN ({kinds}));
    ALTER TABLE sent_messages DROP CONSTRAINT sent_messages_kind_check;
    ALTER TABLE sent_messages ADD CONSTRAINT sent_messages_kind_check CHECK (kind IN ({kinds}) AND kind <> 'customer_all');
    """)


def upgrade() -> None:
    _set(NEW)


def downgrade() -> None:
    op.execute("""
    ALTER TABLE send_switches NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE sent_messages NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM send_switches WHERE kind = 'zns_order_confirm')
         OR EXISTS (SELECT 1 FROM sent_messages WHERE kind = 'zns_order_confirm') THEN
        RAISE EXCEPTION 'zns_order_confirm rows exist; downgrade would drop them';
      END IF;
    END $$;
    ALTER TABLE send_switches FORCE ROW LEVEL SECURITY;
    ALTER TABLE sent_messages FORCE ROW LEVEL SECURITY;
    """)
    _set(OLD)

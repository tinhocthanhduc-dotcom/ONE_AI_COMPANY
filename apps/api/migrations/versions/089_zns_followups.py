"""ONE-164: a review ask after a repair, sent by the sales app as a ZNS (DATA-CONTRACT §112).

Founder 16/12/2026: Zalo approved the ZNS template "Hỏi thăm sau sửa chữa và mời đánh giá"; ONE picks the customers,
the sales app sends. A review ask can now come from a service ticket (`service_ticket_id`) instead of an order, and has
a channel: `person` (staff ask by hand, ONE-101) or `zns` (the app takes it and sends one ZNS). `handed_at` /
`handed_app_id` record the app call that took it; the app reports the result once (the existing final-result rule).
"""
from alembic import op

revision = "089_zns_followups"
down_revision = "088_channel_sources"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE review_asks ALTER COLUMN order_id DROP NOT NULL;
    ALTER TABLE review_asks
      ADD COLUMN service_ticket_id uuid,
      ADD COLUMN ticket_external_id varchar(200),
      ADD COLUMN channel varchar(10) NOT NULL DEFAULT 'person' CHECK (channel IN ('person', 'zns')),
      ADD COLUMN handed_at timestamptz,
      ADD COLUMN handed_app_id uuid;
    ALTER TABLE review_asks
      ADD CONSTRAINT review_asks_one_subject CHECK ((order_id IS NULL) <> (service_ticket_id IS NULL)),
      ADD CONSTRAINT review_asks_ticket_ref CHECK ((service_ticket_id IS NULL) = (ticket_external_id IS NULL)),
      ADD CONSTRAINT review_asks_ticket_zns CHECK (service_ticket_id IS NULL OR channel = 'zns'),
      ADD CONSTRAINT review_asks_handed CHECK ((handed_at IS NULL) = (handed_app_id IS NULL)),
      ADD CONSTRAINT review_asks_handed_zns CHECK (handed_at IS NULL OR channel = 'zns'),
      ADD CONSTRAINT review_asks_ticket_unique UNIQUE (organization_id, service_ticket_id),
      ADD CONSTRAINT review_asks_handed_app FOREIGN KEY (organization_id, handed_app_id)
        REFERENCES connected_apps(organization_id, id);
    CREATE INDEX review_asks_zns_pending ON review_asks (organization_id, created_at)
      WHERE channel = 'zns' AND result = 'pending';
    GRANT INSERT (service_ticket_id, ticket_external_id, channel) ON review_asks TO one_app;
    GRANT UPDATE (handed_at, handed_app_id) ON review_asks TO one_app;
    """)


def downgrade():
    op.execute("""
    ALTER TABLE review_asks NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM review_asks WHERE channel = 'zns') THEN
        RAISE EXCEPTION 'review asks sent by ZNS would be lost';
      END IF;
    END $$;
    ALTER TABLE review_asks FORCE ROW LEVEL SECURITY;
    REVOKE UPDATE (handed_at, handed_app_id) ON review_asks FROM one_app;
    REVOKE INSERT (service_ticket_id, ticket_external_id, channel) ON review_asks FROM one_app;
    DROP INDEX review_asks_zns_pending;
    ALTER TABLE review_asks DROP CONSTRAINT review_asks_handed_app, DROP CONSTRAINT review_asks_ticket_unique,
      DROP CONSTRAINT review_asks_handed_zns, DROP CONSTRAINT review_asks_handed, DROP CONSTRAINT review_asks_ticket_zns,
      DROP CONSTRAINT review_asks_ticket_ref, DROP CONSTRAINT review_asks_one_subject;
    ALTER TABLE review_asks DROP COLUMN handed_app_id, DROP COLUMN handed_at, DROP COLUMN channel,
      DROP COLUMN ticket_external_id, DROP COLUMN service_ticket_id;
    ALTER TABLE review_asks ALTER COLUMN order_id SET NOT NULL;
    """)

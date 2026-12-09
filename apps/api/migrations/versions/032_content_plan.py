"""Monthly content calendar (ONE-050, ADR-0006 D5).

content_plan_items: one planned post per row (day, channel, topic, keyword) with its campaign code
`ONE-XXXXXXXX`. Code builds the plan; admins edit or skip items; posts prepared from an item carry
its code, and results are computed by code from outbound actions, Search Console rows and orders
whose `extra.campaign` holds the code. Internal only (level A): nothing here leaves the system.
"""
from alembic import op

revision = "032_content_plan"
down_revision = "031_facebook_channel"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    CREATE TABLE content_plan_items (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      month date NOT NULL CHECK (extract(day FROM month) = 1),
      planned_on date NOT NULL CHECK (date_trunc('month', planned_on)::date = month),
      channel text NOT NULL CHECK (channel IN ('wordpress', 'facebook_page')),
      topic varchar(300) NOT NULL CHECK (length(btrim(topic)) > 0),
      keyword varchar(200),
      campaign varchar(12) NOT NULL CHECK (campaign ~ '^ONE-[2-9A-HJ-NP-Z]{{8}}$'),
      status text NOT NULL DEFAULT 'planned' CHECK (status IN ('planned', 'skipped')),
      created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
      updated_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, id), UNIQUE (organization_id, campaign),
      FOREIGN KEY (organization_id, created_by) REFERENCES memberships(organization_id, user_id)
    );
    CREATE INDEX content_plan_items_month ON content_plan_items (organization_id, month, planned_on);
    REVOKE ALL ON content_plan_items FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON content_plan_items TO one_app;
    GRANT UPDATE (planned_on, topic, keyword, status, updated_at) ON content_plan_items TO one_app;
    ALTER TABLE content_plan_items ENABLE ROW LEVEL SECURITY;
    ALTER TABLE content_plan_items FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON content_plan_items USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE INDEX biz_orders_campaign ON biz_orders (organization_id, (extra->>'campaign'))
      WHERE extra ? 'campaign';
    """)


def downgrade():
    op.execute("""
    DROP INDEX biz_orders_campaign;
    DROP TABLE content_plan_items;
    """)

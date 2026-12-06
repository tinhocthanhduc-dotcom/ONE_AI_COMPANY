"""Core tenant tables."""
from alembic import op

revision = "001_core"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE TABLE organizations (
      id uuid PRIMARY KEY, name text NOT NULL, slug text NOT NULL UNIQUE,
      status text NOT NULL CHECK (status IN ('active', 'suspended')),
      created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
      deleted_at timestamptz
    );
    CREATE TABLE users (
      id uuid PRIMARY KEY, email text NOT NULL, display_name text NOT NULL,
      status text NOT NULL CHECK (status IN ('active', 'suspended')),
      created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
      deleted_at timestamptz
    );
    CREATE UNIQUE INDEX users_email_lower_unique ON users (lower(email));
    CREATE TABLE business_units (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      name text NOT NULL, status text NOT NULL CHECK (status IN ('active', 'suspended')),
      created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
      deleted_at timestamptz, UNIQUE (organization_id, id), UNIQUE (organization_id, name)
    );
    CREATE TABLE memberships (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      user_id uuid NOT NULL REFERENCES users(id), business_unit_id uuid,
      role text NOT NULL CHECK (role IN ('owner', 'admin', 'operator', 'viewer')),
      status text NOT NULL CHECK (status IN ('active', 'suspended')),
      created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
      deleted_at timestamptz, UNIQUE (organization_id, id), UNIQUE (organization_id, user_id),
      FOREIGN KEY (organization_id, business_unit_id) REFERENCES business_units(organization_id, id)
    );
    REVOKE ALL ON organizations, users, business_units, memberships FROM PUBLIC;
    GRANT SELECT ON organizations TO one_app;
    GRANT SELECT, INSERT, UPDATE, DELETE ON business_units, memberships TO one_app;
    """)
    for table, column in (("organizations", "id"), ("business_units", "organization_id"),
                          ("memberships", "organization_id")):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        predicate = f"{column} = NULLIF(current_setting('app.organization_id', true), '')::uuid"
        op.execute(f"CREATE POLICY tenant_isolation ON {table} USING ({predicate}) WITH CHECK ({predicate})")


def downgrade():
    op.execute("DROP TABLE memberships, business_units, users, organizations")

from contextlib import contextmanager
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text


@dataclass(frozen=True)
class TenantContext:
    organization_id: UUID


@contextmanager
def tenant_transaction(engine, tenant: TenantContext):
    # Context must come from an authenticated session, never client input.
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('app.organization_id', :org, true)"),
                           {"org": str(tenant.organization_id)})
        yield connection

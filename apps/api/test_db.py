import os
import subprocess
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction


@pytest.fixture(scope="module")
def engines():
    owner = create_engine(os.environ["MIGRATION_DATABASE_URL"])
    app = create_engine(os.environ["DATABASE_URL"], pool_size=1, max_overflow=0)
    yield owner, app
    owner.dispose()
    app.dispose()


@pytest.fixture
def orgs(engines):
    _owner, app = engines
    a, b, unit, user = (uuid4() for _ in range(4))
    # Seed as bootstrap administrator because FORCE RLS also applies to the owner.
    admin = create_engine(os.environ["TEST_ADMIN_DATABASE_URL"])
    with admin.begin() as c:
        c.execute(text("INSERT INTO organizations(id,name,slug,status) VALUES (:a,'A',:sa,'active'),(:b,'B',:sb,'active')"), {"a": a, "b": b, "sa": str(a), "sb": str(b)})
        c.execute(text("INSERT INTO users(id,email,display_name,status) VALUES (:u,:email,'Fake','active')"), {"u": user, "email": f"{user}@example.invalid"})
        c.execute(text("INSERT INTO business_units(id,organization_id,name,status) VALUES (:id,:org,'unit','active')"), {"id": unit, "org": a})
    yield a, b, unit, user, app
    with admin.begin() as c:
        c.execute(text("DELETE FROM memberships WHERE organization_id IN (:a,:b)"), {"a": a, "b": b})
        c.execute(text("DELETE FROM business_units WHERE organization_id IN (:a,:b)"), {"a": a, "b": b})
        c.execute(text("DELETE FROM organizations WHERE id IN (:a,:b)"), {"a": a, "b": b})
        c.execute(text("DELETE FROM users WHERE id=:u"), {"u": user})
    admin.dispose()


def test_runtime_privilege_contract(engines):
    _, app = engines
    with app.connect() as c:
        assert c.execute(text("SELECT current_user, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb FROM pg_roles WHERE rolname=current_user")).one() == ("one_app", False, False, False, False)
        assert not c.scalar(text("SELECT has_table_privilege(current_user, 'users', 'SELECT')"))
        for table in ("organizations", "business_units", "memberships"):
            assert c.execute(text("SELECT relrowsecurity, relforcerowsecurity, pg_get_userbyid(relowner) FROM pg_class WHERE oid=to_regclass(:t)"), {"t": table}).one() == (True, True, "one_owner")


def test_nc_002_01_missing_and_reset_context(orgs):
    a, _, _, _, app = orgs
    with tenant_transaction(app, TenantContext(a)) as c:
        assert c.scalar(text("SELECT count(*) FROM business_units")) == 1
    with app.begin() as c:
        assert c.scalar(text("SELECT count(*) FROM business_units")) == 0
    with pytest.raises(DBAPIError) as exc, app.begin() as c:
        c.execute(text("INSERT INTO business_units(id, organization_id,name,status) VALUES (:id,:org,'bad','active')"), {"id": uuid4(), "org": a})
    assert exc.value.orig.sqlstate == "42501"


def test_nc_002_02_select_other_tenant(orgs):
    _, b, unit, _, app = orgs
    with tenant_transaction(app, TenantContext(b)) as c:
        assert c.scalar(text("SELECT count(*) FROM business_units WHERE id=:id"), {"id": unit}) == 0


def test_nc_002_03_cross_tenant_fk_rejected(orgs):
    _, b, unit, user, app = orgs
    sql = "INSERT INTO memberships(id,organization_id,user_id,business_unit_id,role,status) VALUES (:id,:org,:user,:unit,'viewer','active')"
    # ONE-108: one_app cannot write memberships at all; the composite FK is checked with the migration role in the tenant.
    with pytest.raises(DBAPIError) as exc, tenant_transaction(app, TenantContext(b)) as c:
        c.execute(text(sql), {"id": uuid4(), "org": b, "user": user, "unit": unit})
    assert exc.value.orig.sqlstate == "42501"
    owner = create_engine(os.environ["MIGRATION_DATABASE_URL"])
    try:
        with pytest.raises(DBAPIError) as exc, tenant_transaction(owner, TenantContext(b)) as c:
            c.execute(text(sql), {"id": uuid4(), "org": b, "user": user, "unit": unit})
        assert exc.value.orig.sqlstate == "23503"
    finally:
        owner.dispose()
    with tenant_transaction(app, TenantContext(b)) as c:
        assert c.scalar(text("SELECT count(*) FROM memberships")) == 0


def test_nc_002_04_update_delete_other_tenant(orgs):
    _, b, unit, _, app = orgs
    with tenant_transaction(app, TenantContext(b)) as c:
        assert c.execute(text("UPDATE business_units SET name='bad' WHERE id=:id"), {"id": unit}).rowcount == 0
        assert c.execute(text("DELETE FROM business_units WHERE id=:id"), {"id": unit}).rowcount == 0


def test_nc_002_05_runtime_cannot_bypass_rls(orgs):
    _, b, _, _, app = orgs
    with pytest.raises(DBAPIError) as exc, app.begin() as c:
        c.execute(text("ALTER TABLE business_units DISABLE ROW LEVEL SECURITY"))
    assert exc.value.orig.sqlstate == "42501"
    with pytest.raises(DBAPIError) as exc, tenant_transaction(app, TenantContext(b)) as c:
        c.execute(text("SET LOCAL row_security = off"))
        c.execute(text("SELECT * FROM business_units"))
    assert exc.value.orig.sqlstate == "42501"


def test_nc_002_06_downgrade_upgrade_preserves_unrelated_data(engines):
    owner, _ = engines
    with owner.begin() as c:
        c.execute(text("CREATE TABLE migration_sentinel (value text NOT NULL)"))
        c.execute(text("INSERT INTO migration_sentinel VALUES ('fake')"))
    admin = create_engine(os.environ["TEST_ADMIN_DATABASE_URL"])
    with admin.begin() as c:
        c.execute(text("INSERT INTO organizations(id,name,slug,status) VALUES (:id,'Fake',:slug,'active')"), {"id": uuid4(), "slug": str(uuid4())})
    admin.dispose()
    try:
        subprocess.run(["alembic", "downgrade", "base"], check=True)
        subprocess.run(["alembic", "upgrade", "head"], check=True)
        with owner.connect() as c:
            assert c.scalar(text("SELECT value FROM migration_sentinel")) == "fake"
    finally:
        with owner.begin() as c:
            c.execute(text("DROP TABLE migration_sentinel"))

"""ONE-177 (ADR-0008 PR 5, D9): reset an organization's business data (backup first) from the platform admin page."""
import os
import time
from uuid import uuid4

import admin_app
import pytest
import tenant_tables
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from test_admin169 import EMAIL, admin, client, code, csrf, login, setup  # noqa: F401  (fixtures)
from test_admin173 import create, ctx, org_id  # noqa: F401  (fixture)
from test_admin176 import keys  # noqa: F401  (fixture)

SLUG = "admin173-a"


@pytest.fixture(autouse=True)
def drop_goals(ctx):  # noqa: F811
    yield
    with ctx["engine"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("DELETE FROM goals WHERE organization_id IN (SELECT id FROM organizations WHERE slug LIKE 'admin173-%')"))


def signed_in_with_org(ctx):  # noqa: F811
    c = client()
    assert login(c, totp=code(ctx["secret"])).status_code == 303
    assert create(c).status_code == 200
    org = org_id(ctx["engine"], SLUG)
    with ctx["engine"].begin() as db:
        owner = db.scalar(text("SELECT user_id FROM memberships WHERE organization_id=:o"), {"o": org})
        # goals is append-only: only a platform reset may delete it.
        db.execute(text("""INSERT INTO goals(id, organization_id, month, goal_key, target_minor, set_by)
          VALUES (gen_random_uuid(), :o, '2026-12-01', 'revenue', 1000, :u)"""), {"o": org, "u": owner})
    return c, org


def reset(c, org, slug=SLUG, totp=""):
    return c.post(f"/org/{org}/reset", data={"csrf": csrf(c.get(f"/org/{org}")), "slug": slug, "code": totp})


def count(engine, table, org):
    with engine.connect() as c:
        return c.scalar(text(f"SELECT count(*) FROM {table} WHERE organization_id=:o"), {"o": org})


def test_nc_177_01_role_table_list_and_foreign_keys(ctx):  # noqa: F811
    with ctx["engine"].connect() as c:
        fn = "platform_org_reset(bytea,uuid,text,bigint)"
        assert c.scalar(text("SELECT has_function_privilege('one_platform', :f, 'EXECUTE')"), {"f": fn})
        for role in ("one_app", "one_auth"):
            assert not c.scalar(text("SELECT has_function_privilege(:r, :f, 'EXECUTE')"), {"r": role, "f": fn})
        assert not c.scalar(text("SELECT has_function_privilege('one_platform', 'platform_reset_tables()', 'EXECUTE')"))
        # The database's list is tenant_tables.RESET: a new business table needs a migration that adds it.
        assert set(c.scalar(text("SELECT platform_reset_tables()"))) == set(tenant_tables.RESET)
        # Nothing kept points to a reset table without ON DELETE CASCADE / SET NULL (it would block every reset).
        fks = c.execute(text("""SELECT cl.relname, pr.relname, con.confdeltype FROM pg_constraint con
          JOIN pg_class cl ON cl.oid = con.conrelid JOIN pg_class pr ON pr.oid = con.confrelid
          JOIN pg_namespace n ON n.oid = cl.relnamespace WHERE n.nspname = 'public' AND con.contype = 'f'""")).all()
    blocking = [(child, parent) for child, parent, rule in fks
                if parent in tenant_tables.RESET and child not in tenant_tables.RESET and rule not in ("c", "n")]
    assert blocking == []


def test_nc_177_02_backup_then_reset_keeps_setup(ctx, keys):  # noqa: F811
    c, org = signed_in_with_org(ctx)
    engine = ctx["engine"]
    kept = {t: count(engine, t, org) for t in ("memberships", "agents", "business_profiles", "policy_versions",
                                               "budget_accounts")}
    response = reset(c, org, totp=code(ctx["secret"], 1))
    assert response.status_code == 200 and "làm sạch 1 dòng" in response.text
    assert count(engine, "goals", org) == 0
    assert {t: count(engine, t, org) for t in kept} == kept
    assert len(admin_app.backup_files(org)) == 1
    with engine.connect() as db:
        assert db.scalar(text("SELECT status FROM organizations WHERE id=:o"), {"o": org}) == "active"
        audit = db.execute(text("SELECT metadata FROM audit_events WHERE organization_id=:o AND action='org.reset'"),
                           {"o": org}).scalar()
        assert audit["rows"]["goals"] == 1 and audit["via"] == "platform_admin"
        actions = db.execute(text("SELECT action FROM platform_audit_events WHERE organization_id=:o ORDER BY created_at"),
                             {"o": org}).scalars().all()
        assert actions[-2:] == ["platform.backup", "platform.org_reset"]


def test_nc_177_03_append_only_stays_closed_outside_a_reset(ctx):  # noqa: F811
    _, org = signed_in_with_org(ctx)
    owner = create_engine(os.environ["MIGRATION_DATABASE_URL"])
    try:
        with pytest.raises(DBAPIError, match="append-only"), owner.begin() as c:
            c.execute(text("SELECT set_config('app.organization_id', :o, true)"), {"o": str(org)})
            c.execute(text("DELETE FROM goals WHERE organization_id=:o"), {"o": org})
        # A reset event of another transaction does not open it.
        with ctx["engine"].begin() as c:
            c.execute(text("""INSERT INTO platform_audit_events(admin_id, action, organization_id, metadata)
              VALUES (:a, 'platform.org_reset', :o, jsonb_build_object('txid', '1'))"""), {"a": ctx["admin_id"], "o": org})
        with pytest.raises(DBAPIError, match="append-only"), owner.begin() as c:
            c.execute(text("SELECT set_config('app.organization_id', :o, true)"), {"o": str(org)})
            c.execute(text("DELETE FROM goals WHERE organization_id=:o"), {"o": org})
    finally:
        owner.dispose()
    app = create_engine(os.environ["DATABASE_URL"])
    try:
        with pytest.raises(DBAPIError), app.begin() as c:
            c.execute(text("SELECT set_config('app.organization_id', :o, true)"), {"o": str(org)})
            c.execute(text("DELETE FROM goals WHERE organization_id=:o"), {"o": org})
    finally:
        app.dispose()
    assert count(ctx["engine"], "goals", org) == 1


def db_reset(ctx, h, org, slug=SLUG, delta=1):  # noqa: F811
    with ctx["engine"].begin() as c:
        c.execute(text("SET LOCAL ROLE one_platform"))
        return c.scalar(text("SELECT platform_org_reset(:h, :o, :s, :step)"),
                        {"h": h, "o": org, "s": slug, "step": int(time.time() // 30) + delta})


def test_nc_177_04_database_refusals(ctx, keys):  # noqa: F811
    c, org = signed_in_with_org(ctx)
    h = admin_app.digest(c.cookies[admin_app.SESSION_COOKIE])
    with pytest.raises(DBAPIError, match="platform:session"):
        db_reset(ctx, b"\x00" * 32, org)
    with pytest.raises(DBAPIError, match="platform:totp_step"):
        db_reset(ctx, h, org, delta=5)
    with pytest.raises(DBAPIError, match="platform:totp_reused"):
        db_reset(ctx, h, org, delta=0)  # the sign-in used this step
    with pytest.raises(DBAPIError, match="platform:backup_first"):
        db_reset(ctx, h, org, delta=1)
    with ctx["engine"].begin() as db:
        db.execute(text("""INSERT INTO platform_audit_events(admin_id, action, organization_id, metadata)
          VALUES (:a, 'platform.backup', :o, '{}')"""), {"a": ctx["admin_id"], "o": org})
    with pytest.raises(DBAPIError, match="platform:confirm"):
        db_reset(ctx, h, org, slug="admin173-b", delta=1)
    with pytest.raises(DBAPIError, match="platform:not_found"):
        db_reset(ctx, h, uuid4(), delta=1)
    # ONE's own books (ledger money records) are never reset.
    with ctx["engine"].begin() as db:
        owner = db.scalar(text("SELECT user_id FROM memberships WHERE organization_id=:o"), {"o": org})
        db.execute(text("""INSERT INTO ledger_capital(id, organization_id, kind, amount_minor, occurred_on, created_by)
          VALUES (gen_random_uuid(), :o, 'contribution', 1000, '2026-12-01', :u)"""), {"o": org, "u": owner})
    with pytest.raises(DBAPIError, match="platform:has_ledger"):
        db_reset(ctx, h, org, delta=1)
    with ctx["engine"].begin() as db:
        db.execute(text("SET LOCAL session_replication_role = replica"))
        db.execute(text("DELETE FROM ledger_capital WHERE organization_id=:o"), {"o": org})
    with ctx["engine"].begin() as db:
        for _ in range(2):
            db.execute(text("""INSERT INTO platform_audit_events(admin_id, action, organization_id, metadata)
              VALUES (:a, 'platform.org_reset', :o, '{}')"""), {"a": ctx["admin_id"], "o": uuid4()})
    with pytest.raises(DBAPIError, match="platform:daily_limit"):
        db_reset(ctx, h, org, delta=1)
    assert count(ctx["engine"], "goals", org) == 1


def test_nc_177_05_page_refusals(ctx, keys, monkeypatch):  # noqa: F811
    c, org = signed_in_with_org(ctx)
    assert reset(c, org, slug="sai-ma", totp=code(ctx["secret"], 1)).status_code == 409
    assert reset(c, org, totp="000000").status_code in (401, 409)
    monkeypatch.delenv("ONE_BACKUP_PUBLIC_KEY")
    response = reset(c, org, totp=code(ctx["secret"], 1))
    assert response.status_code == 503 and "ONE_BACKUP_PUBLIC_KEY" in response.text
    assert count(ctx["engine"], "goals", org) == 1
    assert admin_app.backup_files(org) == []

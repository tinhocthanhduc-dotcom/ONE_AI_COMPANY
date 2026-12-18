"""ONE-178 (ADR-0008 PR 6, D5): delete, restore and purge an organization; reset with a full set of data (review #377 L1)."""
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

LEDGER = ("ledger_subscriptions", "ledger_expenses", "ledger_capital", "ledger_customers", "ledger_plans")
SEEDED = ("app_outbox", "case_drafts", "case_events", "cases", "connected_apps", "data_sources", "goals")
PEOPLE = ("chu@admin173.invalid", "chu2@admin173.invalid", "nv@admin173.invalid")


@pytest.fixture
def world(ctx):  # noqa: F811
    """Two organizations (A, B) with a full set of data each, a shared staff member in both, and A's owner alone."""
    c = client()
    assert login(c, totp=code(ctx["secret"])).status_code == 303
    assert create(c).status_code == 200
    assert create(c, org_name="Công ty B 178", slug="admin173-b", owner_email="chu2@admin173.invalid").status_code == 200
    a, b = org_id(ctx["engine"], "admin173-a"), org_id(ctx["engine"], "admin173-b")
    staff = uuid4()
    with ctx["engine"].begin() as db:
        db.execute(text("INSERT INTO users(id, email, display_name, status) VALUES (:u, :e, 'NV', 'active')"),
                   {"u": staff, "e": PEOPLE[2]})
        for org in (a, b):
            db.execute(text("""INSERT INTO memberships(id, organization_id, user_id, role, status)
              VALUES (gen_random_uuid(), :o, :u, 'operator', 'active')"""), {"o": org, "u": staff})
            seed(db, org)
    yield {"client": c, "a": a, "b": b, "staff": staff, **ctx}
    with ctx["engine"].begin() as db:
        db.execute(text("SET LOCAL session_replication_role = replica"))
        orgs = db.execute(text("SELECT id FROM organizations WHERE slug LIKE 'admin173-%'")).scalars().all()
        for table in LEDGER:
            db.execute(text(f"DELETE FROM {table} WHERE organization_id = ANY(:o)"), {"o": orgs})
        for table in SEEDED + ("sessions",):
            column = "active_organization_id" if table == "sessions" else "organization_id"
            db.execute(text(f"DELETE FROM {table} WHERE {column} = ANY(:o)"), {"o": orgs})
        db.execute(text("DELETE FROM memberships WHERE user_id=:u"), {"u": staff})
        db.execute(text("DELETE FROM users WHERE id=:u"), {"u": staff})


def seed(db, org):
    """A case with an event, a pending draft queued to an app (append-only and live-message guards), a goal."""
    owner = db.scalar(text("SELECT user_id FROM memberships WHERE organization_id=:o AND role='owner'"), {"o": org})
    agent = db.scalar(text("SELECT id FROM agents WHERE organization_id=:o LIMIT 1"), {"o": org})
    ids = {k: uuid4() for k in ("case", "draft", "app", "source")}
    p = {"o": org, "u": owner, "a": agent, **ids}
    db.execute(text("""INSERT INTO cases(id, organization_id, process_key, process_version, title, step_key, department, created_by)
      VALUES (:case, :o, 'p_test', 1, 'Việc thử', 'call', 'sales', :u)"""), p)
    db.execute(text("""INSERT INTO case_events(id, organization_id, case_id, kind, actor_type, actor_id)
      VALUES (gen_random_uuid(), :o, :case, 'created', 'user', :u)"""), p)
    db.execute(text("""INSERT INTO case_drafts(id, organization_id, case_id, step_key, step_started_at, template_key, body, agent_id)
      VALUES (:draft, :o, :case, 'call', now(), 'test.one', 'Chào anh', :a)"""), p)
    db.execute(text("""INSERT INTO connected_apps(id, organization_id, name, department, base_url, key_hash, key_hint, scopes, created_by)
      VALUES (:app, :o, 'App', 'sales', 'https://app.invalid', encode(sha256(convert_to(CAST(:app AS text), 'UTF8')), 'hex'), 'abcd', ARRAY['messages.send'], :u)"""), p)
    db.execute(text("""INSERT INTO data_sources(id, organization_id, kind, entity, name, mapping, schedule_minutes, status,
        verify_code, created_by, verified_at)
      VALUES (:source, :o, 'fake', 'customers', 'Nguồn', '{}'::jsonb, 60, 'active', 'ONE-' || md5(random()::text), :u, now())"""), p)
    db.execute(text("""INSERT INTO app_outbox(id, organization_id, draft_id, case_id, app_id, customer_code, template_key, body,
        body_hash, source_id, queued_by)
      VALUES (gen_random_uuid(), :o, :draft, :case, :app, 'KH1', 'test.one', 'Chào anh', repeat('b', 64), :source, :u)"""), p)
    db.execute(text("""INSERT INTO goals(id, organization_id, month, goal_key, target_minor, set_by)
      VALUES (gen_random_uuid(), :o, '2026-12-01', 'revenue', 1000, :u)"""), p)


def counts(engine, org):
    with engine.connect() as c:
        return {t: c.scalar(text(f"SELECT count(*) FROM {t} WHERE organization_id=:o"), {"o": org}) for t in SEEDED}


def post(c, org, action, slug, totp=None):
    data = {"csrf": csrf(c.get(f"/org/{org}")), "slug": slug}
    if totp is not None:
        data["code"] = totp
    return c.post(f"/org/{org}/{action}", data=data)


def rewind(engine):
    """Forget the last TOTP step used, so one test can run several confirmed actions within the same 30 seconds."""
    with engine.begin() as c:
        c.execute(text("UPDATE platform_admins SET totp_last_step = NULL WHERE email=:e"), {"e": EMAIL})


def age(engine, org, days):
    with engine.begin() as c:
        c.execute(text("UPDATE organizations SET deleted_at = now() - make_interval(days => :d) WHERE id=:o"),
                  {"d": days, "o": org})


def test_nc_178_01_reset_full_data_and_other_org_untouched(world, keys):  # noqa: F811
    """Review #377 L1: cases, events, a pending draft and a queued outbox message all go; organization B stays."""
    before_b = counts(world["engine"], world["b"])
    assert all(before_b.values())
    response = post(world["client"], world["a"], "reset", "admin173-a", code(world["secret"], 1))
    assert response.status_code == 200, response.text
    after = counts(world["engine"], world["a"])
    assert after["cases"] == after["case_events"] == after["case_drafts"] == after["app_outbox"] == after["goals"] == 0
    assert after["connected_apps"] == after["data_sources"] == 1  # setup is kept
    assert counts(world["engine"], world["b"]) == before_b


def test_nc_178_02_delete_restore(world, keys):  # noqa: F811
    c, a, engine = world["client"], world["a"], world["engine"]
    session = uuid4().bytes * 2
    with engine.begin() as db:
        db.execute(text("""INSERT INTO sessions(id, user_id, active_organization_id, token_hash, expires_at)
          VALUES (gen_random_uuid(), :u, :o, :h, now() + interval '1 hour')"""), {"u": world["staff"], "o": a, "h": session})
    response = post(c, a, "delete", "admin173-a", code(world["secret"], 1))
    assert response.status_code == 200 and "Khôi phục" in response.text and "Xóa hẳn được từ" in response.text
    with engine.connect() as db:
        org = db.execute(text("SELECT status, deleted_at FROM organizations WHERE id=:o"), {"o": a}).one()
        assert org.status == "suspended" and org.deleted_at is not None
        assert db.scalar(text("SELECT revoked_at FROM sessions WHERE token_hash=:h"), {"h": session}) is not None
    assert counts(engine, a)["cases"] == 1 and len(admin_app.backup_files(a)) == 1
    rewind(engine)
    response = post(c, a, "purge", "admin173-a", code(world["secret"], 1))
    assert response.status_code == 409 and "30 ngày" in response.text  # too early
    assert post(c, a, "restore", "admin173-b").status_code == 409
    response = post(c, a, "restore", "admin173-a")
    assert response.status_code == 200
    with engine.connect() as db:
        org = db.execute(text("SELECT status, deleted_at FROM organizations WHERE id=:o"), {"o": a}).one()
        assert org.status == "suspended" and org.deleted_at is None
        actions = db.execute(text("SELECT action FROM audit_events WHERE organization_id=:o AND action LIKE 'org.%' "
                                  "ORDER BY created_at"), {"o": a}).scalars().all()
        assert actions[-2:] == ["org.delete", "org.restore"]


def test_nc_178_03_purge_after_30_days(world, keys):  # noqa: F811
    c, a, b, engine = world["client"], world["a"], world["b"], world["engine"]
    assert post(c, a, "delete", "admin173-a", code(world["secret"], 1)).status_code == 200
    age(engine, a, 31)
    rewind(engine)
    owner_a = engine.connect().execute(text("SELECT id FROM users WHERE email=:e"), {"e": PEOPLE[0]}).scalar()
    response = post(c, a, "purge", "admin173-a", code(world["secret"], 1))
    assert response.status_code == 200 and "Đã xóa hẳn" in response.text
    with engine.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM organizations WHERE id=:o"), {"o": a}) == 0
        for table in tenant_tables.GROUPS["business"] | tenant_tables.CONFIG | tenant_tables.HISTORY | {"memberships"}:
            assert db.scalar(text(f"SELECT count(*) FROM {table} WHERE organization_id=:o"), {"o": a}) == 0, table
        # A's owner belonged to A only: account gone. The staff member keeps the account and B.
        assert db.scalar(text("SELECT count(*) FROM users WHERE id=:u"), {"u": owner_a}) == 0
        assert db.scalar(text("SELECT count(*) FROM user_credentials WHERE user_id=:u"), {"u": owner_a}) == 0
        assert db.scalar(text("SELECT count(*) FROM memberships WHERE user_id=:u"), {"u": world["staff"]}) == 1
        done = db.execute(text("SELECT metadata FROM platform_audit_events WHERE organization_id=:o "
                               "AND action='platform.org_purged'"), {"o": a}).scalar()
        assert done["users"] == 1 and done["rows"] > 0
        purge = db.execute(text("SELECT metadata FROM platform_audit_events WHERE organization_id=:o "
                                "AND action LIKE 'platform.org_purge%'"), {"o": a}).all()
        assert len(purge) == 2 and "admin173" not in str(purge)
        # Review #379 L2: the slug is left only in the creation event (ONE-173), which is append-only.
        kept = db.execute(text("SELECT DISTINCT action FROM platform_audit_events WHERE organization_id=:o "
                               "AND metadata::text LIKE '%admin173-a%'"), {"o": a}).scalars().all()
        assert kept == ["platform.org_create"]
    assert counts(engine, b)["cases"] == 1
    assert not os.path.exists(admin_app.backup_dir(a))


def ledger_rows(engine, house, client, end_month):
    """ONE's books kept by `house`: a customer linked to `client`, its subscription, an imported AI cost of `client`."""
    ids = {k: uuid4() for k in ("plan", "customer", "sub", "expense")}
    with engine.begin() as db:
        db.execute(text("SET LOCAL session_replication_role = replica"))
        p = {"h": house, "c": client, "end": end_month, **ids,
             "u": db.scalar(text("SELECT user_id FROM memberships WHERE organization_id=:o AND role='owner'"), {"o": house})}
        db.execute(text("""INSERT INTO ledger_plans(id, organization_id, code, name, monthly_price_minor, created_by)
          VALUES (:plan, :h, 'GOI1', 'Gói 1', 100000, :u)"""), p)
        db.execute(text("""INSERT INTO ledger_customers(id, organization_id, name, tax_code, client_org_id, created_by)
          VALUES (:customer, :h, 'Khách A 178', '0101010101', :c, :u)"""), p)
        db.execute(text("""INSERT INTO ledger_subscriptions(id, organization_id, customer_id, plan_id, monthly_price_minor,
            start_month, end_month, created_by)
          VALUES (:sub, :h, :customer, :plan, 100000, '2026-01-01', CAST(:end AS date), :u)"""), p)
        db.execute(text("""INSERT INTO ledger_expenses(id, organization_id, category, amount_minor, spent_on, description,
            source, source_org_id, period_month, created_by)
          VALUES (:expense, :h, 'ai', 5, '2026-01-31', 'AI cost 2026-01', 'cost_report', :c, '2026-01-01', :u)"""), p)
    return ids


def set_end(engine, sub, end_month):
    with engine.begin() as db:
        db.execute(text("SET LOCAL session_replication_role = replica"))
        db.execute(text("UPDATE ledger_subscriptions SET end_month = CAST(:e AS date) WHERE id=:s"), {"e": end_month, "s": sub})


def test_nc_178_06_ledger_money_and_billed_client(world, keys):  # noqa: F811
    """Review #379 M1 (Founder 18/12: keep ONE's books, drop the link) and L1 (has_ledger had no test)."""
    c, a, b, engine = world["client"], world["a"], world["b"], world["engine"]
    with engine.begin() as db:
        db.execute(text("SET LOCAL session_replication_role = replica"))
        owner = db.scalar(text("SELECT user_id FROM memberships WHERE organization_id=:o AND role='owner'"), {"o": a})
        db.execute(text("""INSERT INTO ledger_capital(id, organization_id, kind, amount_minor, occurred_on, created_by)
          VALUES (gen_random_uuid(), :o, 'contribution', 1, '2026-01-01', :u)"""), {"o": a, "u": owner})
    response = post(c, a, "delete", "admin173-a", code(world["secret"], 1))
    assert response.status_code == 409 and "sổ cái tiền" in response.text
    with engine.begin() as db:
        db.execute(text("SET LOCAL session_replication_role = replica"))
        db.execute(text("DELETE FROM ledger_capital WHERE organization_id=:o"), {"o": a})
    # B keeps ONE's books here and still bills A: neither delete nor purge while the subscription runs.
    ids = ledger_rows(engine, b, a, None)
    rewind(engine)
    response = post(c, a, "delete", "admin173-a", code(world["secret"], 1))
    assert response.status_code == 409 and "kết thúc gói" in response.text
    set_end(engine, ids["sub"], "2026-01-01")
    rewind(engine)
    assert post(c, a, "delete", "admin173-a", code(world["secret"], 1)).status_code == 200
    age(engine, a, 31)
    set_end(engine, ids["sub"], None)
    rewind(engine)
    response = post(c, a, "purge", "admin173-a", code(world["secret"], 1))
    assert response.status_code == 409 and "kết thúc gói" in response.text
    set_end(engine, ids["sub"], "2026-01-01")
    rewind(engine)
    response = post(c, a, "purge", "admin173-a", code(world["secret"], 1))
    assert response.status_code == 200 and "Đã xóa hẳn" in response.text
    with engine.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM organizations WHERE id=:o"), {"o": a}) == 0
        customer = db.execute(text("SELECT name, tax_code, client_org_id FROM ledger_customers WHERE id=:i"),
                              {"i": ids["customer"]}).one()
        assert (customer.name, customer.tax_code, customer.client_org_id) == ("Khách A 178", "0101010101", None)
        assert db.scalar(text("SELECT source_org_id FROM ledger_expenses WHERE id=:i"), {"i": ids["expense"]}) == a
        assert db.scalar(text("SELECT count(*) FROM ledger_subscriptions WHERE id=:i"), {"i": ids["sub"]}) == 1


def db_call(ctx, sql, params):  # noqa: F811
    with ctx["engine"].begin() as c:
        c.execute(text("SET LOCAL ROLE one_platform"))
        return c.execute(text(sql), params).all()


def test_nc_178_04_database_refusals(world, keys):  # noqa: F811
    c, a, engine = world["client"], world["a"], world["engine"]
    h = admin_app.digest(c.cookies[admin_app.SESSION_COOKIE])

    def call(sql, session=h, slug="admin173-a"):
        rewind(engine)
        return db_call(world, sql, {"h": session, "o": a, "t": slug, "s": int(time.time() // 30)})

    with pytest.raises(DBAPIError, match="platform:backup_first"):
        call("SELECT platform_org_delete(:h, :o, :t, :s)")
    with pytest.raises(DBAPIError, match="platform:not_found"):
        call("SELECT platform_org_purge(:h, :o, :t, :s)")  # not deleted
    with pytest.raises(DBAPIError, match="platform:not_found"):
        call("SELECT platform_org_restore(:h, :o, :t)")  # not deleted
    rewind(engine)
    assert post(c, a, "delete", "admin173-a", code(world["secret"], 1)).status_code == 200
    with pytest.raises(DBAPIError, match="platform:not_found"):
        call("SELECT platform_org_delete(:h, :o, :t, :s)")  # already deleted
    with pytest.raises(DBAPIError, match="platform:purge_wait"):
        call("SELECT platform_org_purge(:h, :o, :t, :s)")
    age(engine, a, 29)
    with pytest.raises(DBAPIError, match="platform:purge_wait"):
        call("SELECT platform_org_purge(:h, :o, :t, :s)")
    age(engine, a, 31)
    with pytest.raises(DBAPIError, match="platform:confirm"):
        call("SELECT platform_org_purge(:h, :o, :t, :s)", slug="admin173-b")
    with pytest.raises(DBAPIError, match="platform:session"):
        call("SELECT platform_org_purge(:h, :o, :t, :s)", session=b"\x00" * 32)
    with engine.begin() as db:
        for _ in range(2):
            db.execute(text("""INSERT INTO platform_audit_events(admin_id, action, organization_id, metadata)
              VALUES (:a, 'platform.org_purge', :o, '{}')"""), {"a": world["admin_id"], "o": uuid4()})
    with pytest.raises(DBAPIError, match="platform:daily_limit"):
        call("SELECT platform_org_purge(:h, :o, :t, :s)")
    assert counts(engine, a)["cases"] == 1


def test_nc_178_05_guards_stay_closed(world):
    """A purge event of another transaction, or one for an organization deleted less than 30 days ago, opens nothing."""
    a, engine = world["a"], world["engine"]
    with engine.begin() as db:
        db.execute(text("UPDATE organizations SET deleted_at = now() - interval '31 days' WHERE id=:o"), {"o": a})
        db.execute(text("""INSERT INTO platform_audit_events(admin_id, action, organization_id, metadata)
          VALUES (:ad, 'platform.org_purge', :o, jsonb_build_object('txid', '1'))"""), {"ad": world["admin_id"], "o": a})
    owner = create_engine(os.environ["MIGRATION_DATABASE_URL"])
    try:
        for table in ("goals", "audit_events", "case_drafts", "app_outbox"):
            with pytest.raises(DBAPIError), owner.begin() as c:
                c.execute(text("SELECT set_config('app.organization_id', :o, true)"), {"o": str(a)})
                c.execute(text(f"DELETE FROM {table} WHERE organization_id=:o"), {"o": a})
        # Same transaction as a purge event, but the organization was deleted only 10 days ago.
        with engine.begin() as db:
            db.execute(text("UPDATE organizations SET deleted_at = now() - interval '10 days' WHERE id=:o"), {"o": a})
        with pytest.raises(DBAPIError, match="append-only"), owner.begin() as c:
            c.execute(text("SELECT set_config('app.organization_id', :o, true)"), {"o": str(a)})
            c.execute(text("""INSERT INTO platform_audit_events(admin_id, action, organization_id, metadata)
              VALUES (:ad, 'platform.org_purge', :o, jsonb_build_object('txid', txid_current()::text))"""),
                      {"ad": world["admin_id"], "o": a})
            c.execute(text("DELETE FROM goals WHERE organization_id=:o"), {"o": a})
    finally:
        owner.dispose()
    assert counts(engine, a)["goals"] == 1
    with engine.connect() as db:
        assert not db.scalar(text("SELECT has_function_privilege('one_app', 'platform_org_purge(bytea,uuid,text,bigint)', 'EXECUTE')"))
        assert db.scalar(text("SELECT has_function_privilege('one_platform', 'platform_org_purge(bytea,uuid,text,bigint)', 'EXECUTE')"))

"""ONE-173 (ADR-0008 PR 3b): the platform admin creates, renames, suspends and resumes organizations."""
import os
import re

import onboard
import pytest
from argon2 import PasswordHasher
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from test_admin169 import admin, client, code, csrf, login, setup  # noqa: F401  (fixtures)

NEW = ("platform_org_create(bytea,text,text,text,text,text,bigint,jsonb,jsonb,text[])",
       "platform_org_rename(bytea,uuid,text)", "platform_org_set_status(bytea,uuid,text,text)")
TABLES = ("audit_events", "budget_accounts", "agents", "business_profiles", "policy_versions", "memberships")


@pytest.fixture
def ctx(setup):  # noqa: F811
    engine = setup["engine"]
    yield setup
    with engine.begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))  # append-only audit triggers off for teardown
        orgs = c.execute(text("SELECT id FROM organizations WHERE slug LIKE 'admin173-%'")).scalars().all()
        users = c.execute(text("SELECT id FROM users WHERE email LIKE '%@admin173.invalid'")).scalars().all()
        for table in TABLES:
            c.execute(text(f"DELETE FROM {table} WHERE organization_id = ANY(:o)"), {"o": orgs})
        c.execute(text("DELETE FROM user_credentials WHERE user_id = ANY(:u)"), {"u": users})
        c.execute(text("DELETE FROM users WHERE id = ANY(:u)"), {"u": users})
        c.execute(text("DELETE FROM organizations WHERE id = ANY(:o)"), {"o": orgs})


def signed_in(setup):  # noqa: F811
    c = client()
    assert login(c, totp=code(setup["secret"])).status_code == 303
    return c


def create(c, **fields):
    form = c.get("/org/new")
    data = {"org_name": "Công ty Thử 173", "slug": "admin173-a", "owner_email": "chu@admin173.invalid",
            "owner_name": "Chủ Thử", "monthly_vnd": "50.000", "sales_model": "marketplace", **fields}
    return c.post("/org/new", data={**data, "csrf": csrf(form)})


def org_id(engine, slug):
    with engine.connect() as c:
        return c.scalar(text("SELECT id FROM organizations WHERE slug=:s"), {"s": slug})


def test_nc_173_01_only_the_platform_role_may_call(ctx):
    with ctx["engine"].connect() as c:
        for fn in NEW:
            assert c.scalar(text("SELECT has_function_privilege('one_platform', :f, 'EXECUTE')"), {"f": fn})
            for role in ("one_app", "one_sync", "one_auth"):
                if c.scalar(text("SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname=:r)"), {"r": role}):
                    assert not c.scalar(text("SELECT has_function_privilege(:r, :f, 'EXECUTE')"), {"r": role, "f": fn})
        assert not c.scalar(text("SELECT has_function_privilege('one_platform', 'platform_recent(text)', 'EXECUTE')"))
    app = create_engine(os.environ["DATABASE_URL"])
    try:
        with pytest.raises(DBAPIError, match="permission denied"), app.connect() as c:
            c.execute(text("SELECT platform_org_rename('\\x00'::bytea, gen_random_uuid(), 'x')"))
    finally:
        app.dispose()
    with pytest.raises(DBAPIError, match="platform:session"), ctx["engine"].begin() as c:
        c.execute(text("SET LOCAL ROLE one_platform"))
        c.execute(text("SELECT platform_org_rename(:h, :o, 'x')"), {"h": b"\x00" * 32, "o": ctx["org"]})


def test_nc_173_02_create_matches_onboard_and_shows_password_once(ctx):
    c = signed_in(ctx)
    response = create(c)
    assert response.status_code == 200 and "chỉ hiện lần này" in response.text
    assert response.headers["cache-control"] == "no-store"
    password = re.search(r'font-size:1.4rem">([A-Za-z0-9]{16})<', response.text).group(1)
    org = org_id(ctx["engine"], "admin173-a")
    with ctx["engine"].connect() as db:
        user, stored = db.execute(text("""SELECT u.id, uc.password_hash FROM users u JOIN user_credentials uc ON uc.user_id=u.id
          WHERE u.email='chu@admin173.invalid'""")).one()
        assert PasswordHasher().verify(stored, password) and password not in stored
        assert db.execute(text("SELECT role, status FROM memberships WHERE organization_id=:o AND user_id=:u"),
                          {"o": org, "u": user}).one() == ("owner", "active")
        roles = db.execute(text("SELECT role_key FROM agents WHERE organization_id=:o"), {"o": org}).scalars().all()
        assert sorted(roles) == sorted(onboard.ROLES)
        limits = db.execute(text("SELECT DISTINCT limit_minor FROM budget_accounts WHERE organization_id=:o"), {"o": org}).scalars().all()
        assert limits == [50000]
        assert db.scalar(text("SELECT count(*) FROM budget_accounts WHERE organization_id=:o"), {"o": org}) == len(onboard.ROLES) + 1
        profile = db.scalar(text("SELECT document FROM business_profiles WHERE organization_id=:o"), {"o": org})
        assert profile["sales_model"] == "marketplace" and profile["name"] == "Công ty Thử 173"
        policy = db.scalar(text("SELECT document FROM policy_versions WHERE organization_id=:o"), {"o": org})
        assert policy["created_via"] == "platform_admin"
        assert db.execute(text("SELECT action, metadata->>'via' FROM audit_events WHERE organization_id=:o"),
                          {"o": org}).all() == [("org.onboard", "platform_admin")]
        events = db.execute(text("SELECT action, metadata FROM platform_audit_events WHERE organization_id=:o"), {"o": org}).all()
        assert events == [("platform.org_create", {"slug": "admin173-a"})]
        assert password not in str(db.execute(text("SELECT metadata FROM platform_audit_events")).all())
    # The list shows it; the detail page never shows the password again.
    assert "Công ty Thử 173" in c.get("/").text
    assert password not in c.get(f"/org/{org}").text


def test_nc_173_03_existing_email_or_slug_is_refused(ctx):
    c = signed_in(ctx)
    assert create(c).status_code == 200
    taken = create(c, slug="admin173-b")
    assert taken.status_code == 409 and "Email này đã có tài khoản" in taken.text
    taken = create(c, owner_email="khac@admin173.invalid", slug="admin173-a")
    assert taken.status_code == 409 and "Mã tổ chức này đã có" in taken.text
    assert org_id(ctx["engine"], "admin173-b") is None
    with ctx["engine"].connect() as db:
        assert db.scalar(text("SELECT count(*) FROM users WHERE email='khac@admin173.invalid'")) == 0


def test_nc_173_04_invalid_input(ctx):
    c = signed_in(ctx)
    for fields in ({"owner_email": "khong-phai-email"}, {"slug": "-sai-"}, {"monthly_vnd": "abc"},
                   {"sales_model": "khac"}, {"org_name": ""}):
        assert create(c, **fields).status_code == 422, fields
    assert org_id(ctx["engine"], "admin173-a") is None
    # The database checks too, whatever the service sends.
    for args, error in ((("Ten", "SAI SLUG", "a@admin173.invalid"), "invalid slug"),
                        (("Ten", "admin173-z", "A@admin173.invalid"), "invalid email"),
                        ((" Ten", "admin173-z", "a@admin173.invalid"), "invalid name")):
        with pytest.raises(DBAPIError, match=error), ctx["engine"].begin() as db:
            token_hash = db.scalar(text("SELECT token_hash FROM platform_sessions WHERE admin_id=:a AND revoked_at IS NULL"),
                                   {"a": ctx["admin_id"]})
            db.execute(text("SET LOCAL ROLE one_platform"))
            db.execute(text("""SELECT platform_org_create(:h, :n, :s, :e, 'Chu', '$argon2id$x', 0, '{}'::jsonb, '{}'::jsonb,
              ARRAY['ceo'])"""), {"h": token_hash, "n": args[0], "s": args[1], "e": args[2]})


def test_nc_173_05_rename_suspend_resume(ctx):
    c = signed_in(ctx)
    assert create(c).status_code == 200
    org = org_id(ctx["engine"], "admin173-a")
    detail = c.get(f"/org/{org}")
    renamed = c.post(f"/org/{org}/rename", data={"csrf": csrf(detail), "name": "  Tên   mới <b>  "})
    assert renamed.status_code == 200 and "Tên mới &lt;b&gt;" in renamed.text
    wrong = c.post(f"/org/{org}/status", data={"csrf": csrf(detail), "status": "suspended", "slug": "admin173-x"})
    assert wrong.status_code == 409 and "không khớp" in wrong.text
    ok = c.post(f"/org/{org}/status", data={"csrf": csrf(detail), "status": "suspended", "slug": "ADMIN173-A "})
    assert ok.status_code == 200 and "Mở lại" in ok.text
    with ctx["engine"].connect() as db:
        assert db.scalar(text("SELECT status FROM organizations WHERE id=:o"), {"o": org}) == "suspended"
    assert c.post(f"/org/{org}/status", data={"csrf": csrf(detail), "status": "active", "slug": "admin173-a"}).status_code == 200
    with ctx["engine"].connect() as db:
        assert db.execute(text("SELECT name, status FROM organizations WHERE id=:o"), {"o": org}).one() == ("Tên mới <b>", "active")
        assert db.execute(text("SELECT action FROM audit_events WHERE organization_id=:o ORDER BY created_at, action"),
                          {"o": org}).scalars().all() == ["org.onboard", "org.rename", "org.suspend", "org.resume"]
        assert db.execute(text("SELECT action FROM platform_audit_events WHERE organization_id=:o ORDER BY created_at"),
                          {"o": org}).scalars().all() == ["platform.org_create", "platform.org_rename",
                                                          "platform.org_suspend", "platform.org_resume"]
    bad = c.post(f"/org/{org}/status", data={"csrf": csrf(detail), "status": "deleted", "slug": "admin173-a"})
    assert bad.status_code == 409


def test_nc_173_06_csrf_and_session_required(ctx):
    c = signed_in(ctx)
    assert c.post("/org/new", data={"org_name": "X", "owner_email": "x@admin173.invalid", "slug": "admin173-c",
                                    "csrf": "0" * 64}).status_code == 403
    assert org_id(ctx["engine"], "admin173-c") is None
    stranger = client()
    assert stranger.get("/org/new").headers["location"] == "/login"
    assert stranger.post(f"/org/{ctx['org']}/status", data={"status": "suspended"}).headers["location"] == "/login"
    detail = c.get(f"/org/{ctx['org']}")
    assert c.post(f"/org/{ctx['org']}/rename", data={"csrf": "0" * 64, "name": "Hack"}).status_code == 403
    assert "Hack" not in c.get(f"/org/{ctx['org']}").text
    assert c.get("/org/00000000-0000-0000-0000-000000000000").status_code == 404
    assert c.post("/org/khong-phai-uuid/rename", data={"csrf": csrf(detail), "name": "x"}).status_code == 404


def test_nc_173_07_daily_limit_in_the_database(ctx):
    c = signed_in(ctx)
    with ctx["engine"].begin() as db:
        for _ in range(10):
            db.execute(text("INSERT INTO platform_audit_events(admin_id, action) VALUES (:a, 'platform.org_create')"),
                       {"a": ctx["admin_id"]})
    response = create(c)
    assert response.status_code == 409 and "giới hạn" in response.text
    assert org_id(ctx["engine"], "admin173-a") is None

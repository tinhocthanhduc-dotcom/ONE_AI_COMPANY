"""ONE-174 (ADR-0008 PR 3c): owner password reset (D6/D7) and a new TOTP secret from the CLI."""
import base64
import re
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import platform_admin
import platform_auth
import pytest
from argon2 import PasswordHasher
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_admin169 import EMAIL, admin, client, code, csrf, login, setup  # noqa: F401  (fixtures)
from test_admin173 import create, ctx, org_id  # noqa: F401  (fixture)


def slug_org(ctx):  # noqa: F811
    return org_id(ctx["engine"], "admin173-a")


def owner(engine, org):
    with engine.connect() as c:
        return c.scalar(text("SELECT user_id FROM memberships WHERE organization_id=:o AND role='owner'"), {"o": org})


def signed_in_with_org(ctx):  # noqa: F811
    c = client()
    ctx["login_code"] = code(ctx["secret"])
    assert login(c, totp=ctx["login_code"]).status_code == 303
    assert create(c).status_code == 200
    org = slug_org(ctx)
    return c, org, owner(ctx["engine"], org)


def reset(c, org, user, slug="admin173-a", totp=""):
    detail = c.get(f"/org/{org}")
    return c.post(f"/org/{org}/owner-password", data={"csrf": csrf(detail), "user_id": str(user), "slug": slug,
                                                       "code": totp})


def tenant_session(engine, user, org):
    token_hash = bytes(uuid4().bytes * 2)
    with engine.begin() as c:
        c.execute(text("""INSERT INTO sessions(id, user_id, active_organization_id, token_hash, expires_at)
          VALUES (gen_random_uuid(), :u, :o, :h, now() + interval '1 hour')"""), {"u": user, "o": org, "h": token_hash})
    return token_hash


def test_nc_174_01_only_the_platform_role(ctx):  # noqa: F811
    with ctx["engine"].connect() as c:
        for fn in ("platform_org_owners(bytea,uuid)", "platform_owner_password_set(bytea,uuid,uuid,text,bigint,text)"):
            assert c.scalar(text("SELECT has_function_privilege('one_platform', :f, 'EXECUTE')"), {"f": fn})
            assert not c.scalar(text("SELECT has_function_privilege('one_app', :f, 'EXECUTE')"), {"f": fn})
    with pytest.raises(DBAPIError, match="platform:session"), ctx["engine"].begin() as c:
        c.execute(text("SET LOCAL ROLE one_platform"))
        c.execute(text("SELECT platform_owner_password_set(:h, :o, :o, 'x', 1, '$argon2id$x')"),
                  {"h": b"\x00" * 32, "o": ctx["org"]})


def test_nc_174_02_reset_shows_password_once_and_ends_sessions(ctx):  # noqa: F811
    c, org, user = signed_in_with_org(ctx)
    session = tenant_session(ctx["engine"], user, org)
    detail = c.get(f"/org/{org}")
    assert "chu@admin173.invalid" in detail.text and "Đặt lại mật khẩu" in detail.text
    response = reset(c, org, user, totp=code(ctx["secret"], 1))
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    password = re.search(r'font-size:1.4rem">([A-Za-z0-9]{16})<', response.text).group(1)
    with ctx["engine"].connect() as db:
        stored = db.scalar(text("SELECT password_hash FROM user_credentials WHERE user_id=:u"), {"u": user})
        assert PasswordHasher().verify(stored, password)
        assert db.scalar(text("SELECT revoked_at FROM sessions WHERE token_hash=:h"), {"h": session}) is not None
        assert db.scalar(text("""SELECT count(*) FROM audit_events WHERE organization_id=:o
          AND action='org.owner_password_reset' AND target_id=:u"""), {"o": org, "u": user}) == 1
        events = db.execute(text("SELECT metadata FROM platform_audit_events WHERE action='platform.owner_password'")).scalars().all()
        assert events == [{"user_id": str(user)}]
        assert password not in str(db.execute(text("SELECT metadata FROM platform_audit_events")).all())
        assert password not in str(db.execute(text("SELECT metadata FROM audit_events WHERE organization_id=:o"), {"o": org}).all())
    assert password not in c.get(f"/org/{org}").text


def test_nc_174_03_slug_code_and_replay(ctx):  # noqa: F811
    c, org, user = signed_in_with_org(ctx)
    with ctx["engine"].connect() as db:
        before = db.scalar(text("SELECT password_hash FROM user_credentials WHERE user_id=:u"), {"u": user})
    wrong_slug = reset(c, org, user, slug="admin173-x", totp=code(ctx["secret"], 1))
    assert wrong_slug.status_code == 409 and "không khớp" in wrong_slug.text
    assert reset(c, org, user, totp="000000").status_code == 401
    replay = reset(c, org, user, totp=ctx["login_code"])  # the code used to sign in
    assert replay.status_code == 409 and "đã dùng" in replay.text
    assert reset(c, org, user, totp=code(ctx["secret"], 5)).status_code == 401  # not a current code at all
    assert reset(c, org, "khong-phai-uuid", totp=code(ctx["secret"], 1)).status_code == 403
    assert reset(c, org, uuid4(), totp=code(ctx["secret"], 1)).status_code == 409  # not an owner
    with ctx["engine"].connect() as db:
        assert db.scalar(text("SELECT password_hash FROM user_credentials WHERE user_id=:u"), {"u": user}) == before
        failed = db.scalar(text("SELECT count(*) FROM platform_audit_events WHERE admin_id=:a AND action='platform.login_failed'"),
                           {"a": ctx["admin_id"]})
    assert failed == 2  # each wrong code counts toward the admin's lock


def test_nc_174_04_owner_of_two_organizations_is_refused(ctx):  # noqa: F811
    c, org, user = signed_in_with_org(ctx)
    with ctx["engine"].begin() as db:
        db.execute(text("""INSERT INTO memberships(id, organization_id, user_id, role, status)
          VALUES (gen_random_uuid(), :o, :u, 'viewer', 'active')"""), {"o": ctx["org"], "u": user})
    try:
        assert "thuộc thêm 1 tổ chức khác" in c.get(f"/org/{org}").text
        refused = reset(c, org, user, totp=code(ctx["secret"], 1))
        assert refused.status_code == 409 and "thuộc thêm tổ chức khác" in refused.text
    finally:
        with ctx["engine"].begin() as db:
            db.execute(text("DELETE FROM memberships WHERE organization_id=:o AND user_id=:u"), {"o": ctx["org"], "u": user})


def test_nc_174_05_daily_limits(ctx):  # noqa: F811
    c, org, user = signed_in_with_org(ctx)
    with ctx["engine"].begin() as db:
        for _ in range(5):
            db.execute(text("INSERT INTO platform_audit_events(admin_id, action) VALUES (:a, 'platform.owner_password')"),
                       {"a": ctx["admin_id"]})
        for _ in range(30):
            db.execute(text("INSERT INTO platform_audit_events(admin_id, action) VALUES (:a, 'platform.org_rename')"),
                       {"a": ctx["admin_id"]})
    limited = reset(c, org, user, totp=code(ctx["secret"], 1))
    assert limited.status_code == 409 and "giới hạn" in limited.text
    detail = c.get(f"/org/{org}")
    renamed = c.post(f"/org/{org}/rename", data={"csrf": csrf(detail), "name": "Tên khác"})
    assert renamed.status_code == 409 and "giới hạn" in renamed.text


def test_nc_174_06_cli_reset_totp(ctx):  # noqa: F811
    c = client()
    assert login(c, totp=code(ctx["secret"])).status_code == 303
    key = platform_auth.key_from_env()
    _, uri = platform_admin.reset_totp(ctx["engine"], email=EMAIL, key=key)
    b32 = parse_qs(urlparse(uri).query)["secret"][0]
    fresh = base64.b32decode(b32 + "=" * (-len(b32) % 8))
    assert fresh != ctx["secret"]
    assert c.get("/").headers["location"] == "/login"  # every session ended
    assert login(client(), totp=code(ctx["secret"], 1)).status_code == 401  # the old secret is dead
    assert login(client(), totp=code(fresh)).status_code == 303
    with ctx["engine"].connect() as db:
        assert "platform.admin_reset_totp" in db.execute(text("SELECT action FROM platform_audit_events WHERE admin_id=:a"),
                                                         {"a": ctx["admin_id"]}).scalars().all()
    with pytest.raises(platform_admin.AdminError):
        platform_admin.reset_totp(ctx["engine"], email="khong-co@admin169.invalid", key=key)

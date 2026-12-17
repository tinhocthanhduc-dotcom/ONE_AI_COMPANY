"""ONE-108 (#237): sessions are issued and changed only through SECURITY DEFINER functions; one_app cannot forge one."""
import os
import secrets

import pytest
from fastapi.testclient import TestClient
from main import _buckets, app, digest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401  (fixture)


@pytest.fixture
def engines(context):  # noqa: F811
    app_engine = create_engine(os.environ["DATABASE_URL"])
    auth_engine = create_engine(os.environ["AUTH_DATABASE_URL"])
    yield app_engine, auth_engine
    app_engine.dispose()
    auth_engine.dispose()


def denied(engine, sql, params=None):
    with pytest.raises(DBAPIError, match="permission denied"), engine.begin() as c:
        c.execute(text(sql), params or {})


def test_nc_108_01_one_app_cannot_forge_or_read_sessions(context, engines):  # noqa: F811
    """The exploit of #237: one_app inserting a session for an owner with a token of its choice. Now refused."""
    app_engine, _ = engines
    token = secrets.token_urlsafe(32)
    params = {"u": context["owner"], "o": context["a"], "h": digest(token)}
    denied(app_engine, """INSERT INTO sessions(id,user_id,active_organization_id,token_hash,expires_at)
      VALUES (gen_random_uuid(),:u,:o,:h,now()+interval '1 hour')""", params)
    denied(app_engine, "UPDATE sessions SET expires_at=now()+interval '1 year'")
    denied(app_engine, "SELECT token_hash FROM sessions")
    # Issuing and the password hashes belong to one_auth only.
    denied(app_engine, "SELECT session_issue(:h,:u,:o,12)", params)
    denied(app_engine, "SELECT * FROM auth_login_lookup(:e)", {"e": context["email_owner"]})
    denied(app_engine, "SELECT auth_session_actor(:h)", params)
    client = TestClient(app, base_url="https://testserver")
    client.cookies.set("one_session", token)
    assert client.get("/me").status_code == 401


def test_nc_108_02_one_auth_only_reads_hashes_and_issues(context, engines):  # noqa: F811
    _, auth_engine = engines
    with auth_engine.connect() as c:
        assert c.scalar(text("SELECT current_user")) == "one_auth"
        role = c.execute(text("SELECT rolsuper, rolbypassrls, rolcreaterole FROM pg_roles WHERE rolname='one_auth'")).one()
        assert tuple(role) == (False, False, False)
        for table in ("sessions", "users", "user_credentials", "memberships", "organizations", "audit_events"):
            for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                assert not c.scalar(text("SELECT has_table_privilege('one_auth', :t, :p)"), {"t": table, "p": privilege})
        for fn in ("session_touch(bytea)", "session_revoke(bytea)", "session_switch_org(bytea,uuid)",
                   "membership_update(bytea,uuid,text,text)", "staff_account_emails(bytea)"):
            assert not c.scalar(text("SELECT has_function_privilege('one_auth', :f, 'EXECUTE')"), {"f": fn})
    base = {"u": context["owner"], "o": context["a"], "h": digest(secrets.token_urlsafe(32))}
    cases = [({"h": b"short"}, "session:hash"), ({"hours": 0}, "session:hours"), ({"hours": 169}, "session:hours"),
             ({"o": context["b"]}, "session:member"), ({"u": context["b"]}, "session:member")]
    for change, reason in cases:
        params = base | {"hours": 12} | change
        with pytest.raises(DBAPIError, match=reason), auth_engine.begin() as c:
            c.execute(text("SELECT session_issue(:h,:u,:o,:hours)"), params)
    # A suspended membership cannot get a session.
    with context["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET status='suspended' WHERE id=:m"), {"m": context["member_viewer"]})
    with pytest.raises(DBAPIError, match="session:member"), auth_engine.begin() as c:
        c.execute(text("SELECT session_issue(:h,:u,:o,12)"), base | {"u": context["viewer"]})


def test_nc_108_03_login_needs_its_own_role(context, monkeypatch):  # noqa: F811
    """No AUTH_DATABASE_URL: login refuses (503), it never falls back to one_app."""
    monkeypatch.delenv("AUTH_DATABASE_URL")
    response = context["client"].post("/auth/login", json={"email": context["email_owner"], "password": context["password"]})
    assert response.status_code == 503
    with context["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM sessions WHERE user_id=:u"), {"u": context["owner"]}) == 0


def test_nc_108_04_login_touch_logout_switch(context):  # noqa: F811
    client = sign_in(context)
    hashed = digest(client.cookies.get("one_session"))
    with context["admin"].connect() as c:
        row = c.execute(text("SELECT user_id, active_organization_id, expires_at - created_at AS span FROM sessions WHERE token_hash=:h"),
                        {"h": hashed}).one()
    assert (row.user_id, row.active_organization_id) == (context["owner"], context["a"])
    assert client.get("/me").status_code == 200
    with context["admin"].connect() as c:
        assert c.scalar(text("SELECT last_seen_at IS NOT NULL FROM sessions WHERE token_hash=:h"), {"h": hashed})
    # Not a member of B: refused, session unchanged.
    assert client.post("/auth/switch-org", json={"organization_id": str(context["b"])}).status_code == 403
    with context["admin"].begin() as c:
        c.execute(text("INSERT INTO memberships(id,organization_id,user_id,role,status) VALUES (gen_random_uuid(),:b,:o,'viewer','active')"),
                  {"b": context["b"], "o": context["owner"]})
    assert client.post("/auth/switch-org", json={"organization_id": str(context["b"])}).status_code == 200
    me = client.get("/me").json()
    assert me["organization_id"] == str(context["b"]) and me["role"] == "viewer"
    assert client.post("/auth/logout").status_code == 200
    with context["admin"].connect() as c:
        assert c.scalar(text("SELECT revoked_at IS NOT NULL FROM sessions WHERE token_hash=:h"), {"h": hashed})
    client.cookies.set("one_session", "x")
    assert client.get("/me").status_code == 401


def test_nc_108_05_one_app_cannot_make_itself_owner_elsewhere(context, engines):  # noqa: F811
    """Review #351 M1: with write access to memberships, a hijacked one_app added its own user as owner of org B and
    switched its session there. memberships is now read-only for one_app; changes go through membership_update."""
    app_engine, _ = engines
    viewer = TestClient(app, base_url="https://testserver")
    assert viewer.post("/auth/login", json={"email": context["email_viewer"], "password": context["password"]}).status_code == 200
    mine = digest(viewer.cookies.get("one_session"))
    for org in (context["a"], context["b"]):
        with pytest.raises(DBAPIError, match="permission denied"), tenant_transaction(app_engine, TenantContext(org)) as c:
            c.execute(text("""INSERT INTO memberships(id, organization_id, user_id, role, status)
              VALUES (gen_random_uuid(), :o, :u, 'owner', 'active')"""), {"o": org, "u": context["viewer"]})
    with pytest.raises(DBAPIError, match="permission denied"), tenant_transaction(app_engine, TenantContext(context["a"])) as c:
        c.execute(text("UPDATE memberships SET role='owner' WHERE id=:m"), {"m": context["member_viewer"]})
    with pytest.raises(DBAPIError, match="permission denied"), tenant_transaction(app_engine, TenantContext(context["a"])) as c:
        c.execute(text("DELETE FROM memberships WHERE id=:m"), {"m": context["member_owner"]})
    # Through the function: a viewer session cannot raise itself, nor act in another tenant.
    with pytest.raises(DBAPIError, match="membership:forbidden"), tenant_transaction(app_engine, TenantContext(context["a"])) as c:
        c.execute(text("SELECT * FROM membership_update(:s, :m, 'owner', NULL)"), {"s": mine, "m": context["member_viewer"]})
    with pytest.raises(DBAPIError, match="membership:not_found"), tenant_transaction(app_engine, TenantContext(context["b"])) as c:
        c.execute(text("SELECT * FROM membership_update(:s, :m, 'owner', NULL)"), {"s": mine, "m": context["member_viewer"]})
    with app_engine.begin() as c:
        assert c.scalar(text("SELECT session_switch_org(:h, :o)"), {"h": mine, "o": context["b"]}) is False
    me = viewer.get("/me").json()
    assert me["organization_id"] == str(context["a"]) and me["role"] == "viewer"
    viewer.close()


def test_nc_108_08_membership_rules_and_suspend_revokes(context):  # noqa: F811
    owner = sign_in(context)
    viewer = TestClient(app, base_url="https://testserver")
    assert viewer.post("/auth/login", json={"email": context["email_viewer"], "password": context["password"]}).status_code == 200
    member = context["member_viewer"]
    # Last owner cannot step down; nobody changes their own role.
    assert owner.patch(f"/org/memberships/{context['member_owner']}", json={"role": "admin"}).status_code in (403, 409)
    assert owner.patch(f"/org/memberships/{context['member_owner']}", json={"status": "suspended"}).status_code == 409
    # An admin cannot touch the owner nor make an owner.
    with context["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='admin' WHERE id=:m"), {"m": member})
    assert viewer.patch(f"/org/memberships/{context['member_owner']}", json={"status": "suspended"}).status_code == 403
    assert viewer.patch(f"/org/memberships/{member}", json={"role": "owner"}).status_code == 403
    assert viewer.patch(f"/org/memberships/{member}", json={"role": "viewer"}).status_code == 403  # own role
    # Owner suspends the member: the member's sessions end at once.
    r = owner.patch(f"/org/memberships/{member}", json={"status": "suspended"})
    assert r.status_code == 200 and r.json() == {"id": str(member), "role": "admin", "status": "suspended"}
    with context["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM sessions WHERE user_id=:u AND revoked_at IS NULL"), {"u": context["viewer"]}) == 0
        event = c.execute(text("""SELECT metadata FROM audit_events WHERE organization_id=:a AND action='membership.update'
          ORDER BY created_at DESC LIMIT 1"""), {"a": context["a"]}).scalar()
    assert event == {"role": ["admin", "admin"], "status": ["active", "suspended"]}
    assert viewer.get("/me").status_code == 401
    assert owner.patch(f"/org/memberships/{context['foreign_unit']}", json={"status": "active"}).status_code == 404
    viewer.close()


def test_nc_108_06_touch_and_revoke_need_the_token(context, engines):  # noqa: F811
    """Touch/revoke/switch act on the hash given; a guessed hash changes nothing."""
    app_engine, _ = engines
    client = sign_in(context)
    with app_engine.begin() as c:
        assert c.scalar(text("SELECT session_revoke(:h)"), {"h": digest("guess")}) is False
        assert c.scalar(text("SELECT session_switch_org(:h, :o)"), {"h": digest("guess"), "o": context["a"]}) is False
    assert client.get("/me").status_code == 200


def test_provision_auth_role(context):  # noqa: F811
    import provision_auth
    from main import engine
    admin = context["admin"]
    assert provision_auth.provision(admin, "local_auth_only") == "updated"
    with pytest.raises(ValueError, match="ONE_AUTH_PASSWORD must be at least 12"):
        provision_auth.provision(admin, "short")
    with pytest.raises(ValueError, match="superuser"):
        provision_auth.provision(engine(), "local_auth_only")
    assert make_url(os.environ["AUTH_DATABASE_URL"]).username == "one_auth"
    _buckets.clear()

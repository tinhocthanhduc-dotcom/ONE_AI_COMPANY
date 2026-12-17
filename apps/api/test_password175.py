"""ONE-175 (ADR-0008 PR 3d): a signed-in person changes their own password; hashes stay with one_auth."""
import os
import secrets

import pytest
from fastapi.testclient import TestClient
from main import _buckets, app, digest, hasher
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from test_auth import context, sign_in  # noqa: F401  (fixture)

NEW = "new-synthetic-password-456"


@pytest.fixture
def engines(context):  # noqa: F811
    app_engine = create_engine(os.environ["DATABASE_URL"])
    auth_engine = create_engine(os.environ["AUTH_DATABASE_URL"])
    yield app_engine, auth_engine
    app_engine.dispose()
    auth_engine.dispose()


def login(ctx, password, email=None):
    client = TestClient(app, base_url="https://testserver")
    r = client.post("/auth/login", json={"email": email or ctx["email_owner"], "password": password})
    return client, r.status_code


def change(client, current, new):
    return client.post("/auth/password", json={"current_password": current, "new_password": new})


def test_nc_175_01_change_ends_other_sessions_keeps_this_one(context):  # noqa: F811
    me, _ = login(context, context["password"])
    other, _ = login(context, context["password"])
    assert change(me, context["password"], NEW).status_code == 200
    assert me.get("/me").status_code == 200
    assert other.get("/me").status_code == 401
    assert login(context, context["password"])[1] == 401
    assert login(context, NEW)[1] == 200
    with context["admin"].connect() as c:
        row = c.execute(text("SELECT actor_id, metadata FROM audit_events WHERE organization_id=:a AND action='auth.password_change'"),
                        {"a": context["a"]}).one()
        assert row.actor_id == context["owner"] and row.metadata == {}
        stored = c.scalar(text("SELECT password_hash FROM user_credentials WHERE user_id=:u"), {"u": context["owner"]})
    assert stored.startswith("$argon2id$") and hasher.verify(stored, NEW)
    # The viewer's password is untouched.
    assert login(context, context["password"], context["email_viewer"])[1] == 200


def test_nc_175_02_wrong_current_weak_or_same_password_refused(context):  # noqa: F811
    me, _ = login(context, context["password"])
    assert change(me, "not-the-password", NEW).status_code == 400
    assert change(me, context["password"], "short").status_code == 422
    assert change(me, context["password"], context["password"]).status_code == 422
    assert me.post("/auth/password", json={"current_password": context["password"], "new_password": NEW, "x": 1}).status_code == 422
    with context["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM audit_events WHERE organization_id=:a AND action='auth.password_change_failed'"),
                        {"a": context["a"]}) == 1
    assert login(context, context["password"])[1] == 200
    anonymous = TestClient(app, base_url="https://testserver")
    assert change(anonymous, context["password"], NEW).status_code == 401


def test_nc_175_03_five_tries_an_hour(context):  # noqa: F811
    me, _ = login(context, context["password"])
    for _ in range(5):
        assert change(me, "not-the-password", NEW).status_code == 400
    assert change(me, context["password"], NEW).status_code == 429
    _buckets.clear()


def test_nc_175_04_allowed_in_suspended_organization(context):  # noqa: F811
    me, _ = login(context, context["password"])
    with context["admin"].begin() as c:
        c.execute(text("UPDATE organizations SET status='suspended' WHERE id=:a"), {"a": context["a"]})
    assert me.post("/org/business-units", json={"name": "x"}).status_code == 403
    assert change(me, context["password"], NEW).status_code == 200


def test_nc_175_05_hashes_only_through_one_auth(context, engines):  # noqa: F811
    app_engine, auth_engine = engines
    token = secrets.token_urlsafe(32)
    with auth_engine.begin() as c:
        c.execute(text("SELECT session_issue(:h,:u,:o,1)"), {"h": digest(token), "u": context["owner"], "o": context["a"]})
    for sql in ("SELECT * FROM auth_password_lookup(:h)", "SELECT auth_password_change(:h, 'x', '$argon2id$x')"):
        with pytest.raises(DBAPIError, match="permission denied"), app_engine.begin() as c:
            c.execute(text(sql), {"h": digest(token)})
    with auth_engine.connect() as c:
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            assert not c.scalar(text("SELECT has_table_privilege('one_auth', 'user_credentials', :p)"), {"p": privilege})
        assert c.execute(text("SELECT user_id FROM auth_password_lookup(:h)"), {"h": digest(token)}).scalar() == context["owner"]


def test_nc_175_06_database_rules(context, engines):  # noqa: F811
    _, auth_engine = engines
    token = secrets.token_urlsafe(32)
    h = digest(token)
    with auth_engine.begin() as c:
        c.execute(text("SELECT session_issue(:h,:u,:o,1)"), {"h": h, "u": context["owner"], "o": context["a"]})
        current = c.execute(text("SELECT password_hash FROM auth_password_lookup(:h)"), {"h": h}).scalar()
    good = hasher.hash(NEW)
    cases = [({"h": b"short"}, "password:session"), ({"h": digest("unknown")}, "password:session"),
             ({"n": "plain-text"}, "password:hash"), ({"n": "$argon2i$v=19$x"}, "password:hash"),
             ({"e": "$argon2id$stale"}, "password:changed")]
    for change_, reason in cases:
        params = {"h": h, "e": current, "n": good} | change_
        with pytest.raises(DBAPIError, match=reason), auth_engine.begin() as c:
            c.execute(text("SELECT auth_password_change(:h, :e, :n)"), params)
    # A revoked session, or a suspended membership, can neither read the hash nor change it.
    with context["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET status='suspended' WHERE id=:m"), {"m": context["member_owner"]})
    for sql in ("SELECT * FROM auth_password_lookup(:h)", "SELECT auth_password_change(:h, :e, :n)"):
        with pytest.raises(DBAPIError, match="password:session"), auth_engine.begin() as c:
            c.execute(text(sql), {"h": h, "e": current, "n": good})
    with context["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET status='active' WHERE id=:m"), {"m": context["member_owner"]})
        c.execute(text("UPDATE sessions SET revoked_at=now() WHERE token_hash=:h"), {"h": h})
    with pytest.raises(DBAPIError, match="password:session"), auth_engine.begin() as c:
        c.execute(text("SELECT * FROM auth_password_lookup(:h)"), {"h": h})

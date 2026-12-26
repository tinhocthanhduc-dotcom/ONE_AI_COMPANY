"""Defensive integration cases; TEST_ADMIN_DATABASE_URL is an isolated test DB."""
import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from main import _buckets, app, hasher
from sqlalchemy import create_engine, text


@pytest.fixture
def context():
    admin = create_engine(os.environ["TEST_ADMIN_DATABASE_URL"])
    a, b, owner, viewer, member_owner, member_viewer, foreign_unit = (uuid4() for _ in range(7))
    email_owner, email_viewer = f"{owner}@example.invalid", f"{viewer}@example.invalid"
    password = "synthetic-password-123"
    with admin.begin() as c:
        c.execute(text("INSERT INTO organizations(id,name,slug,status) VALUES (:a,'A',:sa,'active'),(:b,'B',:sb,'active')"), {"a": a, "b": b, "sa": str(a), "sb": str(b)})
        c.execute(text("INSERT INTO users(id,email,display_name,status) VALUES (:o,:eo,'Owner','active'),(:v,:ev,'Viewer','active')"), {"o": owner, "v": viewer, "eo": email_owner, "ev": email_viewer})
        c.execute(text("INSERT INTO user_credentials(user_id,password_hash) VALUES (:o,:h),(:v,:h)"), {"o": owner, "v": viewer, "h": hasher.hash(password)})
        c.execute(text("INSERT INTO memberships(id,organization_id,user_id,role,status) VALUES (:mo,:a,:o,'owner','active'),(:mv,:a,:v,'viewer','active')"), {"mo": member_owner, "mv": member_viewer, "a": a, "o": owner, "v": viewer})
        c.execute(text("INSERT INTO business_units(id,organization_id,name,status) VALUES (:id,:org,'foreign','active')"), {"id": foreign_unit, "org": b})
    _buckets.clear()
    client = TestClient(app, base_url="https://testserver")
    data = locals()
    yield data
    client.close()
    with admin.begin() as c:
        # Superuser-only teardown of append-only tables in the isolated test database.
        for table in ("process_switches", "effect_assignments", "effect_settings", "outbound_actions", "approvals", "policy_versions", "agents",
                      "audit_events"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a,:b)"), {"a": a, "b": b})
        c.execute(text("DELETE FROM sessions WHERE user_id IN (:o,:v)"), {"o": owner, "v": viewer})
        c.execute(text("DELETE FROM memberships WHERE organization_id IN (:a,:b)"), {"a": a, "b": b})
        c.execute(text("DELETE FROM business_units WHERE organization_id IN (:a,:b)"), {"a": a, "b": b})
        c.execute(text("DELETE FROM user_credentials WHERE user_id IN (:o,:v)"), {"o": owner, "v": viewer})
        c.execute(text("DELETE FROM users WHERE id IN (:o,:v)"), {"o": owner, "v": viewer})
        c.execute(text("DELETE FROM organizations WHERE id IN (:a,:b)"), {"a": a, "b": b})
    admin.dispose()


def sign_in(ctx, role="owner"):
    email = ctx["email_owner"] if role == "owner" else ctx["email_viewer"]
    response = ctx["client"].post("/auth/login", json={"email": email, "password": ctx["password"]})
    assert response.status_code == 200
    return ctx["client"]


def test_nc_003_01_no_token(context):
    assert context["client"].get("/me").status_code == 401


def test_nc_003_02_viewer_cannot_write(context, caplog):
    client = sign_in(context, "viewer")
    with caplog.at_level("INFO", logger="one.security"):
        assert client.post("/org/business-units", json={"name": "denied"}).status_code == 403
    assert "authorization_denied" in caplog.text
    assert client.get("/org/business-units").json() == []


def test_nc_003_03_admin_cannot_promote_owner(context):
    with context["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='admin' WHERE id=:id"), {"id": context["member_viewer"]})
    client = sign_in(context, "viewer")
    assert client.patch(f"/org/memberships/{context['member_viewer']}", json={"role": "owner"}).status_code == 403


def test_nc_003_04_other_tenant_not_found(context):
    foreign_membership = uuid4()
    with context["admin"].begin() as c:
        c.execute(text("INSERT INTO memberships(id,organization_id,user_id,role,status) VALUES (:id,:org,:user,'viewer','active')"), {"id": foreign_membership, "org": context["b"], "user": context["viewer"]})
    client = sign_in(context)
    assert client.patch(f"/org/memberships/{foreign_membership}", json={"status": "suspended"}).status_code == 404
    assert client.get("/org/business-units").json() == []


def test_nc_003_05_self_role_and_last_owner(context):
    client = sign_in(context)
    assert client.patch(f"/org/memberships/{context['member_owner']}", json={"role": "viewer"}).status_code == 409
    with context["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='owner' WHERE id=:id"), {"id": context["member_viewer"]})
    assert client.patch(f"/org/memberships/{context['member_owner']}", json={"role": "viewer"}).status_code == 403


def test_nc_003_06_expired_and_revoked(context):
    client = sign_in(context)
    with context["admin"].begin() as c:
        c.execute(text("UPDATE sessions SET expires_at=now()-interval '1 second' WHERE user_id=:u"), {"u": context["owner"]})
    assert client.get("/me").status_code == 401
    sign_in(context)
    assert client.post("/auth/logout").status_code == 200
    assert client.get("/me").status_code == 401


def test_nc_003_07_membership_suspended(context):
    client = sign_in(context, "viewer")
    with context["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET status='suspended' WHERE id=:id"), {"id": context["member_viewer"]})
    assert client.get("/me").status_code == 403


def test_nc_003_08_limits(context):
    client = context["client"]
    assert client.post("/auth/login", content=b"x" * 65537).status_code == 413
    for _ in range(10):
        assert client.post("/auth/login", json={"email": "fake@example.invalid", "password": "fake"}).status_code == 401
    assert client.post("/auth/login", json={"email": "fake@example.invalid", "password": "fake"}).status_code == 429


def test_nc_003_09_tenant_input_ignored(context):
    client = sign_in(context)
    result = client.post(f"/org/business-units?organization_id={context['b']}", json={"name": "mine", "organization_id": str(context["b"])})
    assert result.status_code == 201
    with context["admin"].connect() as c:
        assert c.scalar(text("SELECT organization_id FROM business_units WHERE id=:id"), {"id": result.json()["id"]}) == context["a"]


def test_suspended_organization_read_only(context):
    client = sign_in(context)
    with context["admin"].begin() as c:
        c.execute(text("UPDATE organizations SET status='suspended' WHERE id=:id"), {"id": context["a"]})
    assert client.get("/org/business-units").status_code == 200
    assert client.post("/org/business-units", json={"name": "denied"}).status_code == 403


def test_concurrent_owner_changes_keep_an_owner(context):
    with context["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='owner' WHERE id=:id"), {"id": context["member_viewer"]})
    first = sign_in(context)
    second = TestClient(app, base_url="https://testserver")
    try:
        assert second.post("/auth/login", json={"email": context["email_viewer"], "password": context["password"]}).status_code == 200
        with ThreadPoolExecutor(max_workers=2) as pool:
            one = pool.submit(first.patch, f"/org/memberships/{context['member_viewer']}", json={"role": "viewer"})
            two = pool.submit(second.patch, f"/org/memberships/{context['member_owner']}", json={"role": "viewer"})
            assert sorted((one.result().status_code, two.result().status_code)) == [200, 403]
        with context["admin"].connect() as c:
            assert c.scalar(text("SELECT count(*) FROM memberships WHERE organization_id=:org AND role='owner' AND status='active'"), {"org": context["a"]}) == 1
    finally:
        second.close()


def test_sensitive_values_not_in_response_or_log(context, caplog):
    with caplog.at_level("INFO", logger="one.security"):
        client = sign_in(context)
        token = client.cookies.get("one_session")
        response = client.get("/me")
        bad = client.post("/auth/login", json={"email": context["email_owner"], "password": "bad"})
        for value in (token, context["password"], context["email_owner"]):
            assert value not in response.text + bad.text + caplog.text


def test_bearer_session(context):
    client = sign_in(context)
    token = client.cookies.get("one_session")
    client.cookies.clear()
    assert client.get("/me", headers={"Authorization": f"Bearer {token}"}).status_code == 200


def test_undeclared_endpoint_denied(context):
    @app.get("/test-unmarked")
    def unmarked():
        return {"should_not": "execute"}
    try:
        assert context["client"].get("/test-unmarked").status_code == 403
    finally:
        app.router.routes.pop()


def test_owner_role_cannot_write_through_auth_policies(context):
    owner = create_engine(os.environ["MIGRATION_DATABASE_URL"])
    try:
        with owner.begin() as c:
            assert c.scalar(text("SELECT count(*) FROM memberships WHERE organization_id=:a"), {"a": context["a"]}) == 2
            assert c.execute(text("UPDATE memberships SET role='viewer' WHERE organization_id=:a"), {"a": context["a"]}).rowcount == 0
    finally:
        owner.dispose()


def test_rate_limit_table_full_does_not_lock_out_new_keys(context, monkeypatch):
    import main

    _buckets.clear()
    for i in range(10000):
        main.allowed(("flood", i), 5)
    assert main.allowed(("login-ip", "203.0.113.7"), 5) is True
    assert len(_buckets) <= 10000

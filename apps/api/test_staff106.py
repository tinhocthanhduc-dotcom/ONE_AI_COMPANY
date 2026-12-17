"""ONE-106: the owner adds, locks and resets staff accounts on the web; open cases with nobody are given in bulk."""
import logging

import pytest
from fastapi.testclient import TestClient
from main import _buckets, app, digest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_ledger import as_role

PASSWORD = "nhan-vien-mat-khau-1"


@pytest.fixture
def actx(context):  # noqa: F811
    context["made"] = []
    yield context
    with context["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("app_outbox", "collection_subjects", "case_events", "cases", "staff_profiles"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), context)
        users = c.execute(text("SELECT id FROM users WHERE email LIKE '%@staff106.invalid'")).scalars().all()
        if users:
            c.execute(text("DELETE FROM sessions WHERE user_id = ANY(:u)"), {"u": users})
            c.execute(text("DELETE FROM memberships WHERE user_id = ANY(:u)"), {"u": users})
            c.execute(text("DELETE FROM user_credentials WHERE user_id = ANY(:u)"), {"u": users})
            c.execute(text("DELETE FROM users WHERE id = ANY(:u)"), {"u": users})


def add(client, email, **extra):
    body = {"email": email, "name": "Nhân viên A", "department": "sales", "password": PASSWORD} | extra
    return client.post("/org/staff/accounts", json=body)


def login(email, password=PASSWORD):
    client = TestClient(app, base_url="https://testserver")
    r = client.post("/auth/login", json={"email": email, "password": password})
    return client, r.status_code


def audit(ctx, action):
    with ctx["admin"].connect() as c:
        return [dict(r) for r in c.execute(text("""SELECT actor_id, target_id, metadata FROM audit_events
          WHERE organization_id=:a AND action=:x ORDER BY created_at"""), {"a": ctx["a"], "x": action}).mappings()]


def test_nc_106_01_owner_adds_account_staff_signs_in(actx, caplog):
    owner = sign_in(actx)
    with caplog.at_level(logging.DEBUG):
        r = add(owner, " NV.Ban@Staff106.invalid ")
    assert r.status_code == 201, r.text
    user_id = r.json()["user_id"]
    assert PASSWORD not in caplog.text
    staff, status = login("nv.ban@staff106.invalid")
    assert status == 200 and staff.get("/org/my/cases").status_code == 200
    assert staff.get("/org/staff").status_code == 403  # operator, not admin
    people = {p["user_id"]: p for p in owner.get("/org/staff").json()["staff"]}
    assert people[user_id]["email"] == "nv.ban@staff106.invalid" and people[user_id]["department"] == "sales"
    assert people[user_id]["role"] == "operator"
    events = audit(actx, "staff.account_add")
    assert len(events) == 1 and events[0]["actor_id"] == actx["owner"] and str(events[0]["target_id"]) == user_id
    assert events[0]["metadata"] == {"via": "web", "role": "operator", "department": "sales"}
    with actx["admin"].connect() as c:
        assert PASSWORD not in str(c.execute(text("SELECT metadata FROM audit_events WHERE organization_id=:a"),
                                             {"a": actx["a"]}).all())
        assert c.scalar(text("SELECT password_hash FROM user_credentials WHERE user_id=:u"), {"u": user_id}).startswith(
            "$argon2id$")
    # The same e-mail is never reused, in any case.
    assert add(owner, "NV.BAN@staff106.invalid").status_code == 409


def test_nc_106_02_only_owner_and_never_owner_role(actx):
    owner = sign_in(actx)
    assert add(owner, "x1@staff106.invalid", role="owner").status_code == 422
    assert add(owner, "x1@staff106.invalid", department="owner").status_code == 422
    assert add(owner, "khong-hop-le", ).status_code == 422
    assert add(owner, "x1@staff106.invalid", password="ngan").status_code == 422
    assert add(owner, "x1@staff106.invalid", extra="1").status_code == 422
    for role in ("admin", "operator", "viewer"):
        client = as_role(actx, role)
        assert add(client, f"{role}@staff106.invalid").status_code == 403
    sign_in(actx)
    r = add(owner, "quanly@staff106.invalid", role="admin", department=None)
    assert r.status_code == 201 and r.json()["role"] == "admin"
    with actx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM users WHERE email LIKE '%@staff106.invalid'")) == 1


def refused(engine, org, sql, params, match):
    with pytest.raises(DBAPIError, match=match), tenant_transaction(engine, TenantContext(org)) as c:
        c.execute(text(sql), params)


def session_hash(client):
    """sha256 of the client's session cookie, as the API passes it to the database (ONE-108)."""
    return digest(client.cookies.get("one_session"))


def test_nc_106_03_database_refuses_non_owner_actor(actx):
    """Negative control at the database: one_app calling the functions for a non-owner session, a session of another
    tenant, a made-up session, or without a tenant. Since ONE-108 the actor is a session, not a user id one_app chooses."""
    viewer_client = TestClient(app, base_url="https://testserver")
    assert viewer_client.post("/auth/login", json={"email": actx["email_viewer"], "password": actx["password"]}).status_code == 200
    viewer = session_hash(viewer_client)
    owner = session_hash(sign_in(actx))
    app_engine = create_engine(actx["admin"].url.set(username="one_app", password="local_app_only"))
    try:
        calls = ["SELECT staff_account_create(:actor, 'y@staff106.invalid', 'Y', '$argon2id$x', 'operator')",
                 "SELECT staff_password_set(:actor, :user, '$argon2id$x')",
                 "SELECT * FROM staff_account_emails(:actor)"]
        for sql in calls:
            refused(app_engine, actx["a"], sql, {"actor": viewer, "user": actx["viewer"]}, "staff:forbidden")
            # The owner's session is in org A: it is no owner's session in org B.
            refused(app_engine, actx["b"], sql, {"actor": owner, "user": actx["viewer"]}, "staff:forbidden")
            # The owner's user id is no longer enough (the pre-ONE-108 way): a made-up token hash is refused.
            refused(app_engine, actx["a"], sql, {"actor": digest("made-up"), "user": actx["viewer"]}, "staff:forbidden")
            refused(app_engine, actx["a"], sql, {"actor": actx["owner"].bytes, "user": actx["viewer"]}, "staff:forbidden")
        refused(app_engine, actx["a"], "SELECT staff_account_create(:o, 'y@staff106.invalid', 'Y', 'plain', 'operator')",
                {"o": owner}, "staff:hash")
        refused(app_engine, actx["a"], "SELECT staff_account_create(:o, 'y@staff106.invalid', 'Y', '$argon2id$x', 'owner')",
                {"o": owner}, "staff:role")
        # A revoked owner session is refused too.
        with actx["admin"].begin() as c:
            c.execute(text("UPDATE sessions SET revoked_at=now() WHERE token_hash=:h"), {"h": owner})
        refused(app_engine, actx["a"], "SELECT * FROM staff_account_emails(:actor)", {"actor": owner}, "staff:forbidden")
        with app_engine.connect() as c, pytest.raises(DBAPIError):  # one_app still cannot write users directly
            c.execute(text("INSERT INTO users(id,email,display_name,status) VALUES (gen_random_uuid(),'z','z','active')"))
    finally:
        app_engine.dispose()
        viewer_client.close()


def test_nc_106_04_lock_revokes_and_releases_cases_unlock(actx):
    owner = sign_in(actx)
    user_id = add(owner, "khoa@staff106.invalid").json()["user_id"]
    staff, _ = login("khoa@staff106.invalid")
    case = owner.post("/org/cases", json={"process": "manual", "title": "Gọi khách", "department": "sales",
                                          "assignee": {"type": "user", "id": user_id}}).json()["id"]
    r = owner.post(f"/org/staff/{user_id}/status", json={"status": "suspended"})
    assert r.status_code == 200 and r.json()["cases_released"] == 1
    assert staff.get("/org/my/cases").status_code in (401, 403)
    assert login("khoa@staff106.invalid")[1] == 401
    with actx["admin"].connect() as c:
        assert c.scalar(text("SELECT assignee_type FROM cases WHERE id=:id"), {"id": case}) is None
        assert c.scalar(text("SELECT count(*) FROM sessions WHERE user_id=:u AND revoked_at IS NULL"), {"u": user_id}) == 0
    assert audit(actx, "staff.account_status")[0]["metadata"] == {"status": ["active", "suspended"], "cases_released": 1}
    assert owner.post(f"/org/staff/{user_id}/status", json={"status": "active"}).status_code == 200
    assert login("khoa@staff106.invalid")[1] == 200
    # Never the owner, never oneself, never another tenant's person; admins cannot lock.
    assert owner.post(f"/org/staff/{actx['owner']}/status", json={"status": "suspended"}).status_code == 403
    with actx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='owner' WHERE id=:m"), {"m": actx["member_viewer"]})
    assert owner.post(f"/org/staff/{actx['viewer']}/status", json={"status": "suspended"}).status_code == 404
    admin = as_role(actx, "admin")
    assert admin.post(f"/org/staff/{user_id}/status", json={"status": "suspended"}).status_code == 403
    assert admin.post(f"/org/staff/{user_id}/password", json={"password": PASSWORD + "x"}).status_code == 403


def test_nc_106_05_reset_password(actx):
    owner = sign_in(actx)
    user_id = add(owner, "doimk@staff106.invalid").json()["user_id"]
    staff, _ = login("doimk@staff106.invalid")
    assert owner.post(f"/org/staff/{user_id}/password", json={"password": "ngan"}).status_code == 422
    assert owner.post(f"/org/staff/{user_id}/password", json={"password": "mat-khau-moi-123"}).status_code == 200
    assert staff.get("/org/my/cases").status_code == 401  # every session revoked
    assert login("doimk@staff106.invalid")[1] == 401
    assert login("doimk@staff106.invalid", "mat-khau-moi-123")[1] == 200
    assert audit(actx, "staff.password_reset")[0]["metadata"] == {"via": "web"}
    # A person who also belongs to another organization: the owner here cannot take the account over.
    with actx["admin"].begin() as c:
        c.execute(text("""INSERT INTO memberships(id,organization_id,user_id,role,status)
          VALUES (gen_random_uuid(), :b, :u, 'operator', 'active')"""), {"b": actx["b"], "u": user_id})
    assert owner.post(f"/org/staff/{user_id}/password", json={"password": "mat-khau-khac-123"}).status_code == 409
    assert login("doimk@staff106.invalid", "mat-khau-moi-123")[1] == 200
    assert owner.post(f"/org/staff/{actx['owner']}/password", json={"password": "mat-khau-khac-123"}).status_code == 403


def test_nc_106_06_assign_open_by_department_and_load(actx):
    owner = sign_in(actx)
    a = add(owner, "ban1@staff106.invalid").json()["user_id"]
    b = add(owner, "ban2@staff106.invalid").json()["user_id"]
    ids = [owner.post("/org/cases", json={"process": "manual", "title": f"Việc {i}", "department": dept}).json()["id"]
           for i, dept in enumerate(["sales", "sales", "sales", "finance"])]
    body = owner.get("/org/staff").json()
    assert {u["department"]: u["count"] for u in body["unassigned"]} == {"sales": 3, "finance": 1}
    operator = as_role(actx, "operator")
    assert operator.post("/org/staff/assign-open").status_code == 403
    sign_in(actx)
    r = owner.post("/org/staff/assign-open")
    assert r.status_code == 200 and r.json() == {"assigned": 3, "left": 1}
    with actx["admin"].connect() as c:
        who = [c.scalar(text("SELECT assignee_id FROM cases WHERE id=:id"), {"id": i}) for i in ids]
    assert sorted(str(w) for w in who[:3]).count(a) + sorted(str(w) for w in who[:3]).count(b) == 3
    assert {str(w) for w in who[:3]} == {a, b} and who[3] is None
    assert audit(actx, "case.bulk_assign")[0]["metadata"] == {"assigned": 3, "left": 1}
    assert len(audit(actx, "case.assign")) == 3


def test_staff106_rate_limit(actx):
    owner = sign_in(actx)
    _buckets.clear()
    for i in range(30):
        assert add(owner, f"r{i}@staff106.invalid", password="x").status_code == 422
    assert add(owner, "r99@staff106.invalid").status_code == 429


def test_nc_108_07_lock_unlock_rate_limit(actx):
    """Low #236: lock/unlock share the 30-per-hour limit of account changes."""
    owner = sign_in(actx)
    user_id = add(owner, "gioihan@staff106.invalid").json()["user_id"]
    _buckets.clear()
    for i in range(30):
        status = "suspended" if i % 2 == 0 else "active"
        assert owner.post(f"/org/staff/{user_id}/status", json={"status": status}).status_code == 200
    assert owner.post(f"/org/staff/{user_id}/status", json={"status": "suspended"}).status_code == 429
    assert add(owner, "sau@staff106.invalid").status_code == 429

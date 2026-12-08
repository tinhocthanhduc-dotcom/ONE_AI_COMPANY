"""ONE-005 audit and approval cases against the isolated PostgreSQL test database."""
import json
import os
from uuid import UUID, uuid4

import pytest
from approvals import create_approval
from audit import record
from fastapi.testclient import TestClient
from main import app, engine
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_auth import context as auth_context

context = auth_context
PAYLOAD = {"to": "customer@example.invalid", "subject": "Báo giá", "body": "Nội dung giả"}
# Any type a user may request; outbound.* is reserved for the system since ONE-061.
GENERIC = "test.generic"


def login(ctx, email):
    client = TestClient(app, base_url="https://testserver")
    assert client.post("/auth/login", json={"email": email, "password": ctx["password"]}).status_code == 200
    return client


@pytest.fixture
def actx(context):
    ctx = context
    agent = uuid4()
    with ctx["admin"].begin() as c:
        c.execute(text("INSERT INTO agents(id,organization_id,role_key,status) VALUES (:id,:org,'marketing','active')"), {"id": agent, "org": ctx["a"]})
    ctx["agent"] = agent
    ctx["owner_client"] = login(ctx, ctx["email_owner"])
    assert ctx["owner_client"].post("/org/policy-versions", json={"document": {"outbound": "approval_required"}}).status_code == 201
    task = ctx["owner_client"].post("/org/tasks", headers={"Idempotency-Key": str(uuid4())}, json={"title": "fake", "input": {}})
    ctx["task"] = task.json()["id"]
    yield ctx
    with ctx["admin"].begin() as c:
        for table in ("outbound_actions", "approvals", "policy_versions", "agents", "task_runs", "tasks"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a,:b)"), ctx)


def make_second_admin(ctx):
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='admin' WHERE id=:id"), {"id": ctx["member_viewer"]})
    return login(ctx, ctx["email_viewer"])


def request(client, ctx, action_type=GENERIC, payload=None):
    return client.post("/org/approvals", json={"task_id": ctx["task"], "action_type": action_type, "action_payload": payload or PAYLOAD})


def user_outbound(ctx, user, payload=None):
    """A user-requested outbound.email approval, as rows from before ONE-061 may still be (the API no longer makes them)."""
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        return dict(create_approval(c, ctx["a"], UUID(ctx["task"]), "outbound.email", payload or PAYLOAD,
                                    requested_by_type="user", requested_by=user, ttl_hours=72))


def app_db(org, sql, params):
    with tenant_transaction(engine(), TenantContext(org)) as c:
        return c.execute(text(sql), params)


def sqlstate(org, sql, params):
    with pytest.raises(DBAPIError) as error:
        app_db(org, sql, params)
    return error.value.orig.sqlstate


def audit_actions(ctx, org=None):
    with ctx["admin"].connect() as c:
        return [r[0] for r in c.execute(text("SELECT action FROM audit_events WHERE organization_id=:o ORDER BY created_at,id"), {"o": org or ctx["a"]})]


def test_nc_005_01_requester_cannot_approve_own_request(actx):
    approval = request(actx["owner_client"], actx).json()
    assert actx["owner_client"].post(f"/org/approvals/{approval['id']}/decide", json={"decision": "approved"}).status_code == 403
    assert actx["owner_client"].get(f"/org/approvals/{approval['id']}").json()["status"] == "pending"


def test_nc_005_02_agent_cannot_be_decider(actx):
    approval = request(actx["owner_client"], actx).json()
    state = sqlstate(actx["a"], "UPDATE approvals SET status='approved',decision='approved',decided_by=:agent,decided_at=now() WHERE id=:id",
                     {"agent": actx["agent"], "id": approval["id"]})
    assert state == "23503"


def test_nc_005_03_changed_content_invalidates_approval(actx):
    admin2 = make_second_admin(actx)
    approval = request(admin2, actx).json()
    assert actx["owner_client"].post(f"/org/approvals/{approval['id']}/decide", json={"decision": "approved"}).status_code == 200
    url = f"/org/approvals/{approval['id']}/check"
    assert actx["owner_client"].post(url, json={"action_type": GENERIC, "action_payload": PAYLOAD}).json() == {"valid": True}
    changed = {**PAYLOAD, "body": "Nội dung đã sửa sau khi duyệt"}
    assert actx["owner_client"].post(url, json={"action_type": GENERIC, "action_payload": changed}).json() == {"valid": False}
    assert actx["owner_client"].post(url, json={"action_type": "outbound.zalo", "action_payload": PAYLOAD}).json() == {"valid": False}


def test_nc_005_04_expired_or_policy_changed_is_invalid(actx):
    admin2 = make_second_admin(actx)
    check = {"action_type": GENERIC, "action_payload": PAYLOAD}
    expired = request(admin2, actx).json()
    with actx["admin"].begin() as c:
        # Test-only: skip triggers to simulate the passage of time.
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE approvals SET created_at=now()-interval '2 days', expires_at=now()-interval '1 hour' WHERE id=:id"), {"id": expired["id"]})
    assert actx["owner_client"].post(f"/org/approvals/{expired['id']}/decide", json={"decision": "approved"}).status_code == 409
    approved = request(admin2, actx).json()
    pending = request(admin2, actx, payload={**PAYLOAD, "subject": "khác"}).json()
    assert actx["owner_client"].post(f"/org/approvals/{approved['id']}/decide", json={"decision": "approved"}).status_code == 200
    assert actx["owner_client"].post(f"/org/approvals/{approved['id']}/check", json=check).json() == {"valid": True}
    assert actx["owner_client"].post("/org/policy-versions", json={"document": {"outbound": "stricter"}}).json()["version"] == 2
    assert actx["owner_client"].post(f"/org/approvals/{approved['id']}/check", json=check).json() == {"valid": False}
    assert actx["owner_client"].post(f"/org/approvals/{pending['id']}/decide", json={"decision": "approved"}).status_code == 409


def test_nc_005_05_app_cannot_change_audit_events(actx):
    event = app_db(actx["a"], "SELECT id FROM audit_events LIMIT 1", {}).scalar()
    assert event is not None
    assert sqlstate(actx["a"], "UPDATE audit_events SET action='tampered' WHERE id=:id", {"id": event}) == "42501"
    assert sqlstate(actx["a"], "DELETE FROM audit_events WHERE id=:id", {"id": event}) == "42501"
    assert sqlstate(actx["a"], "TRUNCATE audit_events", {}) == "42501"
    owner = create_engine(os.environ["MIGRATION_DATABASE_URL"])
    try:
        for sql in ("UPDATE audit_events SET action='tampered' WHERE id=:id", "DELETE FROM audit_events WHERE id=:id"):
            with pytest.raises(DBAPIError) as error, tenant_transaction(owner, TenantContext(actx["a"])) as c:
                c.execute(text(sql), {"id": event})
            assert error.value.orig.sqlstate == "42501"
    finally:
        owner.dispose()


def test_nc_005_06_audit_metadata_is_redacted(actx):
    secret = "ghp_" + "x" * 36
    with tenant_transaction(engine(), TenantContext(actx["a"])) as c:
        record(c, actx["a"], "test.redaction", actor_type="system", metadata={
            "email": "owner@example.invalid", "note": "liên hệ khach@example.invalid", "password": "p",
            "nested": {"api_key": "k", "items": [secret, "Bearer abc"]}, "task_id": str(actx["task"]), "count": 3,
            "debug": f"debug token={secret} done", "url": "https://x.invalid/cb?code=abc123&state=ok", "auth": "lỗi Bearer eyJhbGciOi.xyz"})
    with actx["admin"].connect() as c:
        stored = c.scalar(text("SELECT metadata FROM audit_events WHERE organization_id=:o AND action='test.redaction'"), {"o": actx["a"]})
        login_meta = c.execute(text("SELECT metadata::text FROM audit_events WHERE organization_id=:o AND action='auth.login'"), {"o": actx["a"]}).scalars().all()
    raw = json.dumps(stored)
    for leaked in ("owner@example.invalid", "khach@example.invalid", secret, "Bearer abc", "abc123", "eyJhbGciOi"):
        assert leaked not in raw
    assert stored["email"] == stored["password"] == stored["nested"]["api_key"] == "[REDACTED]"
    assert stored["task_id"] == str(actx["task"]) and stored["count"] == 3
    assert stored["debug"].startswith("debug token=[REDACTED]") and "state=ok" in stored["url"]
    assert login_meta and all(actx["email_owner"] not in m for m in login_meta)


def test_nc_005_07_agent_proposal_founder_approves(actx):
    with tenant_transaction(engine(), TenantContext(actx["a"])) as c:
        approval = create_approval(c, actx["a"], UUID(actx["task"]), "outbound.email", PAYLOAD,
                                   requested_by_type="agent", requested_by=actx["agent"], ttl_hours=24)
    result = actx["owner_client"].post(f"/org/approvals/{approval['id']}/decide", json={"decision": "approved"})
    assert result.status_code == 200
    body = result.json()
    assert body["requested_by_type"] == "agent" and body["requested_by"] == str(actx["agent"])
    assert body["decided_by"] == str(actx["owner"])
    assert actx["owner_client"].post(f"/org/approvals/{approval['id']}/decide", json={"decision": "approved"}).status_code == 409
    with actx["admin"].connect() as c:
        rows = c.execute(text("SELECT status, channel FROM outbound_actions WHERE approval_id=:id"), {"id": approval["id"]}).all()
    assert [tuple(r) for r in rows] == [("pending", "email")]


def test_nc_005_08_sole_founder_request_stays_draft(actx):
    forged = {"task_id": actx["task"], "action_type": "outbound.email", "action_payload": PAYLOAD,
              "requested_by_type": "agent", "requested_by": str(actx["agent"])}
    assert actx["owner_client"].post("/org/approvals", json=forged).status_code == 422
    assert request(actx["owner_client"], actx, "outbound.email").status_code == 403
    approval = user_outbound(actx, actx["owner"])
    assert approval["requested_by_type"] == "user" and approval["requested_by"] == actx["owner"]
    assert actx["owner_client"].post(f"/org/approvals/{approval['id']}/decide", json={"decision": "approved"}).status_code == 403
    assert actx["owner_client"].post(f"/org/approvals/{approval['id']}/check", json={"action_type": "outbound.email", "action_payload": PAYLOAD}).json() == {"valid": False}
    with actx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM outbound_actions WHERE approval_id=:id"), {"id": approval["id"]}) == 0
    assert sqlstate(actx["a"], "UPDATE approvals SET status='approved',decision='approved',decided_by=:u,decided_at=now() WHERE id=:id",
                    {"u": actx["owner"], "id": approval["id"]}) == "23514"


def test_nc_003_02_denial_is_audited(context):
    viewer = login(context, context["email_viewer"])
    assert viewer.post("/org/business-units", json={"name": "denied"}).status_code == 403
    with context["admin"].connect() as c:
        row = c.execute(text("SELECT actor_id, metadata FROM audit_events WHERE organization_id=:o AND action='authz.denied'"), {"o": context["a"]}).one()
    assert row[0] == context["viewer"] and row[1]["route"] == "/org/business-units"


def test_task_transition_audit_is_atomic(actx):
    client = actx["owner_client"]
    before = audit_actions(actx).count("task.transition")
    assert client.post(f"/org/tasks/{actx['task']}/transition", json={"to": "done", "expected_version": 1}).status_code == 409
    assert audit_actions(actx).count("task.transition") == before
    assert client.post(f"/org/tasks/{actx['task']}/transition", json={"to": "ready", "expected_version": 1}).status_code == 200
    assert client.post(f"/org/tasks/{actx['task']}/claim").status_code == 200
    actions = audit_actions(actx)
    assert actions.count("task.transition") == before + 1 and actions.count("task.claim") == 1
    assert {"auth.login", "policy.create", "task.create"} <= set(actions)


def test_audit_and_approvals_are_tenant_isolated(actx):
    approval = request(actx["owner_client"], actx).json()
    with actx["admin"].begin() as c:
        c.execute(text("INSERT INTO memberships(id,organization_id,user_id,role,status) VALUES (:id,:b,:u,'owner','active')"), {"id": uuid4(), "b": actx["b"], "u": actx["owner"]})
    client_b = login(actx, actx["email_owner"])
    assert client_b.post("/auth/switch-org", json={"organization_id": str(actx["b"])}).status_code == 200
    assert client_b.get(f"/org/approvals/{approval['id']}").status_code == 404
    assert client_b.get("/org/approvals").json() == []
    assert all(e["action"] in ("auth.switch_org",) for e in client_b.get("/org/audit-events").json())
    assert app_db(actx["b"], "SELECT count(*) FROM audit_events WHERE organization_id=:a", {"a": actx["a"]}).scalar() == 0
    assert app_db(actx["b"], "UPDATE approvals SET status='rejected' WHERE id=:id", {"id": approval["id"]}).rowcount == 0


def test_db_guards_for_approvals_policies_and_outbound(actx):
    org = actx["a"]
    approval = user_outbound(actx, actx["viewer"])
    assert sqlstate(org, "UPDATE approvals SET action_hash=repeat('0',64) WHERE id=:id", {"id": approval["id"]}) == "42501"
    assert sqlstate(org, "INSERT INTO outbound_actions(id,organization_id,approval_id,execution_key,channel) VALUES (:i,:o,:a,:k,'email')",
                    {"i": uuid4(), "o": org, "a": approval["id"], "k": uuid4()}) == "23514"
    assert actx["owner_client"].post(f"/org/approvals/{approval['id']}/decide", json={"decision": "approved"}).status_code == 200
    assert sqlstate(org, "UPDATE approvals SET status='rejected',decision='rejected' WHERE id=:id", {"id": approval["id"]}) == "42501"
    assert sqlstate(org, "DELETE FROM approvals WHERE id=:id", {"id": approval["id"]}) == "42501"
    policy = app_db(org, "SELECT id FROM policy_versions LIMIT 1", {}).scalar()
    assert sqlstate(org, "UPDATE policy_versions SET document='{}' WHERE id=:id", {"id": policy}) == "42501"
    assert sqlstate(org, "INSERT INTO policy_versions(id,organization_id,version,document,created_by) VALUES (:i,:o,5,'{}',:u)",
                    {"i": uuid4(), "o": org, "u": actx["owner"]}) == "23514"
    assert sqlstate(org, "INSERT INTO approvals(id,organization_id,task_id,action_type,action_payload,action_hash,policy_version_id,requested_by_type,requested_by,status,decision,decided_by,decided_at,expires_at) VALUES (:i,:o,:t,'x','{}',repeat('0',64),:p,'agent',:ag,'approved','approved',:u,now(),now()+interval '1 day')",
                    {"i": uuid4(), "o": org, "t": actx["task"], "p": policy, "ag": actx["agent"], "u": actx["owner"]}) == "23514"
    outbound = app_db(org, "SELECT id FROM outbound_actions WHERE approval_id=:a", {"a": approval["id"]}).scalar()
    assert sqlstate(org, "UPDATE outbound_actions SET status='sent' WHERE id=:id", {"id": outbound}) == "23514"
    app_db(org, "UPDATE outbound_actions SET status='sending' WHERE id=:id", {"id": outbound})
    app_db(org, "UPDATE outbound_actions SET status='sent' WHERE id=:id", {"id": outbound})
    assert sqlstate(org, "UPDATE outbound_actions SET status='sending' WHERE id=:id", {"id": outbound}) == "23514"
    assert sqlstate(org, "UPDATE outbound_actions SET execution_key=:k WHERE id=:id", {"k": uuid4(), "id": outbound}) == "42501"
    assert sqlstate(org, "DELETE FROM outbound_actions WHERE id=:id", {"id": outbound}) == "42501"
    # ONE-023: the app role may create agents in its own tenant and change only their status.
    assert sqlstate(org, "INSERT INTO agents(id,organization_id,role_key,status) VALUES (:i,:o,'ceo','active')", {"i": uuid4(), "o": actx["b"]}) == "42501"
    assert sqlstate(org, "UPDATE agents SET role_key='finance' WHERE id=:id", {"id": actx["agent"]}) == "42501"
    assert sqlstate(org, "DELETE FROM agents WHERE id=:id", {"id": actx["agent"]}) == "42501"


def test_viewer_cannot_request_or_decide(actx):
    viewer = login(actx, actx["email_viewer"])
    assert request(viewer, actx).status_code == 403
    approval = request(actx["owner_client"], actx).json()
    assert viewer.post(f"/org/approvals/{approval['id']}/decide", json={"decision": "approved"}).status_code == 403
    assert viewer.get("/org/audit-events").status_code == 403


def test_nc_005_06_secret_in_path_is_not_audited(actx):
    viewer = login(actx, actx["email_viewer"])
    secret = "ghp_" + "y" * 36
    assert viewer.post(f"/org/approvals/{secret}/decide", json={"decision": "approved"}).status_code == 403
    with actx["admin"].connect() as c:
        rows = c.execute(text("SELECT metadata::text FROM audit_events WHERE organization_id=:o AND action='authz.denied'"), {"o": actx["a"]}).scalars().all()
    assert rows and all(secret not in r for r in rows)
    assert any("/org/approvals/{approval_id}/decide" in r for r in rows)


def test_decided_approval_requires_full_decision(actx):
    approval = request(actx["owner_client"], actx).json()
    admin2 = make_second_admin(actx)
    assert admin2 is not None
    for sql in ("UPDATE approvals SET status='approved',decision='approved' WHERE id=:id",
                "UPDATE approvals SET status='approved',decision='approved',decided_by=:u WHERE id=:id",
                "UPDATE approvals SET status='approved',decision='approved',decided_at=now() WHERE id=:id",
                "UPDATE approvals SET status='approved' WHERE id=:id",
                "UPDATE approvals SET status='approved',decision=NULL,decided_by=:u,decided_at=now() WHERE id=:id",
                "UPDATE approvals SET status='rejected',decision=NULL,decided_by=:u,decided_at=now() WHERE id=:id",
                "UPDATE approvals SET status='approved',decision='rejected',decided_by=:u,decided_at=now() WHERE id=:id"):
        assert sqlstate(actx["a"], sql, {"id": approval["id"], "u": actx["viewer"]}) == "23514", sql
    assert sqlstate(actx["a"], "INSERT INTO outbound_actions(id,organization_id,approval_id,execution_key,channel) VALUES (:i,:o,:a,:k,'email')",
                    {"i": uuid4(), "o": actx["a"], "a": approval["id"], "k": uuid4()}) == "23514"
    with actx["admin"].connect() as c:
        assert c.scalar(text("SELECT status FROM approvals WHERE id=:id"), {"id": approval["id"]}) == "pending"


def test_endpoint_403s_are_audited(actx):
    def denials():
        with actx["admin"].connect() as c:
            return c.execute(text("SELECT metadata->>'reason' FROM audit_events WHERE organization_id=:o AND action='authz.denied' ORDER BY created_at,id"), {"o": actx["a"]}).scalars().all()
    approval = request(actx["owner_client"], actx).json()
    assert actx["owner_client"].post(f"/org/approvals/{approval['id']}/decide", json={"decision": "approved"}).status_code == 403
    assert denials()[-1] == "Cannot decide own request"
    assert actx["owner_client"].post("/auth/switch-org", json={"organization_id": str(actx["b"])}).status_code == 403
    assert len(denials()) == 2
    with actx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='admin' WHERE id=:id"), {"id": actx["member_viewer"]})
    admin2 = login(actx, actx["email_viewer"])
    assert admin2.patch(f"/org/memberships/{actx['member_owner']}", json={"role": "viewer"}).status_code == 403
    assert len(denials()) == 3
    with actx["admin"].connect() as c:
        assert c.scalar(text("SELECT role FROM memberships WHERE id=:id"), {"id": actx["member_owner"]}) == "owner"


def test_audit_failure_rolls_back_business_change(actx, monkeypatch):
    import audit as audit_module
    original = audit_module.record
    def failing(conn, org, action, **kwargs):
        if action == "task.transition":
            raise RuntimeError("audit store unavailable")
        return original(conn, org, action, **kwargs)
    monkeypatch.setattr(audit_module, "record", failing)
    client = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
    assert client.post("/auth/login", json={"email": actx["email_owner"], "password": actx["password"]}).status_code == 200
    assert client.post(f"/org/tasks/{actx['task']}/transition", json={"to": "ready", "expected_version": 1}).status_code == 500
    with actx["admin"].connect() as c:
        assert c.execute(text("SELECT state, version FROM tasks WHERE id=:id"), {"id": actx["task"]}).one() == ("draft", 1)


def test_is_valid_rejects_incomplete_decision_row(actx):
    from approvals import action_hash, is_valid
    with tenant_transaction(engine(), TenantContext(actx["a"])) as c:
        policy = c.execute(text("SELECT id FROM policy_versions ORDER BY version DESC LIMIT 1")).scalar()
        row = {"status": "approved", "decision": None, "decided_by": actx["viewer"], "decided_at": None,
               "action_type": "outbound.email", "action_hash": action_hash("outbound.email", PAYLOAD),
               "expires_at": None, "policy_version_id": policy}
        assert is_valid(c, row, "outbound.email", PAYLOAD) is False

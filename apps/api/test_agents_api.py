"""ONE-023: agents API — admin+ creates agents and changes status; tenant isolated; audited."""
from uuid import uuid4

import pytest
import test_budget
import test_worker_model
from sqlalchemy import text
from test_auth import sign_in

budget_context = test_budget.budget_context
context = test_budget.context
model_ctx = test_worker_model.model_ctx


def set_role(ctx, role):
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role=:r WHERE id=:id"), {"r": role, "id": ctx["member_viewer"]})


def audits(ctx, action):
    with ctx["admin"].connect() as c:
        return c.scalar(text("SELECT count(*) FROM audit_events WHERE organization_id=:a AND action=:x"), {**ctx, "x": action})


def test_nc_023_01_only_admins_create_agents(model_ctx):
    ctx = model_ctx
    member = sign_in(ctx, "viewer")
    for role, code in (("viewer", 403), ("operator", 403), ("admin", 201)):
        set_role(ctx, role)
        response = member.post("/org/agents", json={"role_key": "research"})
        assert response.status_code == code, (role, response.text)
    body = response.json()
    assert body["role_key"] == "research" and body["status"] == "active"
    assert audits(ctx, "agent.create") == 1
    listed = member.get("/org/agents").json()
    assert body["id"] in {a["id"] for a in listed}
    set_role(ctx, "viewer")
    assert body["id"] in {a["id"] for a in member.get("/org/agents").json()}


@pytest.mark.parametrize("payload", [{"role_key": "dev"}, {"role_key": "RESEARCH"}, {}, {"role_key": "research", "status": "active"},
                                     {"role_key": "research", "organization_id": "00000000-0000-0000-0000-000000000000"}])
def test_nc_023_02_invalid_agent_payload(model_ctx, payload):
    ctx = model_ctx
    owner = sign_in(ctx)
    assert owner.post("/org/agents", json=payload).status_code == 422


def test_nc_023_03_agents_are_tenant_isolated(model_ctx):
    ctx = model_ctx
    other = uuid4()
    with ctx["admin"].begin() as c:
        c.execute(text("INSERT INTO agents(id,organization_id,role_key,status) VALUES (:id,:b,'research','active')"), {**ctx, "id": other})
    owner = sign_in(ctx)
    assert str(other) not in {a["id"] for a in owner.get("/org/agents").json()}
    assert owner.post(f"/org/agents/{other}/status", json={"status": "suspended"}).status_code == 404
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT status FROM agents WHERE id=:id"), {"id": other}) == "active"


def test_nc_023_04_status_change_admin_only_and_audited(model_ctx):
    ctx = model_ctx
    member = sign_in(ctx, "viewer")
    path = f"/org/agents/{ctx['agent']}/status"
    set_role(ctx, "operator")
    assert member.post(path, json={"status": "suspended"}).status_code == 403
    set_role(ctx, "admin")
    assert member.post(path, json={"status": "deleted"}).status_code == 422
    assert member.post(path, json={"status": "suspended"}).json()["status"] == "suspended"
    assert member.post(path, json={"status": "suspended"}).status_code == 200  # no-op, no second audit
    assert audits(ctx, "agent.status") == 1
    assert member.post(path, json={"status": "active"}).json()["status"] == "active"
    assert audits(ctx, "agent.status") == 2


def test_nc_023_05_app_role_cannot_change_role_key(model_ctx):
    ctx = model_ctx
    from main import engine
    from tenant import TenantContext, tenant_transaction
    with pytest.raises(Exception, match="permission denied"), tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        c.execute(text("UPDATE agents SET role_key='finance' WHERE id=:id"), {"id": ctx["agent"]})

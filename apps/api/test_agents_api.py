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


def test_nc_024_03_agents_pagination(model_ctx):
    ctx = model_ctx
    owner = sign_in(ctx)
    for _ in range(3):
        assert owner.post("/org/agents", json={"role_key": "research"}).status_code == 201
    everything = [a["id"] for a in owner.get("/org/agents").json()]
    assert len(everything) >= 4
    assert [a["id"] for a in owner.get("/org/agents?limit=2").json()] == everything[:2]
    assert [a["id"] for a in owner.get("/org/agents?limit=2&offset=2").json()] == everything[2:4]
    for bad in ("limit=0", "limit=201", "offset=-1", "offset=100001", "limit=x"):
        assert owner.get(f"/org/agents?{bad}").status_code == 422, bad


def test_nc_024_04_agent_cap_per_org(model_ctx, monkeypatch):
    import main
    ctx = model_ctx
    owner = sign_in(ctx)
    with ctx["admin"].connect() as c:
        existing = c.scalar(text("SELECT count(*) FROM agents WHERE organization_id=:a"), ctx)
    monkeypatch.setattr(main, "MAX_AGENTS_PER_ORG", existing + 1)
    assert owner.post("/org/agents", json={"role_key": "research"}).status_code == 201
    assert owner.post("/org/agents", json={"role_key": "research"}).status_code == 409
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM agents WHERE organization_id=:a"), ctx) == existing + 1
    assert __import__("main").MAX_AGENTS_PER_ORG == existing + 1  # patched value used by the endpoint


def test_nc_026_01_concurrent_creates_never_pass_the_cap(model_ctx, monkeypatch):
    """ONE-024 review follow-up: parallel creates are serialized per tenant, so the cap holds."""
    import time
    from concurrent.futures import ThreadPoolExecutor

    import main
    from fastapi.testclient import TestClient
    ctx = model_ctx
    owner = sign_in(ctx)
    with ctx["admin"].connect() as c:
        existing = c.scalar(text("SELECT count(*) FROM agents WHERE organization_id=:a"), ctx)
    monkeypatch.setattr(main, "MAX_AGENTS_PER_ORG", existing + 2)
    record = main.audit.record

    def slow_record(*args, **kwargs):
        # Widen the window between the count and the commit so an unserialized create would overlap.
        if args[2] == "agent.create":
            time.sleep(0.2)
        return record(*args, **kwargs)

    monkeypatch.setattr(main.audit, "record", slow_record)
    clients = [TestClient(main.app, base_url="https://testserver", cookies=dict(owner.cookies)) for _ in range(8)]
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            codes = sorted(pool.map(lambda client: client.post("/org/agents", json={"role_key": "research"}).status_code, clients))
    finally:
        for client in clients:
            client.close()
    assert codes == [201, 201] + [409] * 6
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM agents WHERE organization_id=:a"), ctx) == existing + 2

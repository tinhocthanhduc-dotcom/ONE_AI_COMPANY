"""ONE-021: only admin/owner may assign tasks to agents that read cost and control data."""
from uuid import uuid4

import pytest
import test_budget
import test_worker_model
from sqlalchemy import text
from test_auth import sign_in

budget_context = test_budget.budget_context
context = test_budget.context
model_ctx = test_worker_model.model_ctx


def create(client, agent):
    return client.post("/org/tasks", headers={"Idempotency-Key": str(uuid4())},
                       json={"title": "T", "input": {}, "assignee_type": "agent", "agent_id": str(agent)})


@pytest.mark.parametrize("agent_role", ["finance", "auditor", "research", "ceo"])
def test_nc_021_04_admin_only_agent_roles(model_ctx, agent_role):
    ctx = model_ctx
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE agents SET role_key=:r WHERE id=:id"), {"r": agent_role, "id": ctx["agent"]})
    member = sign_in(ctx, "viewer")
    restricted = agent_role in ("finance", "auditor")
    for role, allowed in (("viewer", False), ("operator", not restricted), ("admin", True)):
        with ctx["admin"].begin() as c:
            c.execute(text("UPDATE memberships SET role=:r WHERE id=:id"), {"r": role, "id": ctx["member_viewer"]})
        before = count_tasks(ctx)
        response = create(member, ctx["agent"])
        assert response.status_code == (201 if allowed else 403), (role, response.text)
        assert count_tasks(ctx) == before + (1 if allowed else 0)
    ctx["client"].cookies.clear()
    owner = sign_in(ctx)
    assert create(owner, ctx["agent"]).status_code == 201


def test_nc_021_04_inactive_agent_still_invalid(model_ctx):
    ctx = model_ctx
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE agents SET role_key='finance', status='suspended' WHERE id=:id"), {"id": ctx["agent"]})
    member = sign_in(ctx, "viewer")
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='operator' WHERE id=:id"), {"id": ctx["member_viewer"]})
    assert create(member, ctx["agent"]).status_code == 422


def count_tasks(ctx):
    with ctx["admin"].connect() as c:
        return c.scalar(text("SELECT count(*) FROM tasks WHERE organization_id=:a"), ctx)

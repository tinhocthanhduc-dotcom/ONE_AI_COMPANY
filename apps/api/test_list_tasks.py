"""ONE-022: GET /org/tasks without a state filter (the web task list) must not fail."""
from uuid import uuid4

import test_budget
import test_worker_model
from sqlalchemy import text
from test_auth import sign_in

budget_context = test_budget.budget_context
context = test_budget.context
model_ctx = test_worker_model.model_ctx


def test_nc_022_01_list_tasks_with_and_without_state(model_ctx):
    ctx = model_ctx
    with ctx["admin"].begin() as c:
        c.execute(text("INSERT INTO memberships(id,organization_id,user_id,role,status) VALUES (:id,:b,:owner,'owner','active')"),
                  {**ctx, "id": uuid4()})
        c.execute(text("""INSERT INTO tasks(id,organization_id,title,input,assignee_type,created_by,idempotency_key,request_hash)
          SELECT :id,:b,'Org B task','{}','user',user_id,:key,:hash FROM memberships WHERE organization_id=:b LIMIT 1"""),
                  {**ctx, "id": uuid4(), "key": str(uuid4()), "hash": "0" * 64})
        own = {str(r.id): r.state for r in c.execute(text("SELECT id,state FROM tasks WHERE organization_id=:a"), ctx)}
        other = {str(r.id) for r in c.execute(text("SELECT id FROM tasks WHERE organization_id=:b"), ctx)}
    assert own and other
    member = sign_in(ctx, "viewer")
    response = member.get("/org/tasks?limit=100")
    assert response.status_code == 200, response.text
    ids = {t["id"] for t in response.json()}
    assert ids == set(own) and not ids & other
    state = next(iter(own.values()))
    filtered = member.get(f"/org/tasks?state={state}").json()
    assert filtered and {t["state"] for t in filtered} == {state}
    assert {t["id"] for t in filtered} == {i for i, s in own.items() if s == state}
    assert member.get("/org/tasks?state=bogus").status_code == 422
    assert all("request_hash" not in t for t in response.json())

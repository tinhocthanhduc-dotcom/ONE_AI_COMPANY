"""ONE-189 (CC2 step 2): the CEO agent proposes how to split an owner request; the owner creates the Việc himself."""
import json
from datetime import timedelta

import kpis
import pytest
import request_plan
from pydantic import ValidationError
from sqlalchemy import text
from test_auth import sign_in
from test_budget import budget_context, context  # noqa: F401  (fixtures)
from test_ceo_agent import cctx, run_worker, use_response  # noqa: F401
from test_worker_model import model_ctx  # noqa: F401  (fixture)

TODAY = kpis.today_in("Asia/Ho_Chi_Minh")
PLAN = {"rationale": "Cần khách mới và chiến dịch trước cuối tháng.",
        "items": [{"department": "sales", "title": "Gọi lại khách cũ đã hỏi giá", "why": "Khách cũ dễ chốt nhất."},
                  {"department": "marketing", "title": "Chạy chiến dịch mực in", "why": "Cần thêm khách hỏi.",
                   "app_brief": True}]}


@pytest.fixture
def pctx(cctx):  # noqa: F811
    yield cctx
    with cctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("""DELETE FROM task_runs WHERE task_id IN (SELECT id FROM tasks WHERE organization_id IN (:a, :b)
          AND idempotency_key LIKE 'request-plan:%')"""), cctx)
        c.execute(text("DELETE FROM agent_reports WHERE organization_id IN (:a, :b)"), cctx)
        c.execute(text("DELETE FROM tasks WHERE organization_id IN (:a, :b) AND idempotency_key LIKE 'request-plan:%'"), cctx)
        for table in ("request_items", "owner_requests", "case_events", "cases", "app_briefs", "connected_apps"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), cctx)


def body(**extra):
    return {"title": "Tăng khách mới tháng tới", "result": "Thêm khách hỏi, gọi 0912345678",
            "due_on": (TODAY + timedelta(days=10)).isoformat(), "ceo_plan": True} | extra


def connect_app(ctx):
    r = sign_in(ctx).post("/org/apps", json={"name": "App marketing", "department": "marketing",
                                             "base_url": "https://marketing.example.invalid",
                                             "scopes": ["tasks.write", "results.write", "briefs.read"]})
    assert r.status_code == 201, r.text


def plan_reports(ctx):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM agent_reports WHERE organization_id=:a AND kind='request_plan'"),
                         ctx).mappings().all()


def count(ctx, table):
    with ctx["admin"].connect() as c:
        return c.scalar(text(f"SELECT count(*) FROM {table} WHERE organization_id=:a"), ctx)


def test_nc_189_01_ceo_proposes_and_owner_creates_the_items(pctx, monkeypatch):
    ctx = pctx
    connect_app(ctx)
    client = sign_in(ctx)
    r = client.post("/org/requests", json=body())
    assert r.status_code == 201, r.text
    rid, task_id = r.json()["id"], r.json()["plan_task"]
    assert r.json()["cases"] == [] and task_id
    detail = client.get(f"/org/requests/{rid}").json()
    assert detail["plan"]["state"] == "ready" and detail["plan"]["items"] == [] and detail["brief_app"] is True
    models = use_response(monkeypatch, request_plan, PLAN)
    run, error = run_worker(ctx)
    assert error is None and str(run["task_id"]) == task_id
    prompt = models[0].prompts[0]
    assert "Tăng khách mới tháng tới" in prompt and "marketing (posts" in prompt and '"marketing_app": true' in prompt
    assert "0912345678" not in prompt
    [report] = plan_reports(ctx)
    assert report["report"]["request_id"] == rid and report["report"]["round"] == 1
    plan = client.get(f"/org/requests/{rid}").json()["plan"]
    assert plan["state"] == "done" and [i["department"] for i in plan["items"]] == ["sales", "marketing"]
    assert plan["used"] is False
    assert count(ctx, "cases") == 0 and count(ctx, "app_briefs") == 0  # nothing until the owner creates it
    made = client.post(f"/org/requests/{rid}/items", json={"items": [
        {"department": i["department"], "title": i["title"], "app_brief": i.get("app_brief", False)}
        for i in plan["items"]]})
    assert made.status_code == 200, made.text
    assert len(made.json()["cases"]) == 2 and len(made.json()["briefs"]) == 1
    assert client.get(f"/org/requests/{rid}").json()["plan"]["used"] is True
    with ctx["admin"].connect() as c:
        brief = c.execute(text("SELECT title, status, note, start_on, due_on FROM app_briefs WHERE organization_id=:a"),
                          ctx).mappings().one()
    assert brief["title"] == "Chạy chiến dịch mực in" and brief["status"] == "draft"
    assert brief["note"].startswith("Từ yêu cầu giao phòng ban: Tăng khách mới") and brief["due_on"] > brief["start_on"]


def test_nc_189_02_one_proposal_at_a_time_and_only_for_open_requests(pctx, monkeypatch):
    ctx = pctx
    client = sign_in(ctx)
    rid = client.post("/org/requests", json=body()).json()["id"]
    assert client.post(f"/org/requests/{rid}/plan").status_code == 409  # still being made
    use_response(monkeypatch, request_plan, PLAN | {"items": PLAN["items"][:1]})
    assert run_worker(ctx)[1] is None
    again = client.post(f"/org/requests/{rid}/plan")
    assert again.status_code == 201, again.text
    with ctx["admin"].connect() as c:
        keys = sorted(c.execute(text("SELECT idempotency_key FROM tasks WHERE idempotency_key LIKE :k"),
                                {"k": f"request-plan:{rid}:%"}).scalars())
    assert keys == [f"request-plan:{rid}:1", f"request-plan:{rid}:2"]
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE tasks SET state='cancelled' WHERE idempotency_key=:k"), {"k": keys[1]})
    assert client.post(f"/org/requests/{rid}/decide", json={"verdict": "cancel"}).status_code == 200
    assert client.post(f"/org/requests/{rid}/plan").json()["detail"] == "closed"


def test_nc_189_03_no_ceo_agent_creates_nothing(pctx):
    ctx = pctx
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE agents SET status='suspended' WHERE role_key='ceo' AND organization_id=:a"), ctx)
    try:
        r = sign_in(ctx).post("/org/requests", json=body())
        assert r.status_code == 409 and r.json()["detail"] == "no_ceo"
        assert count(ctx, "owner_requests") == 0
    finally:
        with ctx["admin"].begin() as c:
            c.execute(text("UPDATE agents SET status='active' WHERE id=:agent"), ctx)


def test_nc_189_04_only_the_request_api_can_make_a_plan_task(pctx, monkeypatch):
    ctx = pctx
    client = sign_in(ctx)
    rid = client.post("/org/requests", json=body(ceo_plan=False, items=[{"department": "sales", "title": "x"}])).json()["id"]
    task = {"title": "Chia việc", "assignee_type": "agent", "agent_id": str(ctx["agent"]), "input": {"request_id": rid}}
    r = client.post("/org/tasks", json=task, headers={"Idempotency-Key": f"request-plan:{rid}:9"})
    assert r.status_code == 422
    r = client.post("/org/tasks", json=task, headers={"Idempotency-Key": "my-own-key"})
    assert r.status_code == 422
    with ctx["admin"].begin() as c:  # a task typed in by other means: the run refuses it before the model
        c.execute(text("UPDATE tasks SET input=CAST(:i AS jsonb) WHERE id=:id"),
                  {"i": json.dumps({"request_id": rid}), "id": ctx["worker_task"]})
    models = use_response(monkeypatch, request_plan, PLAN)
    _run, error = run_worker(ctx)
    assert error is not None and plan_reports(ctx) == [] and models == []


@pytest.mark.parametrize(("case", "plan"), [
    ("link", PLAN | {"rationale": "Xem thanhduc.vn"}),
    ("brief_not_marketing", PLAN | {"items": [{"department": "sales", "title": "A", "why": "B", "app_brief": True}]}),
    ("brief_without_app", PLAN),
    ("repeat", PLAN | {"items": [PLAN["items"][0], PLAN["items"][0]]}),
    ("owner_department", PLAN | {"items": [{"department": "owner", "title": "A", "why": "B"}]}),
])
def test_nc_189_05_bad_proposal_stores_nothing(pctx, monkeypatch, case, plan):
    ctx = pctx
    sign_in(ctx).post("/org/requests", json=body())
    use_response(monkeypatch, request_plan, plan)
    _run, error = run_worker(ctx)
    assert error is not None, case
    assert plan_reports(ctx) == []


def test_nc_189_06_app_brief_items_need_marketing_and_an_app(pctx):
    ctx = pctx
    client = sign_in(ctx)
    item = {"department": "marketing", "title": "Chiến dịch", "app_brief": True}
    assert client.post("/org/requests", json=body(ceo_plan=False, items=[item | {"department": "sales"}])).status_code == 422
    r = client.post("/org/requests", json=body(ceo_plan=False, items=[item]))
    assert r.status_code == 409 and r.json()["detail"] == "no_brief_app"
    assert count(ctx, "owner_requests") == 0 and count(ctx, "cases") == 0
    assert client.post("/org/requests", json=body(ceo_plan=False)).status_code == 422  # no items, no plan
    with pytest.raises(ValidationError):
        request_plan.PlanItem(department="ceo", title="A", why="B")


def test_nc_189_07_plan_report_is_admin_only(pctx, monkeypatch):
    ctx = pctx
    task_id = sign_in(ctx).post("/org/requests", json=body()).json()["plan_task"]
    use_response(monkeypatch, request_plan, PLAN | {"items": PLAN["items"][:1]})
    assert run_worker(ctx)[1] is None
    member = sign_in(ctx, "viewer")
    for role, visible in (("operator", 0), ("admin", 1)):
        with ctx["admin"].begin() as c:
            c.execute(text("UPDATE memberships SET role=:r WHERE id=:id"), {"r": role, "id": ctx["member_viewer"]})
        r = member.get(f"/org/tasks/{task_id}/reports")
        assert r.status_code == 200 and len(r.json()) == visible, role
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='viewer' WHERE id=:id"), {"id": ctx["member_viewer"]})
    assert member.get("/org/requests").status_code == 403
    assert "request_id" not in request_plan.INSTRUCTIONS

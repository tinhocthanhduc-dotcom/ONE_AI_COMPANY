"""ONE-211: an agent does a Việc the CEO gave, another agent checks it; the owner hears when it is done or stuck."""
# ruff: noqa: F811
import json
import os
import subprocess
from datetime import datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import agent_work
import daily_plan
import marketing_agent
import owner_requests
import pytest
import request_plan
import work_check
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, OperationalError
from tenant import TenantContext, tenant_transaction
from test_auth import sign_in
from test_budget import budget_context, context  # noqa: F401  (fixtures)
from test_ceo_agent import cctx, run_worker, use_response  # noqa: F401
from test_ledger import as_role
from test_request_plan189 import body
from test_request_plan189 import pctx as rctx  # noqa: F401
from test_worker_model import model_ctx  # noqa: F401  (fixture)

VN = ZoneInfo("Asia/Ho_Chi_Minh")
DRAFT = {"summary": "Đã soạn một bài về mực in.", "drafts": [
    {"format": "social", "title": "Mực in cho văn phòng", "body": "Đổi mực tận nơi cho văn phòng."},
    {"format": "blog", "title": "Chọn mực in", "meta_description": "Cách chọn mực in.", "body": "Chọn đúng mã mực."}]}
PASS = {"verdict": "pass", "summary": "Bài dùng được."}
REDO = {"verdict": "redo", "summary": "Mới nói về giao hàng.", "feedback": "Thêm ý về bảo hành"}
PERSON = {"verdict": "person", "summary": "Không làm bằng agent được.", "feedback": "Cần gọi khách"}


@pytest.fixture
def wctx(rctx):
    ctx = rctx  # agent = ceo (checks when there is no auditor), agent2 = marketing
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE agents SET role_key='marketing' WHERE id=:agent2"), ctx)
        # the fixture's own task must not be claimed before ours
        c.execute(text("UPDATE tasks SET state='cancelled' WHERE id=:worker_task"), ctx)
        c.execute(text("""INSERT INTO agent_departments(organization_id, department, enabled_by)
          VALUES (:a, 'marketing', :owner)"""), ctx)
    yield ctx
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("""DELETE FROM task_runs WHERE task_id IN (SELECT id FROM tasks WHERE organization_id IN (:a, :b)
          AND idempotency_key LIKE 'agent-work:%')"""), ctx)
        c.execute(text("DELETE FROM tasks WHERE organization_id IN (:a, :b) AND idempotency_key LIKE 'agent-work:%'"), ctx)
        for table in ("agent_work", "agent_departments", "auto_plans"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), ctx)
        c.execute(text("""DELETE FROM audit_events WHERE organization_id IN (:a, :b) AND (action LIKE 'agent_work.%'
          OR action LIKE 'request.%' OR action = 'auto_plan.day')"""), ctx)


def make(ctx, **item):
    r = sign_in(ctx).post("/org/requests", json=body(ceo_plan=False, items=[
        {"department": "marketing", "title": "Soạn bài mực in", "ai": True, "why": "Cần khách hỏi, gọi 0912345678"} | item]))
    assert r.status_code == 201, r.text
    return r.json()["cases"][0]


def step(ctx):
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        return agent_work.run(c, ctx["a"])


def one(ctx, sql, **params):
    with ctx["admin"].connect() as c:
        return c.execute(text(sql), ctx | params).mappings().one()


def case(ctx, case_id):
    return one(ctx, "SELECT * FROM cases WHERE id=:id", id=case_id)


def work(ctx, case_id):
    return one(ctx, "SELECT * FROM agent_work WHERE case_id=:id", id=case_id)


def notes(ctx, case_id):
    with ctx["admin"].connect() as c:
        return c.execute(text("""SELECT actor_type, actor_id, kind, note FROM case_events WHERE case_id=:id
          ORDER BY created_at, id"""), {"id": case_id}).all()


def do_and_check(ctx, monkeypatch, verdict):
    """One round: the worker agent runs, then the checker answers `verdict`. Returns the checker's prompt."""
    use_response(monkeypatch, marketing_agent, DRAFT)
    assert run_worker(ctx)[1] is None
    assert step(ctx) == {"checking": 1}
    models = use_response(monkeypatch, work_check, verdict)
    run, error = run_worker(ctx)
    assert error is None and run["agent_id"] == ctx["agent"]
    return models[0].prompts[0]


def test_nc_211_01_agent_does_another_checks_and_the_viec_closes(wctx, monkeypatch):
    ctx = wctx
    case_id = make(ctx)
    row = case(ctx, case_id)
    assert (row["assignee_type"], row["assignee_id"]) == ("agent", ctx["agent2"])
    assert ctx["a"] in agent_work.due_organizations(engine())
    assert step(ctx) == {"started": 1} and step(ctx) == {"waiting": 1}
    task = one(ctx, "SELECT * FROM tasks WHERE id=:id", id=work(ctx, case_id)["work_task_id"])
    assert task["agent_id"] == ctx["agent2"] and task["input"]["note"].startswith("Soạn bài mực in. Cần khách hỏi")
    assert "0912345678" not in json.dumps(task["input"])
    prompt = do_and_check(ctx, monkeypatch, PASS)
    assert "Đổi mực tận nơi" in prompt and "Soạn bài mực in" in prompt
    assert step(ctx) == {"passed": 1}
    row = case(ctx, case_id)
    assert row["status"] == "done" and row["outcome_code"] == "completed" and row["closed_by"] is None
    assert work(ctx, case_id)["status"] == "passed" and ctx["a"] not in agent_work.due_organizations(engine())
    actors = [(e.actor_type, e.actor_id) for e in notes(ctx, case_id)][1:]
    assert actors == [("agent", ctx["agent2"]), ("agent", ctx["agent2"]), ("agent", ctx["agent"])]
    page = sign_in(ctx).get(f"/org/cases/{case_id}").json()["agent_work"]
    assert page["status"] == "passed" and page["checker"] == "ceo" and page["task_id"] == str(task["id"])
    with ctx["admin"].connect() as c:  # internal only
        assert c.scalar(text("SELECT count(*) FROM outbound_actions WHERE organization_id=:a"), ctx) == 0


def test_nc_211_02_redone_once_with_the_feedback_then_the_owner(wctx, monkeypatch):
    ctx = wctx
    case_id = make(ctx)
    step(ctx)
    first = work(ctx, case_id)["work_task_id"]
    do_and_check(ctx, monkeypatch, REDO)
    assert step(ctx) == {"started": 1}
    w = work(ctx, case_id)
    assert w["round"] == 2 and w["status"] == "working" and w["work_task_id"] != first and w["check_task_id"] is None
    redo = one(ctx, "SELECT input FROM tasks WHERE id=:id", id=w["work_task_id"])["input"]["note"]
    assert redo.endswith("cần sửa: Thêm ý về bảo hành")
    do_and_check(ctx, monkeypatch, REDO)
    assert step(ctx) == {"to_owner": 1}
    row, w = case(ctx, case_id), work(ctx, case_id)
    assert row["status"] == "open" and (row["assignee_type"], row["assignee_id"]) == ("user", ctx["owner"])
    assert w["reason"] == "not_passed" and "Thêm ý về bảo hành" in notes(ctx, case_id)[-1].note
    assert step(ctx) == {}


def test_nc_211_03_redo_then_pass(wctx, monkeypatch):
    ctx = wctx
    case_id = make(ctx)
    step(ctx)
    do_and_check(ctx, monkeypatch, REDO)
    step(ctx)
    do_and_check(ctx, monkeypatch, PASS)
    assert step(ctx) == {"passed": 1} and case(ctx, case_id)["status"] == "done"


def test_nc_211_04_needs_a_person_goes_to_the_owner_at_once(wctx, monkeypatch):
    ctx = wctx
    case_id = make(ctx)
    step(ctx)
    do_and_check(ctx, monkeypatch, PERSON)
    assert step(ctx) == {"to_owner": 1}
    assert work(ctx, case_id)["reason"] == "person" and case(ctx, case_id)["assignee_id"] == ctx["owner"]


def test_nc_211_05_the_fake_model_never_closes_a_viec(wctx):
    ctx = wctx
    case_id = make(ctx)
    step(ctx)
    assert run_worker(ctx)[1] is None
    step(ctx)
    assert run_worker(ctx)[1] is None
    assert step(ctx) == {"to_owner": 1} and case(ctx, case_id)["status"] == "open"


@pytest.mark.parametrize(("break_it", "reason"), [
    ("DELETE FROM agent_departments WHERE organization_id=:a", "off"),
    ("UPDATE agents SET status='suspended' WHERE id=:agent2", "agent"),
    ("UPDATE agents SET status='suspended' WHERE id=:agent", "agent"),
    ("UPDATE tasks SET state='failed' WHERE idempotency_key LIKE 'agent-work:%' AND organization_id=:a", "work_failed"),
    ("UPDATE tasks SET created_at=now() - interval '7 hours' WHERE idempotency_key LIKE 'agent-work:%' AND organization_id=:a", "stuck"),
])
def test_nc_211_06_stuck_work_goes_to_the_owner_with_the_reason(wctx, break_it, reason):
    ctx = wctx
    case_id = make(ctx)
    step(ctx)
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text(break_it), ctx)
    assert step(ctx) == {"to_owner": 1}
    w = work(ctx, case_id)
    assert w["reason"] == reason and case(ctx, case_id)["assignee_id"] == ctx["owner"]
    assert notes(ctx, case_id)[-1].note.startswith(agent_work.REASONS[reason])
    state = one(ctx, "SELECT state FROM tasks WHERE id=:id", id=w["work_task_id"])["state"]
    assert state in ("cancelled", "failed")  # nothing left to spend money on


def test_nc_211_07_no_budget(wctx):
    ctx = wctx
    case_id = make(ctx)
    with ctx["admin"].begin() as c:
        c.execute(text("DELETE FROM budget_accounts WHERE id=:id"), {"id": ctx["accounts"]["agent2"]})
    assert step(ctx) == {"to_owner": 1} and work(ctx, case_id)["reason"] == "budget"


def test_nc_211_08_a_person_taking_the_viec_wins(wctx):
    ctx = wctx
    case_id = make(ctx)
    step(ctx)
    r = sign_in(ctx).post(f"/org/cases/{case_id}/assign", json={"assignee": {"type": "user", "id": str(ctx["owner"])}})
    assert r.status_code == 200, r.text
    assert step(ctx) == {"dropped": 1}
    w = work(ctx, case_id)
    assert w["reason"] == "taken_over"
    assert one(ctx, "SELECT state FROM tasks WHERE id=:id", id=w["work_task_id"])["state"] == "cancelled"
    cancelled = make(ctx, title="Soạn bài khác")
    assert sign_in(ctx).post(f"/org/cases/{cancelled}/cancel", json={"note": ""}).status_code == 200
    assert step(ctx) == {"dropped": 1} and case(ctx, cancelled)["status"] == "cancelled"


def test_nc_211_09_agents_take_only_what_they_can(wctx):
    ctx = wctx
    # not asked for; department not handed to AI; no agent there
    for item in ({"ai": False}, {"department": "sales"}, {"department": "service"}):
        assert case(ctx, make(ctx, **item))["assignee_type"] != "agent"
    with ctx["admin"].begin() as c:  # nobody to check
        c.execute(text("UPDATE agents SET status='suspended' WHERE id=:agent"), ctx)
    assert case(ctx, make(ctx))["assignee_type"] != "agent"
    with ctx["admin"].begin() as c:
        assert c.scalar(text("SELECT count(*) FROM agent_work WHERE organization_id=:a"), ctx) == 0
        c.execute(text("UPDATE agents SET status='active' WHERE id=:agent"), ctx)
    bad = body(ceo_plan=False, items=[{"department": "marketing", "title": "x", "ai": True, "app_brief": True}])
    assert sign_in(ctx).post("/org/requests", json=bad).status_code == 422


def test_nc_211_10_day_plan_viec_marked_ai_go_to_the_agent(wctx, monkeypatch):
    ctx = wctx
    evening = datetime.combine(datetime.now(VN).date(), datetime.min.time(), VN).replace(hour=20, minute=30)
    assert daily_plan.run_evening(engine(), ctx["a"], now=evening)["ceo"] == "asked"
    plan = {"rationale": "Cần khách hỏi.", "items": [
        {"department": "marketing", "title": "Soạn bài", "why": "Thêm khách hỏi", "ai": True},
        {"department": "sales", "title": "Soạn tin mời mua lại", "why": "Khách đến hạn", "ai": True},
        {"department": "marketing", "title": "Gọi báo đài", "why": "Tin tức"}]}
    models = use_response(monkeypatch, request_plan, plan)
    assert run_worker(ctx)[1] is None
    assert '"agents": {"marketing"' in models[0].prompts[0] and '"sales": "draft' not in models[0].prompts[0]
    assert daily_plan.apply(engine(), ctx["a"], now=evening) == 3
    with ctx["admin"].connect() as c:
        got = c.execute(text("""SELECT k.title, w.brief FROM agent_work w JOIN cases k ON k.id=w.case_id
          WHERE w.organization_id=:a"""), ctx).all()
    assert [tuple(r) for r in got] == [("Soạn bài", "Soạn bài. Thêm khách hỏi")]


def test_nc_211_11_only_the_pass_makes_checks(wctx, monkeypatch):
    ctx = wctx
    case_id = make(ctx)
    step(ctx)
    w = work(ctx, case_id)
    client = sign_in(ctx)
    task = {"title": "x", "input": {"work_id": str(w["id"])}, "assignee_type": "agent", "agent_id": str(ctx["agent"])}
    r = client.post("/org/tasks", json=task, headers={"Idempotency-Key": f"agent-work:{w['id']}:check:1"})
    assert r.status_code == 422
    with ctx["admin"].begin() as c:  # leave only the hand-made task to claim
        c.execute(text("UPDATE tasks SET state='cancelled' WHERE id=:id"), {"id": w["work_task_id"]})
    r = client.post("/org/tasks", json=task, headers={"Idempotency-Key": str(uuid4())})
    assert r.status_code in (200, 201), r.text
    client.post(f"/org/tasks/{r.json()['id']}/transition", json={"to": "ready", "expected_version": r.json()["version"]})
    models = use_response(monkeypatch, work_check, PASS)
    _run, error = run_worker(ctx)
    assert "does not check this work" in str(error) and not any(m.prompts for m in models)


def test_nc_211_12_the_checker_never_sees_customer_data():
    sales = {"summary": "s", "notes": [], "counts": {"due": 1}, "candidates_total": 1, "truncated": False,
             "drafts": [{"customer_name": "Bí Mật", "message": "Chào Bí Mật", "next_step": "Gọi sau hai ngày"}]}
    care = {"summary": "s", "notes": [], "tickets": [{"id": "x"}], "chats": [], "messages_allowed": True,
            "drafts": [{"reply": "Bí Mật"}], "review_drafts": [], "chat_drafts": []}
    ops = {"summary": "s", "items": [{"label": "Bí Mật", "kind": "reorder", "comment": "nhập thêm"}]}
    fin = {"summary": "s", "labels": {"x": "Bí Mật"}, "facts": {"x": 1}, "observations": []}
    for kind, report in (("sales", sales), ("customer_care", care), ("operations", ops), ("finance", fin)):
        assert "Bí Mật" not in json.dumps(work_check.view(kind, report), ensure_ascii=False)
    assert work_check.view("sales", sales)["drafts_written"] == 1
    with pytest.raises(ValueError, match="not checked"):
        work_check.view("research", {})
    big = {"viec": "gọi 0912345678", "report": {"summary": "x" * 20000}}
    prompt = work_check.build_prompt(big)
    assert "0912345678" not in prompt and len(prompt) < work_check.MAX_VIEW_CHARS + 200
    with pytest.raises(ValueError, match="feedback"):
        work_check.check(work_check.WorkCheck(verdict="redo", summary="x"))


def test_nc_211_13_tenant_and_finished_rows(wctx):
    ctx = wctx
    case_id = make(ctx)
    with tenant_transaction(engine(), TenantContext(ctx["b"])) as c:
        assert c.scalar(text("SELECT count(*) FROM agent_work")) == 0
        assert agent_work.run(c, ctx["b"]) == {}
    assert as_role(ctx, "viewer").get(f"/org/cases/{case_id}").status_code == 403
    sign_in(ctx).post(f"/org/cases/{case_id}/cancel", json={"note": ""})
    step(ctx)
    with pytest.raises(DBAPIError, match="already finished"), tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        c.execute(text("UPDATE agent_work SET feedback='x' WHERE case_id=:id"), {"id": case_id})


def test_nc_211_14_downgrade_refuses_to_lose_agent_work(wctx):
    make(wctx)
    result = subprocess.run(["alembic", "downgrade", "119_app_task_decisions"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    assert result.returncode != 0 and "would be lost" in result.stderr


def test_nc_211_15_long_brief_keeps_the_feedback():
    out = agent_work._brief({"brief": "b" * 500}, "f" * agent_work.MAX_FEEDBACK)
    assert len(out) == agent_work.MAX_BRIEF and out.endswith("f" * agent_work.MAX_FEEDBACK)
    assert owner_requests.Item(department="sales", title="x").ai is False
    assert timedelta(hours=agent_work.STUCK_HOURS) < timedelta(hours=24)  # before the Việc's own first reminder


def test_nc_211_16_one_broken_viec_does_not_stop_the_others(wctx, monkeypatch):
    # review #441 I1: the whole pass was one transaction, so one bad row rolled back every Việc of the organization
    ctx = wctx
    bad, good = make(ctx), make(ctx, title="Soạn bài khác")
    start = agent_work._start

    def breaks(conn, org, work, case, feedback=""):
        out = start(conn, org, work, case, feedback)
        if str(case["id"]) == str(bad):
            conn.execute(text("SELECT 1/0"))  # after the task was made: a real database error, half a step done
        return out

    monkeypatch.setattr(agent_work, "_start", breaks)
    assert step(ctx) == {"to_owner": 1, "started": 1}
    w = work(ctx, bad)
    assert (w["status"], w["reason"], w["work_task_id"]) == ("to_owner", "error", None)
    assert case(ctx, bad)["assignee_id"] == ctx["owner"] and work(ctx, good)["status"] == "working"
    assert notes(ctx, bad)[-1].note.startswith(agent_work.REASONS["error"])
    assert one(ctx, """SELECT count(*) AS n FROM tasks WHERE organization_id=:a AND state='ready'
      AND idempotency_key LIKE 'agent-work:%'""")["n"] == 1  # the half-made task is gone


def test_nc_211_17_a_passing_database_problem_is_tried_again(wctx, monkeypatch):
    ctx = wctx
    case_id = make(ctx)
    start = agent_work._start

    def deadlock(*_a, **_k):
        raise OperationalError("SELECT 1", {}, Exception("deadlock detected"))

    monkeypatch.setattr(agent_work, "_start", deadlock)
    assert step(ctx) == {"retry": 1} and case(ctx, case_id)["assignee_id"] == ctx["agent2"]
    monkeypatch.setattr(agent_work, "_start", start)
    assert step(ctx) == {"started": 1}


def test_nc_211_18_given_to_another_agent_drops_the_work(wctx):  # review L1
    ctx = wctx
    case_id = make(ctx)
    step(ctx)
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE cases SET assignee_id=:agent, version=version+1 WHERE id=:id"), ctx | {"id": case_id})
    assert step(ctx) == {"dropped": 1} and work(ctx, case_id)["reason"] == "taken_over"
    assert case(ctx, case_id)["assignee_id"] == ctx["agent"]


def test_nc_211_19_only_the_current_check_task_reads_the_work(wctx, monkeypatch):  # review L2
    ctx = wctx
    case_id = make(ctx)
    step(ctx)
    use_response(monkeypatch, marketing_agent, DRAFT)
    assert run_worker(ctx)[1] is None and step(ctx) == {"checking": 1}
    w = work(ctx, case_id)
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE tasks SET state='cancelled', version=version+1 WHERE id=:id"), {"id": w["check_task_id"]})
    client = sign_in(ctx)
    r = client.post("/org/tasks", json={"title": "x", "input": {"work_id": str(w["id"])}, "assignee_type": "agent",
                                        "agent_id": str(ctx["agent"])}, headers={"Idempotency-Key": str(uuid4())})
    assert r.status_code in (200, 201), r.text
    client.post(f"/org/tasks/{r.json()['id']}/transition", json={"to": "ready", "expected_version": r.json()["version"]})
    models = use_response(monkeypatch, work_check, PASS)
    _run, error = run_worker(ctx)
    assert "does not check this work" in str(error) and not any(m.prompts for m in models)


def test_nc_211_20_the_plan_marks_ai_only_where_an_agent_can(wctx, monkeypatch):  # review L3
    ctx = wctx
    evening = datetime.combine(datetime.now(VN).date(), datetime.min.time(), VN).replace(hour=20, minute=30)
    assert daily_plan.run_evening(engine(), ctx["a"], now=evening)["ceo"] == "asked"
    use_response(monkeypatch, request_plan, {"rationale": "Cần khách hỏi.", "items": [
        {"department": "marketing", "title": "Soạn bài", "why": "Thêm khách hỏi", "ai": True},
        {"department": "sales", "title": "Soạn tin mời mua lại", "why": "Khách đến hạn", "ai": True}]})
    assert run_worker(ctx)[1] is None
    report = one(ctx, "SELECT report FROM agent_reports WHERE organization_id=:a AND kind=:k ORDER BY created_at DESC LIMIT 1",
                 k=request_plan.REPORT_KIND)["report"]
    assert [(i["department"], i["ai"]) for i in report["items"]] == [("marketing", True), ("sales", False)]


def test_nc_211_21_a_checked_sales_viec_says_nothing_was_sent(wctx, monkeypatch):  # review I3
    ctx = wctx
    case_id = make(ctx)
    step(ctx)
    do_and_check(ctx, monkeypatch, PASS)
    monkeypatch.setattr(agent_work, "DRAFT_ROLES", ("marketing",))
    assert step(ctx) == {"passed": 1}
    assert "chưa gửi, vẫn chờ chủ duyệt" in notes(ctx, case_id)[-1].note

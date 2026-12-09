"""ONE-083 (ADR-0007 C04 PR2): CEO subtasks for every department, CEO summary of the daily brief."""
import json
from datetime import date

import pytest
from pydantic import ValidationError
from sqlalchemy import text

import briefing
import ceo_agent
import ceo_brief
import customer_care_agent
import engineering_agent
import finance_agent
import marketing_agent
import operations_agent
import product_agent
import sales_agent
import scheduler
import strategy_agent
from main import engine
from test_auth import sign_in
from test_budget import budget_context, context  # noqa: F401  (fixtures)
from test_ceo_agent import (  # noqa: F401
    cctx,
    decide,
    run_worker,
    subtask_approvals,
    subtasks,
    use_response,
)
from test_worker_model import model_ctx  # noqa: F401  (fixture)

PARSERS = {"finance": finance_agent, "auditor": finance_agent, "sales": sales_agent,
           "customer_care": customer_care_agent, "marketing": marketing_agent, "operations": operations_agent,
           "strategy": strategy_agent, "product": product_agent, "engineering": engineering_agent}


@pytest.fixture
def bctx(cctx):  # noqa: F811
    yield cctx
    with cctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("DELETE FROM daily_briefs WHERE organization_id IN (:a, :b)"), cctx)


def set_input(ctx, data):
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE tasks SET input=CAST(:input AS jsonb) WHERE id=:id"),
                  {"input": json.dumps(data, ensure_ascii=False), "id": ctx["worker_task"]})


def reports(ctx, kind):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM agent_reports WHERE organization_id=:a AND kind=:k"),
                         ctx | {"k": kind}).mappings().all()


def test_nc_083_01_every_subtask_role_gets_input_its_parser_accepts():
    assert set(ceo_agent.SUBTASK_ROLES) == set(PARSERS) | {"research"}
    assert "ceo" not in ceo_agent.SUBTASK_ROLES
    for role, module in PARSERS.items():
        data = ceo_agent.subtask_input(role, "x" * 500, today=date(2026, 12, 9)) | {"kind": "ceo_subtask"}
        module.parse_input(data)
    assert ceo_agent.subtask_input("finance", "Doanh thu?", today=date(2026, 12, 9)) == {
        "question": "Doanh thu?", "from": "2026-11-09", "to": "2026-12-08"}
    assert ceo_agent.subtask_input("research", "Q") == {"question": "Q"}
    ceo_agent.Subtask(title="t", role_key="research", brief="x" * 2000, priority=0)
    with pytest.raises(ValidationError):
        ceo_agent.Subtask(title="t", role_key="sales", brief="x" * 501, priority=0)
    with pytest.raises(ValidationError):
        ceo_agent.Subtask(title="t", role_key="ceo", brief="x", priority=0)


def test_nc_083_02_approved_finance_subtask_creates_a_runnable_task(bctx, monkeypatch):
    ctx = bctx
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE agents SET role_key='finance' WHERE id=:id"), {"id": ctx["agent2"]})
    plan = {"goal": "Thu nợ", "rationale": "Cần biết ai nợ.", "subtasks": [
        {"title": "Công nợ", "role_key": "finance", "brief": "Khách nào nợ quá hạn nhiều nhất?", "priority": 4}]}
    models = use_response(monkeypatch, ceo_agent, plan)
    _run, error = run_worker(ctx)
    assert error is None
    assert "finance (revenue, costs and receivables" in models[0].prompts[0]
    [approval] = subtask_approvals(ctx)
    assert decide(sign_in(ctx), approval["id"]).status_code == 200
    [task] = subtasks(ctx)
    assert task["agent_id"] == ctx["agent2"] and task["input"]["question"] == plan["subtasks"][0]["brief"]
    start, end, _q = finance_agent.parse_input(task["input"])
    assert (end - start).days == ceo_agent.PERIOD_DAYS - 1


def test_nc_083_03_ceo_summarizes_the_stored_brief(bctx, monkeypatch):
    ctx = bctx
    assert briefing.store(engine(), ctx["a"], "morning") is True
    set_input(ctx, {"brief": "morning"})
    answer = {"headline": "Tháng này chưa có mục tiêu", "summary": "Cần đặt mục tiêu để chia chỉ tiêu cho các phòng.",
              "focus": [{"key": "no_goals", "why": "Không có mục tiêu thì không đo được tiến độ."}]}
    models = use_response(monkeypatch, ceo_brief, answer)
    _run, error = run_worker(ctx)
    assert error is None
    prompt = models[0].prompts[0]
    assert "focus_keys" in prompt and '"no_goals"' in prompt
    [report] = reports(ctx, "ceo_brief")
    r = report["report"]
    assert r["brief_kind"] == "morning" and r["brief_stored"] is True and r["headline"] == answer["headline"]
    assert r["focus"][0]["label"].startswith("Tháng này chưa có mục tiêu")
    body = sign_in(ctx).get("/org/briefs", params={"kind": "morning"}).json()
    assert body["summary"]["headline"] == answer["headline"] and body["summary"]["focus"][0]["key"] == "no_goals"
    assert reports(ctx, "ceo_plan") == [] and subtask_approvals(ctx) == []


@pytest.mark.parametrize(("case", "answer"), [
    ("digits", {"headline": "Doanh thu đạt 50%", "summary": "Ổn.", "focus": []}),
    ("price", {"headline": "Ổn", "summary": "Giá năm trăm nghìn đồng.", "focus": []}),
    ("link", {"headline": "Ổn", "summary": "Xem thanhduc.vn để biết thêm.", "focus": []}),
    ("unknown_key", {"headline": "Ổn", "summary": "Ổn.", "focus": [{"key": "send_email", "why": "Gửi ngay."}]}),
    ("repeat_key", {"headline": "Ổn", "summary": "Ổn.", "focus": [{"key": "no_goals", "why": "A."},
                                                                  {"key": "no_goals", "why": "B."}]}),
])
def test_nc_083_04_bad_summary_stores_nothing(bctx, monkeypatch, case, answer):
    ctx = bctx
    set_input(ctx, {"brief": "morning"})
    use_response(monkeypatch, ceo_brief, answer)
    _run, error = run_worker(ctx)
    assert error is not None, case
    assert reports(ctx, "ceo_brief") == []


def test_nc_083_05_live_brief_when_not_stored_and_input_checks(bctx, monkeypatch):
    ctx = bctx
    set_input(ctx, {"brief": "evening"})
    use_response(monkeypatch, ceo_brief, {"headline": "Cuối ngày yên", "summary": "Không có việc tồn.", "focus": []})
    _run, error = run_worker(ctx)
    assert error is None
    [report] = reports(ctx, "ceo_brief")
    assert report["report"]["brief_stored"] is False
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM daily_briefs WHERE organization_id=:a"), ctx) == 0
    for bad in ({"brief": "noon"}, {"brief": "morning", "goal": "x"}, []):
        with pytest.raises(ValueError):
            ceo_brief.parse_input(bad)
    scheduler.validate_template("ceo", {"brief": "morning"}, None)
    scheduler.validate_template("ceo", {"goal": "Thu nợ"}, None)
    for bad in ({"brief": "noon"}, {"brief": "morning", "goal": "x"}, {}):
        with pytest.raises(ValueError):
            scheduler.validate_template("ceo", bad, None)


def test_nc_083_06_one_failing_organization_does_not_block_others(monkeypatch):
    """#190 L1: briefing.run_due keeps going after one organization fails."""
    monkeypatch.setattr(briefing, "due_organizations", lambda _engine, kind: ["bad", "good"] if kind == "morning" else [])

    def store(_engine, org, kind, _now=None):
        if org == "bad":
            raise RuntimeError("boom")
        return True

    monkeypatch.setattr(briefing, "store", store)
    assert briefing.run_due(None) == [("good", "morning")]

"""ONE-223: strategy, product, engineering and auditor also do internal Việc, checked by another agent."""
# ruff: noqa: F811
import json
import os
import subprocess

import agent_staff
import agent_work
import pytest
import request_plan
import work_check
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_agent_work211 import PASS, REDO, case, make, step, wctx, work  # noqa: F401  (fixture)
from test_auth import sign_in
from test_budget import budget_context, context  # noqa: F401  (fixtures)
from test_ceo_agent import cctx, run_worker, use_response  # noqa: F401
from test_request_plan189 import pctx as rctx  # noqa: F401
from test_worker_model import model_ctx  # noqa: F401  (fixture)

NEW = ("strategy", "product", "engineering", "auditor")


def switch(ctx, department, on=True):
    return sign_in(ctx).post("/org/agent-staff/departments", json={"department": department, "enabled": on})


def hire(ctx, role):
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE agents SET role_key=:r WHERE id=:id"), {"r": role, "id": ctx["agent2"]})


@pytest.mark.parametrize("department", NEW)
def test_nc_223_01_the_agent_works_and_another_one_checks(wctx, monkeypatch, department):
    ctx = wctx
    hire(ctx, department)
    off = make(ctx, department=department, title="Rà soát tháng này")
    assert case(ctx, off)["assignee_type"] != "agent"  # not switched on: as before
    assert switch(ctx, department).status_code == 200
    case_id = make(ctx, department=department, title="Rà soát tháng trước")
    assert (work(ctx, case_id)["worker_agent_id"], work(ctx, case_id)["checker_agent_id"]) == (ctx["agent2"], ctx["agent"])
    assert step(ctx) == {"started": 1}
    assert run_worker(ctx)[1] is None
    assert step(ctx) == {"checking": 1}
    models = use_response(monkeypatch, work_check, PASS)
    run, error = run_worker(ctx)
    assert error is None and run["agent_id"] == ctx["agent"]
    assert '"summary"' in models[0].prompts[0]
    assert step(ctx) == {"passed": 1}
    assert (case(ctx, case_id)["status"], case(ctx, case_id)["outcome_code"]) == ("done", "completed")


def test_nc_223_02_not_passed_twice_goes_to_the_owner(wctx, monkeypatch):
    ctx = wctx
    hire(ctx, "engineering")
    switch(ctx, "engineering")
    case_id = make(ctx, department="engineering")
    step(ctx)
    for expected in ("started", "to_owner"):
        assert run_worker(ctx)[1] is None
        assert step(ctx) == {"checking": 1}
        use_response(monkeypatch, work_check, REDO)
        assert run_worker(ctx)[1] is None
        assert step(ctx) == {expected: 1}
    row = case(ctx, case_id)
    assert (row["status"], row["assignee_type"], row["assignee_id"]) == ("open", "user", ctx["owner"])


def test_nc_223_03_switching_one_on_takes_nothing_from_people(wctx):
    ctx = wctx
    hire(ctx, "product")
    case_id = make(ctx, department="product", ai=False)
    before = case(ctx, case_id)
    r = switch(ctx, "product")
    assert r.status_code == 200 and (r.json()["to_owner"], r.json()["to_agent"]) == (0, 0)
    after = case(ctx, case_id)
    assert before["assignee_type"] is None and after["assignee_type"] is None and after["version"] == before["version"]
    rows = {d["department"]: d for d in sign_in(ctx).get("/org/agent-staff").json()["departments"]}
    assert rows["product"]["enabled"] and rows["product"]["work_only"] and not rows["marketing"]["work_only"]
    assert set(rows) == {*agent_staff.DEPARTMENT_ROLES, *NEW}


def test_nc_223_04_nobody_checks_himself_and_research_stays_out(wctx):
    ctx = wctx
    hire(ctx, "auditor")
    switch(ctx, "auditor")
    assert switch(ctx, "research").status_code == 422
    assert switch(ctx, "service").status_code == 422
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        role, worker, checker = agent_work.pick(c, "auditor")
        assert (role, worker, checker) == ("auditor", ctx["agent2"], ctx["agent"])
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE agents SET status='suspended' WHERE id=:agent"), ctx)
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        assert agent_work.pick(c, "auditor") is None  # only himself left


def test_nc_223_05_every_department_that_can_be_switched_on_is_told_to_the_ceo_and_can_be_checked():
    assert set(request_plan.AGENT_CAN) == set(agent_staff.SWITCHES)
    for role in agent_staff.SWITCHES.values():
        assert work_check.view(work_check.report_kind(role), {"summary": "s"})["summary"] == "s"


def test_nc_223_06_the_checker_reads_an_allow_list_only():
    out = json.dumps([
        work_check.view("strategy", {"summary": "s", "facts": {"x": "BÍ MẬT"}, "labels": {"x": "BÍ MẬT"},
                                     "goals": [{"title": "t", "secret": "BÍ MẬT"}]}),
        work_check.view("product", {"summary": "s", "plans": ["BÍ MẬT"], "products": ["BÍ MẬT"],
                                    "ideas": [{"title": "t", "about": ["BÍ MẬT"]}]}),
        work_check.view("engineering", {"summary": "s", "facts": {"x": "BÍ MẬT"}, "proposals": [{"title": "t"}]}),
        work_check.view("audit", {"summary": "s", "facts": {"x": "BÍ MẬT"}, "findings": [{"title": "t", "evidence": ["BÍ MẬT"]}]}),
    ], ensure_ascii=False)
    assert "BÍ MẬT" not in out and out.count('"t"') == 4


def test_nc_223_07_downgrade_refuses_while_a_new_department_is_on(wctx):
    hire(wctx, "strategy")
    switch(wctx, "strategy")
    result = subprocess.run(["alembic", "downgrade", "123_service_health"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    assert result.returncode != 0 and "turn the new departments off first" in result.stderr

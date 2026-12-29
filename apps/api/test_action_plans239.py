"""ONE-239 (ADR-0010): nothing ONE plans reaches an app before the owner approved the plan (synthetic data)."""
# ruff: noqa: F811
import inspect
import os
import subprocess
from datetime import date, datetime, timedelta

import action_plans
import kpis
import month_plan
import pytest
import staff_targets
import worker
from fastapi.testclient import TestClient
from main import app as api
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_app_briefs121 import as_app, connect
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401
from test_ledger import as_role
from test_month_plan183 import (  # noqa: F401
    VN,
    ctx,
    last_plan_by_person,
    plan_cases,
    run,
    scalar,
    set_goal,
)
from test_topup184 import WEDNESDAY, target

APP = ["content.read", "targets.read"]
JAN_2 = datetime(2027, 1, 2, 9, tzinfo=VN)


def seller(c):
    """The owner sells too, so the split has a person with a seller code."""
    with c["admin"].begin() as conn:
        conn.execute(text("""INSERT INTO staff_profiles(id, organization_id, user_id, department, capacity, seller_code,
            updated_by) VALUES (gen_random_uuid(), :a, :o, 'sales', 5, 'NV01', :o)"""), {"a": c["a"], "o": c["owner"]})


@pytest.fixture
def pctx(ctx, monkeypatch):
    """A month plan with items and people's targets, waiting for the owner on 02/01/2027."""
    seller(ctx)
    set_goal(ctx)
    last_plan_by_person(ctx, web_per_week=2, facebook_per_week=1)
    assert run(ctx)["content"] == "made"
    real = action_plans._today
    monkeypatch.setattr(action_plans, "_today", lambda c, now=None: real(c, now or JAN_2))
    yield ctx
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("DELETE FROM staff_profiles WHERE organization_id IN (:a, :b)"), ctx)


def plans(c, client=None):
    r = (client or sign_in(c)).get("/org/action-plans")
    assert r.status_code == 200, r.text
    return r.json()


def decide(c, plan, decision="approve", client=None, **body):
    return (client or sign_in(c)).post(f"/org/action-plans/{plan['id']}/decide", json={"decision": decision, **body})


def app_items(c, key, channel="wordpress"):
    with TestClient(api) as client:
        r = client.get(f"/ext/v1/content-plan?month=2027-01&channel={channel}", headers=as_app(c, key))
    assert r.status_code == 200, r.text
    return r.json()["items"]


def app_targets(c, key):
    with TestClient(api) as client:
        r = client.get("/ext/v1/staff-targets?month=2027-01", headers=as_app(c, key))
    assert r.status_code == 200, r.text
    return {i["kpi"]: i["target"] for i in r.json()["items"]}


def case_state(c):
    return tuple(scalar_row(c, "SELECT status, outcome_code FROM cases WHERE organization_id=:a AND process_key='month_plan'"))


def scalar_row(c, sql):
    with c["admin"].begin() as conn:
        return conn.execute(text(sql), c).one()


def test_nc_239_01_apps_see_nothing_before_the_owner_approves(pctx):
    key = connect(pctx, scopes=APP)["key"]
    [plan] = plans(pctx)["pending"]
    assert (plan["kind"], plan["period_start"], plan["expires_on"]) == ("month", "2027-01-01", "2027-01-07")
    assert plan["items"] and {t["kpi"] for t in plan["targets"]} >= {"sales.revenue"}
    assert app_items(pctx, key) == [] and app_items(pctx, key, "facebook_page") == [] and app_targets(pctx, key) == {}
    # An app that knows an id cannot take the item either.
    with TestClient(api) as client:
        r = client.post(f"/ext/v1/content-plan/{plan['items'][0]['id']}/accept", json={"app_ref": "BAI-1"},
                        headers=as_app(pctx, key))
    assert r.status_code == 404
    shown = sign_in(pctx).get("/org/content-plan?month=2027-01").json()["items"]
    assert shown and {i["state"] for i in shown} == {"proposed"}
    assert sign_in(pctx).get("/org/morning").json()["plans"] == 1


def test_nc_239_02_approve_hands_over_only_the_ticked_lines(pctx):
    key = connect(pctx, scopes=APP)["key"]
    [plan] = plans(pctx)["pending"]
    web = [i["id"] for i in plan["items"] if i["channel"] == "wordpress"]
    r = decide(pctx, plan, items=web[1:], targets=True)
    assert r.status_code == 200 and r.json()["targets"] is True
    future = [i["id"] for i in plan["items"] if i["id"] in web[1:] and i["planned_on"] >= "2027-01-02"]
    assert r.json()["items"] == len(future) and r.json()["dropped"] == len(plan["items"]) - len(future)
    assert {i["id"] for i in app_items(pctx, key) if i["status"] == "planned"} == set(future)
    assert not [i for i in app_items(pctx, key, "facebook_page") if i["status"] == "planned"]
    assert app_targets(pctx, key)["sales.revenue"] == next(t["target"] for t in plan["targets"] if t["kpi"] == "sales.revenue")
    assert case_state(pctx) == ("done", "completed")
    assert plans(pctx)["pending"] == [] and plans(pctx)["recent"][0]["status"] == "approved"
    assert plans(pctx)["recent"][0]["handed"] == len(future)
    assert decide(pctx, plan, items=web).status_code == 409  # answered once
    meta = scalar(pctx, "SELECT metadata FROM audit_events WHERE organization_id=:a AND action='action_plan.approve'")
    assert meta["items"] == len(future) and meta["targets"] is True


def test_nc_239_03_reject_voids_the_plan_and_the_month_can_be_planned_by_hand(pctx):
    key = connect(pctx, scopes=APP)["key"]
    [plan] = plans(pctx)["pending"]
    assert decide(pctx, plan, "reject").json() == {"status": "rejected", "items": 0, "dropped": len(plan["items"]),
                                                   "targets": False}
    assert app_items(pctx, key) == [] and app_targets(pctx, key) == {}
    assert case_state(pctx) == ("done", "not_needed")
    owner = sign_in(pctx)
    assert owner.get("/org/content-plan?month=2027-01").json()["items"] == []  # void lines clutter no page
    back = owner.post(f"/org/content-plan/items/{plan['items'][0]['id']}", json={"status": "planned"})
    assert back.status_code == 409  # restoring a line does not go round the refusal
    assert run(pctx) is None  # ONE does not propose the same month again
    with tenant_transaction(engine(), TenantContext(pctx["a"])) as c:  # a person's own split goes to the app at once
        staff_targets.split(c, pctx["a"], date(2027, 1, 1), {}, actor_id=pctx["owner"])
    assert app_targets(pctx, key)["sales.revenue"] > 0


def test_nc_239_04_unanswered_plan_expires(pctx):
    key = connect(pctx, scopes=APP)["key"]
    [plan] = plans(pctx)["pending"]
    assert action_plans.expire(engine(), pctx["a"], now=datetime(2027, 1, 7, 23, 50, tzinfo=VN)) == 0  # its last day
    late = datetime(2027, 1, 8, 0, 10, tzinfo=VN)
    with tenant_transaction(engine(), TenantContext(pctx["a"])) as c, pytest.raises(action_plans.Refused, match="expired"):
        action_plans.decide(c, pctx["a"], plan["id"], "approve", items=[i["id"] for i in plan["items"]],
                            user_id=pctx["owner"], now=late)
    assert action_plans.expire(engine(), pctx["a"], now=late) == 1
    assert action_plans.expire(engine(), pctx["a"], now=late) == 0
    assert app_items(pctx, key) == [] and app_targets(pctx, key) == {} and case_state(pctx) == ("done", "not_needed")
    assert plans(pctx)["recent"][0]["status"] == "expired" and decide(pctx, plan).status_code == 409


def test_nc_239_05_only_the_owner_decides_and_another_company_sees_nothing(pctx):
    [plan] = plans(pctx)["pending"]
    ids = [i["id"] for i in plan["items"]]
    with as_role(pctx, "admin") as admin:
        assert len(plans(pctx, admin)["pending"]) == 1
        assert decide(pctx, plan, client=admin, items=ids).status_code == 403
    with as_role(pctx, "operator") as operator:
        assert operator.get("/org/action-plans").status_code == 403
    with tenant_transaction(engine(), TenantContext(pctx["b"])) as c, pytest.raises(action_plans.Refused, match="not_found"):
        action_plans.decide(c, pctx["b"], plan["id"], "approve", items=ids, user_id=pctx["owner"])
    assert decide(pctx, plan, items=[]).status_code == 422  # nothing ticked is a refusal, said as one
    assert len(plans(pctx)["pending"]) == 1


def test_nc_239_06_lines_changed_while_waiting_stay_behind_the_gate(pctx):
    key = connect(pctx, scopes=APP)["key"]
    owner = sign_in(pctx)
    [plan] = plans(pctx)["pending"]
    line = f"/org/content-plan/items/{plan['items'][-1]['id']}"
    assert owner.post(line, json={"topic": "Chủ đề anh sửa"}).json()["state"] == "proposed"
    assert owner.post(line, json={"status": "skipped"}).json()["state"] == "skipped"
    assert owner.post(line, json={"status": "planned"}).json()["state"] == "proposed"
    assert app_items(pctx, key) == [] and app_items(pctx, key, "facebook_page") == []
    r = decide(pctx, plan, items=[plan["items"][-1]["id"]])
    assert r.json()["items"] == 1 and r.json()["targets"] is False
    assert app_targets(pctx, key) == {}  # the owner left the targets unticked
    sent = app_items(pctx, key, plan["items"][-1]["channel"])
    assert [i["topic"] for i in sent if i["status"] == "planned"] == ["Chủ đề anh sửa"]


def test_nc_239_07_saying_done_is_no_approval(pctx):
    owner = sign_in(pctx)
    case = scalar(pctx, "SELECT id FROM cases WHERE organization_id=:a AND process_key='month_plan'")
    assert owner.post(f"/org/my/cases/{case}/done", json={}).status_code == 409
    assert len(plans(pctx)["pending"]) == 1
    # A case from before the gate (its plan is no action plan) still closes with "Xong".
    with pctx["admin"].begin() as c:
        c.execute(text("UPDATE cases SET subject_ref = gen_random_uuid()::text, version = version + 1 WHERE id = :id"), {"id": case})
    assert owner.post(f"/org/my/cases/{case}/done", json={}).status_code == 200


def test_nc_239_08_a_hand_made_split_is_not_replaced(ctx):
    seller(ctx)
    try:
        with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
            kpis.set_target(c, ctx["a"], date(2027, 1, 1), "sales.revenue", 9_000_000, actor_id=ctx["owner"])
            staff_targets.split(c, ctx["a"], date(2027, 1, 1), {}, actor_id=ctx["owner"])
        set_goal(ctx)
        run(ctx)
        key = connect(ctx, scopes=APP)["key"]
        assert app_targets(ctx, key)["sales.revenue"] == 9_000_000
    finally:
        with ctx["admin"].begin() as c:
            c.execute(text("SET LOCAL session_replication_role = replica"))
            c.execute(text("DELETE FROM staff_profiles WHERE organization_id IN (:a, :b)"), ctx)


def test_nc_239_09_topup_waits_and_runs_out_before_the_next_one(ctx):
    target(ctx, 60)
    assert month_plan.run_topup(engine(), ctx["a"], now=WEDNESDAY)["content_items"] == 6
    [plan] = plans(ctx)["pending"]
    assert (plan["kind"], plan["expires_on"], len(plan["items"])) == ("topup", "2026-12-29", 6)
    assert action_plans.expire(engine(), ctx["a"], now=WEDNESDAY + timedelta(days=7)) == 1
    assert scalar(ctx, "SELECT count(*) FROM content_plan_items WHERE organization_id=:a AND status='planned'") == 0


def test_nc_239_10_a_pass_that_died_half_way_keeps_one_plan(ctx, monkeypatch):
    last_plan_by_person(ctx, web_per_week=2)
    real = month_plan.cases.open_case

    def broken(*_a, **_k):
        raise RuntimeError("died")
    monkeypatch.setattr(month_plan.cases, "open_case", broken)
    with pytest.raises(RuntimeError):
        run(ctx)
    monkeypatch.setattr(month_plan.cases, "open_case", real)
    summary = run(ctx)
    [plan] = plans(ctx)["pending"]
    assert summary["content"] == "made" and summary["content_items"] == len(plan["items"]) > 0
    assert len(plan_cases(ctx)) == 1


def test_nc_239_11_a_plan_is_answered_once_and_downgrade_refuses(pctx):
    [plan] = plans(pctx)["pending"]
    decide(pctx, plan, "reject")
    with pytest.raises(Exception, match="already decided"), pctx["admin"].begin() as c:
        c.execute(text("UPDATE action_plans SET status='approved' WHERE id=:id"), {"id": plan["id"]})
    result = subprocess.run(["alembic", "downgrade", "133_platform_notices"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    assert result.returncode != 0 and "action plans would be lost" in result.stderr


def mine(c):
    """What a person sees of their own targets in "Việc của tôi"."""
    with tenant_transaction(engine(), TenantContext(c["a"])) as conn:
        people = staff_targets.build(conn, c["a"], date(2027, 1, 1), date(2027, 1, 2), only=c["owner"])["people"]
    return {t["key"]: t["target"] for p in people for t in p["items"] if t["target"] is not None}


def test_nc_239_12_staff_see_targets_only_once_approved(pctx):
    [plan] = plans(pctx)["pending"]
    assert mine(pctx) == {}
    decide(pctx, plan, items=[], targets=True)
    assert mine(pctx)["sales.revenue"] > 0


def test_nc_239_13_a_target_set_by_hand_leaves_the_plan(pctx):
    key = connect(pctx, scopes=APP)["key"]
    [plan] = plans(pctx)["pending"]
    with tenant_transaction(engine(), TenantContext(pctx["a"])) as c:
        staff_targets.set_target(c, pctx["a"], date(2027, 1, 1), pctx["owner"], "sales.revenue", 7_000_000,
                                 actor_id=pctx["owner"])
    assert "sales.revenue" not in {t["kpi"] for t in plans(pctx)["pending"][0]["targets"]}
    assert app_targets(pctx, key) == {"sales.revenue": 7_000_000}
    decide(pctx, plan, "reject")
    assert app_targets(pctx, key) == {"sales.revenue": 7_000_000}


def test_nc_239_14_approving_without_the_targets_withdraws_them(pctx):
    [plan] = plans(pctx)["pending"]
    assert decide(pctx, plan, items=[i["id"] for i in plan["items"]]).json()["targets"] is False
    assert mine(pctx) == {}
    assert scalar(pctx, """SELECT count(*) FROM staff_targets WHERE organization_id=:a AND month='2027-01-01'
      AND source='formula' AND NOT (basis->>'rule' IN ('unset', 'left'))""") == 0


def test_nc_239_15_lines_whose_day_passed_are_not_handed_over(pctx):
    key = connect(pctx, scopes=APP)["key"]
    [plan] = plans(pctx)["pending"]
    ids = [i["id"] for i in plan["items"]]
    with tenant_transaction(engine(), TenantContext(pctx["a"])) as c:
        done = action_plans.decide(c, pctx["a"], plan["id"], "approve", items=ids, user_id=pctx["owner"],
                                   now=datetime(2027, 1, 7, 9, tzinfo=VN))
    past = [i["id"] for i in plan["items"] if i["planned_on"] < "2027-01-07"]
    assert past and done["dropped"] == len(past)
    sent = {i["id"] for ch in ("wordpress", "facebook_page") for i in app_items(pctx, key, ch) if i["status"] == "planned"}
    assert sent == set(ids) - set(past)


def test_nc_239_16_only_the_owner_brings_back_a_line_he_left_out(pctx):
    [plan] = plans(pctx)["pending"]
    left_out, ticked = plan["items"][-1]["id"], plan["items"][-2]["id"]
    assert decide(pctx, plan, items=[ticked]).status_code == 200
    line = f"/org/content-plan/items/{left_out}"
    with as_role(pctx, "admin") as admin:
        assert admin.post(line, json={"status": "planned"}).status_code == 403
        assert admin.post(f"/org/content-plan/items/{ticked}", json={"status": "planned"}).status_code == 200
    assert sign_in(pctx).post(line, json={"status": "planned"}).json()["state"] == "planned"


def test_nc_239_17_a_plan_answered_half_way_gets_nothing_more(ctx, monkeypatch):
    last_plan_by_person(ctx, web_per_week=2)
    key = connect(ctx, scopes=APP)["key"]
    real = month_plan.cases.open_case

    def broken(*_a, **_k):
        raise RuntimeError("died")
    monkeypatch.setattr(month_plan.cases, "open_case", broken)
    with pytest.raises(RuntimeError):
        run(ctx)
    monkeypatch.setattr(month_plan.cases, "open_case", real)
    [plan] = plans(ctx)["pending"]
    assert decide(ctx, plan, "reject").status_code == 200
    before = scalar(ctx, "SELECT count(*) FROM content_plan_items WHERE organization_id=:a")
    assert run(ctx) is None
    assert scalar(ctx, "SELECT count(*) FROM content_plan_items WHERE organization_id=:a") == before
    assert plan_cases(ctx) == [] and app_items(ctx, key) == []


def test_nc_239_18_a_line_left_as_a_proposal_in_an_approved_plan_stays_hidden(pctx):
    key = connect(pctx, scopes=APP)["key"]
    [plan] = plans(pctx)["pending"]
    web = [i["id"] for i in plan["items"] if i["channel"] == "wordpress"]
    decide(pctx, plan, items=web)
    with pctx["admin"].begin() as c:
        c.execute(text("UPDATE content_plan_items SET status='proposed' WHERE id=:id"), {"id": web[-1]})
    assert web[-1] not in {i["id"] for i in app_items(pctx, key)}


def test_nc_239_19_the_worker_voids_late_plans_and_picks_no_followups():
    loop = inspect.getsource(worker.main)
    assert loop.index("action_plans.expire(engine, org)") < loop.index("month_plan.run(engine, org)")
    assert "open_followups" not in loop

"""ONE-013 cost report tests: synthetic data in isolated PostgreSQL only."""
# Fixtures are imported from test_budget, so pytest arguments shadow the imports.
# ruff: noqa: F811
from datetime import date, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import cost_report
import pytest
from budget import reconcile
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_auth import sign_in
from test_budget import budget_context, context, operation, reserve_call  # noqa: F401

VN = ZoneInfo("Asia/Ho_Chi_Minh")


def today():
    return datetime.now(VN).date()


def report(client, start=None, end=None, group_by="day"):
    start = start or today()
    end = end or start
    return client.get("/org/cost-report", params={"from": str(start), "to": str(end), "group_by": group_by})


def spend(ctx, agent, reserved, actual=None, tokens=(None, None)):
    call = uuid4()
    assert reserve_call(ctx, agent, call, reserved)
    if actual is not None:
        assert operation(ctx, reconcile, call, actual, *tokens)
    return call


def snapshot(ctx):
    with ctx["admin"].connect() as c:
        ledger = c.scalar(text("SELECT count(*) FROM usage_ledger WHERE organization_id=:a"), ctx)
        audits = c.scalar(text("SELECT count(*) FROM audit_events WHERE organization_id=:a AND action NOT LIKE 'auth.%'"), ctx)
        budgets = c.execute(text("SELECT id,reserved_minor,spent_minor,overrun_at FROM budget_accounts WHERE organization_id=:a ORDER BY id"), ctx).all()
    return ledger, audits, budgets


def test_nc_013_03_totals_and_groups(budget_context):
    ctx = budget_context
    spend(ctx, ctx["agent"], 1000, 700, (10, 20))
    spend(ctx, ctx["agent"], 500, 300, (1, 2))
    spend(ctx, ctx["agent"], 400)
    client = sign_in(ctx)
    body = report(client).json()
    assert body["currency"] == "VND" and body["timezone"] == "Asia/Ho_Chi_Minh"
    assert body["totals"] == {"actual_minor": 1000, "open_reserved_minor": 400, "calls": 3,
                              "tokens_in": 11, "tokens_out": 22, "unknown_usage_calls": 0}
    assert [r["key"] for r in body["rows"]] == [str(today())]
    assert body["rows"][0]["actual_minor"] == 1000 and body["truncated"] is False
    by_agent = report(client, group_by="agent").json()["rows"]
    assert by_agent == [{"key": str(ctx["agent"]), "label": "test", "actual_minor": 1000, "open_reserved_minor": 400,
                         "calls": 3, "tokens_in": 11, "tokens_out": 22, "unknown_usage_calls": 0}]
    assert [r["key"] for r in report(client, group_by="task").json()["rows"]] == [str(ctx["task"])]
    assert [r["key"] for r in report(client, group_by="model").json()["rows"]] == ["fake/fake"]
    assert report(client, today() - timedelta(days=3), today() - timedelta(days=1)).json()["totals"]["calls"] == 0
    for group in cost_report.GROUPS:
        body = report(client, group_by=group).json()
        for metric, total in body["totals"].items():
            assert sum(r[metric] for r in body["rows"]) == total, (group, metric)


def test_nc_013_04_vietnam_day_boundary(budget_context):
    ctx = budget_context
    day = date(2026, 1, 15)
    # 23:30 on 15/01 in Vietnam is 16:30 UTC; 00:30 on 16/01 in Vietnam is 17:30 UTC.
    stamps = {"late": datetime(2026, 1, 15, 16, 30, tzinfo=ZoneInfo("UTC")), "next": datetime(2026, 1, 15, 17, 30, tzinfo=ZoneInfo("UTC"))}
    with ctx["admin"].begin() as c:
        for amount, stamp in ((111, stamps["late"]), (222, stamps["next"])):
            call = uuid4()
            for kind, value in (("reserve", amount), ("actual", amount), ("release", amount)):
                c.execute(text("""INSERT INTO usage_ledger(id,organization_id,task_run_id,call_id,provider,model,kind,amount_minor,created_at)
                  VALUES (:id,:o,:run,:call,'fake','fake',:kind,:amount,:at)"""),
                  {"id": uuid4(), "o": ctx["a"], "run": ctx["run"], "call": call, "kind": kind, "amount": value, "at": stamp})
    client = sign_in(ctx)
    assert report(client, day).json()["totals"]["actual_minor"] == 111
    assert report(client, day + timedelta(days=1)).json()["totals"]["actual_minor"] == 222
    rows = report(client, day, day + timedelta(days=1)).json()["rows"]
    assert [(r["key"], r["actual_minor"]) for r in rows] == [("2026-01-15", 111), ("2026-01-16", 222)]


def test_nc_013_01_tenant_isolation(budget_context):
    ctx = budget_context
    spend(ctx, ctx["agent"], 1000, 900)
    client = sign_in(ctx)
    assert report(client).json()["totals"]["actual_minor"] == 900
    with ctx["admin"].begin() as c:
        c.execute(text("INSERT INTO memberships(id,organization_id,user_id,role,status) VALUES (:id,:o,:u,'owner','active')"), {"id": uuid4(), "o": ctx["b"], "u": ctx["owner"]})
    assert client.post("/auth/switch-org", json={"organization_id": str(ctx["b"])}).status_code == 200
    body = report(client, group_by="agent").json()
    assert body["totals"]["calls"] == 0 and body["rows"] == [] and body["budgets"] == []
    with tenant_transaction(engine(), TenantContext(ctx["b"])) as c:
        assert cost_report.build_report(c, ctx["b"], today(), today())["totals"]["actual_minor"] == 0
        with pytest.raises(ValueError, match="tenant mismatch"):
            cost_report.build_report(c, ctx["a"], today(), today())


def test_nc_013_02_rbac(budget_context):
    ctx = budget_context
    assert report(ctx["client"]).status_code == 401
    assert report(sign_in(ctx, "viewer")).status_code == 403
    ctx["client"].cookies.clear()
    assert report(sign_in(ctx)).status_code == 200
    ctx["client"].cookies.clear()
    viewer = sign_in(ctx, "viewer")
    for role, status in (("operator", 403), ("admin", 200), ("viewer", 403)):
        with ctx["admin"].begin() as c:
            c.execute(text("UPDATE memberships SET role=:r WHERE id=:id"), {"r": role, "id": ctx["member_viewer"]})
        assert report(viewer).status_code == status, role


@pytest.mark.parametrize("params", [
    {"from": "2026-02-02", "to": "2026-02-01"},
    {"from": "2026-01-01", "to": "2026-04-03"},
    {"from": "2026-01-01", "to": "2026-01-02", "group_by": "provider; DROP TABLE tasks"},
    {"from": "01/01/2026", "to": "2026-01-02"},
    {"to": "2026-01-02"},
    {"from": "9999-12-31", "to": "9999-12-31"},
    {"from": "1999-12-31", "to": "2000-01-01"},
    {"from": "2100-12-31", "to": "2101-01-01"},
])
def test_nc_013_05_invalid_filters(budget_context, params):
    assert sign_in(budget_context).get("/org/cost-report", params=params).status_code == 422


def test_nc_013_05_max_range_allowed(budget_context):
    start = date(2026, 1, 1)
    client = sign_in(budget_context)
    assert report(client, start, start + timedelta(days=cost_report.MAX_DAYS - 1)).status_code == 200
    assert report(client, date(2100, 12, 31)).status_code == 200
    assert report(client, date(2000, 1, 1)).status_code == 200


def test_one_014_totals_and_rows_share_one_statement(budget_context, monkeypatch):
    ctx = budget_context
    spend(ctx, ctx["agent"], 100, 50)
    statements = []
    original = cost_report.text
    monkeypatch.setattr(cost_report, "text", lambda sql: statements.append(sql) or original(sql))
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        body = cost_report.build_report(c, ctx["a"], today(), today(), "agent")
    assert body["totals"]["actual_minor"] == 50 == body["rows"][0]["actual_minor"]
    assert sum("FROM usage_ledger r" in sql for sql in statements) == 1


def test_nc_013_06_budget_status_and_consistency(budget_context):
    ctx = budget_context
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE budget_accounts SET limit_minor=1000 WHERE id=:id"), {"id": ctx["accounts"]["agent"]})
        c.execute(text("UPDATE budget_accounts SET limit_minor=100 WHERE id=:id"), {"id": ctx["accounts"]["agent2"]})
    spend(ctx, ctx["agent"], 800, 850)
    client = sign_in(ctx)
    budgets = {b["id"]: b for b in report(client).json()["budgets"]}
    assert set(budgets) == {str(v) for v in ctx["accounts"].values()}
    agent = budgets[str(ctx["accounts"]["agent"])]
    assert (agent["spent_minor"], agent["reserved_minor"], agent["remaining_minor"], agent["status"]) == (850, 0, 150, "warning")
    assert budgets[str(ctx["accounts"]["org"])]["status"] == "ok"
    assert budgets[str(ctx["accounts"]["agent2"])]["status"] == "ok"
    spend(ctx, ctx["agent"], 100, 400)
    agent = {b["id"]: b for b in report(client).json()["budgets"]}[str(ctx["accounts"]["agent"])]
    assert (agent["remaining_minor"], agent["status"]) == (0, "overrun")
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE budget_accounts SET overrun_at=NULL WHERE id=:id"), {"id": ctx["accounts"]["agent"]})
    agent = {b["id"]: b for b in report(client).json()["budgets"]}[str(ctx["accounts"]["agent"])]
    assert agent["status"] == "exceeded"
    assert report(client).json()["consistency_issues"] == 0
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE budget_accounts SET reserved_minor=reserved_minor+5 WHERE id=:id"), {"id": ctx["accounts"]["org"]})
    assert report(client).json()["consistency_issues"] == 1


def test_nc_013_03_unknown_usage_counted(budget_context):
    ctx = budget_context
    spend(ctx, ctx["agent"], 300)
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE task_runs SET status='failed',error_code='usage_unknown',finished_at=now() WHERE id=:id"), {"id": ctx["run"]})
    totals = report(sign_in(ctx)).json()["totals"]
    assert (totals["open_reserved_minor"], totals["unknown_usage_calls"], totals["actual_minor"]) == (300, 1, 0)


def test_nc_013_07_report_is_read_only(budget_context):
    ctx = budget_context
    spend(ctx, ctx["agent"], 1000, 600)
    spend(ctx, ctx["agent"], 200)
    before = snapshot(ctx)
    client = sign_in(ctx)
    for group in cost_report.GROUPS:
        assert report(client, group_by=group).status_code == 200
    assert snapshot(ctx) == before
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        cost_report.build_report(c, ctx["a"], today(), today())
        with pytest.raises(DBAPIError, match="read-only transaction"):
            c.execute(text("UPDATE budget_accounts SET limit_minor=limit_minor WHERE id=:id"), {"id": ctx["accounts"]["org"]})


def test_rows_are_capped(budget_context, monkeypatch):
    ctx = budget_context
    spend(ctx, ctx["agent"], 10, 10)
    with ctx["admin"].begin() as c:
        for offset in (1, 2):
            c.execute(text("""INSERT INTO usage_ledger(id,organization_id,task_run_id,call_id,provider,model,kind,amount_minor,created_at)
              VALUES (:id,:o,:run,:call,'fake','fake','reserve',1,:at)"""),
              {"id": uuid4(), "o": ctx["a"], "run": ctx["run"], "call": uuid4(), "at": datetime.now(VN) - timedelta(days=offset)})
    monkeypatch.setattr(cost_report, "MAX_ROWS", 2)
    body = report(sign_in(ctx), today() - timedelta(days=2), today()).json()
    assert body["truncated"] is True and len(body["rows"]) == 2 and body["totals"]["calls"] == 3
    assert [r["key"] for r in body["rows"]] == [str(today() - timedelta(days=2)), str(today() - timedelta(days=1))]

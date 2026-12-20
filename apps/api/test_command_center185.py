"""ONE-185 (CC1): CEO Command Center, the whole company on the home page, counted by code."""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import command_center
import pytest
from sqlalchemy import text
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_ledger import as_role

NOW = datetime.now(UTC)


@pytest.fixture
def cc(context):  # noqa: F811
    yield context
    with context["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("case_events", "cases"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), context)


def add(ctx, org, process, step, department, *, assignee=None, escalation=0, due=None, status="open",
        closed=None, title="Việc thử"):
    with ctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO cases(id, organization_id, process_key, process_version, title, status, step_key,
            step_due_at, department, assignee_type, assignee_id, escalation, closed_at, created_by)
          VALUES (:id, :org, :p, 1, :title, :status, :step, :due, :dept, :at, :aid, :esc, :closed, :owner)"""),
                  {"id": uuid4(), "org": org, "p": process, "title": title, "status": status, "step": step,
                   "due": None if status != "open" else due, "dept": department,
                   "at": "user" if assignee else None, "aid": assignee, "esc": escalation, "closed": closed,
                   "owner": ctx["owner"] if org == ctx["a"] else None})


def seed(ctx):
    a, me = ctx["a"], ctx["owner"]
    late = NOW - timedelta(hours=2)
    add(ctx, a, "manual", "do", "sales", assignee=me)                         # doing
    add(ctx, a, "manual", "do", "sales", assignee=me, due=late)               # doing, overdue
    add(ctx, a, "manual", "do", "marketing")                                  # unassigned
    add(ctx, a, "collect", "wait1", "finance")                                # waiting (system step)
    add(ctx, a, "manual", "check", "sales", assignee=me, title="Nghiệm thu báo giá")  # accept, mine
    add(ctx, a, "manual", "check", "sales", assignee=ctx["viewer"])           # accept, not mine
    add(ctx, a, "manual", "do", "finance", assignee=me, escalation=3, due=late, title="Thu nợ kẹt")  # exception
    add(ctx, a, "manual", "do", "sales", status="done", closed=datetime.now(UTC))                    # done this month
    add(ctx, a, "manual", "do", "sales", status="cancelled", closed=NOW - timedelta(minutes=5))      # not counted
    add(ctx, ctx["b"], "manual", "do", "sales", escalation=3)                 # other tenant


def get(client):
    r = client.get("/org/command-center")
    assert r.status_code == 200, r.text
    return r.json()


def test_nc_185_01_states_departments_and_needs(cc):
    seed(cc)
    body = get(sign_in(cc))
    t = body["cases"]
    assert {k: t[k] for k in ("open", "doing", "unassigned", "waiting", "accept", "exception", "overdue", "done_month")} \
        == {"open": 7, "doing": 2, "unassigned": 1, "waiting": 1, "accept": 2, "exception": 1, "overdue": 2,
            "done_month": 1}
    assert t["percent"] == 12  # 1 done / (1 + 7 open)
    sales = next(d for d in body["departments"] if d["key"] == "sales")
    assert sales == {"key": "sales", "name": "Bán hàng", "open": 4, "overdue": 1, "late": 1, "done_month": 1,
                     "exception": 0, "percent": 20}
    finance = next(d for d in body["departments"] if d["key"] == "finance")
    # ONE-198 (A4): an overdue Việc waiting for the owner is not counted again as late.
    assert finance["exception"] == 1 and finance["overdue"] == 1 and finance["late"] == 0
    assert t["late"] == 1
    # Waiting for the owner first, then most late, then most open.
    assert [d["key"] for d in body["departments"]][:2] == ["finance", "sales"]
    # Needs you: the owner's exception first, then the acceptance waiting for this person only.
    assert [(n["title"], n["state"]) for n in body["needs_you"]] == [("Thu nợ kẹt", "exception"),
                                                                    ("Nghiệm thu báo giá", "accept")]
    assert body["needs_you_total"] == 2
    assert body["needs_you"][0]["overdue"] is True and body["needs_you"][0]["department_name"] == "Tài chính"
    assert body["approvals_pending"] == 0
    g = body["goals"]
    assert g["revenue"]["target_minor"] is None and g["revenue"]["percent"] is None
    assert set(g["kpi_status"]) == {"on_track", "behind", "no_target", "no_data"}


def test_nc_185_02_every_number_opens_its_list(cc):
    seed(cc)
    client = sign_in(cc)
    t = get(client)["cases"]
    for view, key in (("doing", "doing"), ("unassigned", "unassigned"), ("waiting", "waiting"), ("accept", "accept"),
                      ("exceptions", "exception"), ("overdue", "overdue"), ("open", "open"),
                      ("done_month", "done_month")):
        r = client.get("/org/cases", params={"view": view})
        assert r.status_code == 200, r.text
        assert len(r.json()["cases"]) == t[key], view
    by_dept = client.get("/org/cases", params={"view": "open", "department": "sales"}).json()
    assert by_dept["department"] == "sales" and len(by_dept["cases"]) == 4
    assert client.get("/org/cases", params={"department": "nope"}).status_code == 422
    assert client.get("/org/cases", params={"view": "nope"}).status_code == 422


def test_nc_185_03_admin_only_and_tenant(cc):
    seed(cc)
    operator = as_role(cc, "operator")
    assert operator.get("/org/command-center").status_code == 403
    viewer = as_role(cc, "viewer")
    assert viewer.get("/org/command-center").status_code == 403


def test_nc_185_04_state_rule():
    s = command_center.state_of
    assert s("manual", "do", unassigned=False, escalation=3) == "exception"
    assert s("manual", "check", unassigned=True, escalation=0) == "accept"
    assert s("collect", "wait1", unassigned=True, escalation=2) == "waiting"
    assert s("manual", "do", unassigned=True, escalation=0) == "unassigned"
    assert s("unknown_process", "x", unassigned=False, escalation=0) == "doing"
    assert command_center.percent(1, 0) is None and command_center.percent(1, 3) == 33


def test_nc_185_05_goal_percent(cc):
    with cc["admin"].begin() as c:
        c.execute(text("""INSERT INTO goals(id, organization_id, month, goal_key, target_minor, set_by)
          VALUES (:id, :a, date_trunc('month', now() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date, 'revenue', 10000000, :o)"""),
                  {"id": uuid4(), "a": cc["a"], "o": cc["owner"]})
    try:
        g = get(sign_in(cc))["goals"]
        assert g["revenue"]["target_minor"] == 10_000_000
        assert g["revenue"]["actual_minor"] == 0 and g["revenue"]["percent"] == 0
    finally:
        with cc["admin"].begin() as c:
            c.execute(text("SET LOCAL session_replication_role = replica"))
            c.execute(text("DELETE FROM goals WHERE organization_id = :a"), cc)

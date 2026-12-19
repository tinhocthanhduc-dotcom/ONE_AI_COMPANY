"""ONE-181: the app reports where its record stands, ONE gives its verdict on each finished brief (synthetic data)."""
# ruff: noqa: F811
import os
import subprocess
from datetime import UTC, date, datetime, timedelta

import brief_review
import pytest
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_app_briefs121 import as_app, connect, make_brief, results, row, sign_in
from test_auth import context  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401


@pytest.fixture
def ctx(mctx):
    import main
    for key in [k for k in main._buckets if k and str(k[0]).startswith("app-")]:
        main._buckets.pop(key, None)
    yield mctx
    with mctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("case_events", "cases", "app_results", "app_briefs", "app_tasks", "connected_apps", "inquiries"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), mctx)
        c.execute(text("""DELETE FROM audit_events WHERE organization_id IN (:a, :b)
          AND (action LIKE 'connected_app.%' OR action LIKE 'app_%' OR action LIKE 'case.%')"""), mctx)


def past_brief(c, app_id, days_ago=10, **values):
    today = date.today()
    return make_brief(c, app_id, start_on=(today - timedelta(days=days_ago + 20)).isoformat(),
                      due_on=(today - timedelta(days=days_ago)).isoformat(), **values)


def send_accept(c, made, brief, ref):
    assert sign_in(c).post(f"/org/app-briefs/{brief['id']}/send").json()["status"] == "sent"
    r = c["client"].post(f"/ext/v1/briefs/{brief['id']}/accept", json={"app_ref": ref}, headers=as_app(c, made["key"]))
    assert r.status_code == 200, r.text


def run(c, now=None):
    with tenant_transaction(engine(), TenantContext(c["a"])) as conn:
        return brief_review.run(conn, c["a"], now=now)


def brief_row(c, brief_id):
    with c["admin"].begin() as conn:
        return conn.execute(text("SELECT * FROM app_briefs WHERE id=:id"), {"id": brief_id}).mappings().one()


def review_cases(c):
    with c["admin"].begin() as conn:
        return conn.execute(text("""SELECT c.title, c.status, c.assignee_id, c.subject_ref, c.department,
          (SELECT e.note FROM case_events e WHERE e.case_id = c.id AND e.kind = 'created') AS note
          FROM cases c WHERE c.organization_id = :a AND c.process_key = 'brief_review' ORDER BY c.created_at"""),
                            c).mappings().all()


def test_nc_181_01_verdict_rules():
    assert brief_review.verdict(20, 5, {"inquiries": 20, "orders": 6}) == ("met", 100)
    assert brief_review.verdict(20, 5, {"inquiries": 25, "orders": 3}) == ("partly", 60)
    assert brief_review.verdict(20, 0, {"inquiries": 9}) == ("missed", 45)
    assert brief_review.verdict(0, 4, {"orders": 4}) == ("met", 100)
    assert brief_review.verdict(0, 0, {"inquiries": 50}) == ("no_goal", None)
    assert brief_review.verdict(10, 0, {}) == ("missed", 0)


def test_nc_181_02_app_reports_state_of_accepted_brief_only(ctx):
    made = connect(ctx)
    other = connect(ctx, name="App khác")
    brief = make_brief(ctx, made["id"])
    url = f"/ext/v1/briefs/{brief['id']}/state"
    headers = as_app(ctx, made["key"])
    assert ctx["client"].post(url, json={"state": "running"}, headers=headers).status_code == 404  # draft
    assert sign_in(ctx).post(f"/org/app-briefs/{brief['id']}/send").status_code == 200
    headers = as_app(ctx, made["key"])
    assert ctx["client"].post(url, json={"state": "running"}, headers=headers).status_code == 409  # not accepted
    assert ctx["client"].post(f"/ext/v1/briefs/{brief['id']}/accept", json={"app_ref": "C-1"},
                              headers=headers).status_code == 200
    assert ctx["client"].post(url, json={"state": "running"}, headers=headers).json() == {"id": brief["id"],
                                                                                          "state": "running"}
    assert ctx["client"].post(url, json={"state": "running"}, headers=headers).status_code == 200  # repeat
    assert ctx["client"].post(url, json={"state": "done"}, headers=headers).status_code == 422
    assert ctx["client"].post(url, json={"state": "ended", "x": 1}, headers=headers).status_code == 422
    assert ctx["client"].post(url, json={"state": "ended"}, headers=as_app(ctx, other["key"])).status_code == 404
    tasks_only = connect(ctx, scopes=["tasks.write"], name="App việc")
    assert ctx["client"].post(url, json={"state": "ended"}, headers=as_app(ctx, tasks_only["key"])).status_code == 401
    stored = brief_row(ctx, brief["id"])
    assert stored["app_state"] == "running" and stored["app_state_at"] is not None
    assert sign_in(ctx).get("/org/app-briefs").json()["briefs"][0]["app_state"] == "running"


def test_nc_181_03_finished_brief_gets_one_verdict_and_one_case_for_owner(ctx):
    made = connect(ctx)
    brief = past_brief(ctx, made["id"], goal_inquiries=10, goal_orders=2)
    send_accept(ctx, made, brief, "C-2612-1")
    month = date.fromisoformat(brief["due_on"]).replace(day=1).isoformat()[:7]
    this = date.today().replace(day=1).isoformat()[:7]
    months = sorted({month, this})
    r = results(ctx, made["key"], [row(1, month=month, brief_id=brief["id"],
                                       metrics={"inquiries": 12, "orders": 1, "revenue_minor": 900_000, "posts": 4})],
                months=months)
    assert r.status_code == 200, r.text
    assert run(ctx) == 1
    stored = brief_row(ctx, brief["id"])
    assert stored["outcome"] == "partly" and stored["outcome_at"] is not None
    assert stored["outcome_metrics"] == {"inquiries": 12, "orders": 1, "revenue_minor": 900_000, "posts": 4,
                                         "goal_inquiries": 10, "goal_orders": 2, "ratio_pct": 50}
    [case] = review_cases(ctx)
    assert case["status"] == "open" and case["assignee_id"] == ctx["owner"] and case["department"] == "owner"
    assert case["subject_ref"] == brief["id"] and case["title"].endswith("– Đạt một phần")
    assert case["note"] == "Đạt một phần: 12/10 khách hỏi, 1/2 đơn, doanh thu 900.000 đ, 4 bài"
    assert run(ctx) == 0 and len(review_cases(ctx)) == 1  # once
    assert sign_in(ctx).post(f"/org/app-briefs/{brief['id']}/cancel").status_code == 409  # over
    with pytest.raises(DBAPIError), ctx["admin"].begin() as c:
        c.execute(text("UPDATE app_briefs SET outcome='met', version=version+1 WHERE id=:id"), {"id": brief["id"]})
    listed = sign_in(ctx).get("/org/app-briefs").json()["briefs"]
    assert [(b["id"], b["outcome"]) for b in listed if b["id"] == brief["id"]] == [(brief["id"], "partly")]


def test_nc_181_04_sent_but_never_taken_and_open_briefs(ctx):
    made = connect(ctx)
    never = past_brief(ctx, made["id"])
    assert sign_in(ctx).post(f"/org/app-briefs/{never['id']}/send").status_code == 200
    recent = past_brief(ctx, made["id"], days_ago=1)  # due yesterday: results may still come in
    send_accept(ctx, made, recent, "C-2")
    running = make_brief(ctx, made["id"])  # due in 20 days
    send_accept(ctx, made, running, "C-3")
    draft = past_brief(ctx, made["id"])  # never sent: no verdict
    assert ctx["a"] in brief_review.due_organizations(engine())
    assert run(ctx) == 1
    assert brief_row(ctx, never["id"])["outcome"] == "not_taken"
    # Review #382 L1: the app no longer sees a brief ONE judged not taken, and cannot take it any more.
    headers = as_app(ctx, made["key"])
    assert never["id"] not in [b["id"] for b in ctx["client"].get("/ext/v1/briefs", headers=headers).json()["briefs"]]
    assert ctx["client"].post(f"/ext/v1/briefs/{never['id']}/accept", json={"app_ref": "C-9"},
                              headers=headers).status_code == 409
    for b in (recent, running, draft):
        assert brief_row(ctx, b["id"])["outcome"] is None
    [case] = review_cases(ctx)
    assert case["note"] == "App chưa nhận: 0/20 khách hỏi, 0/5 đơn"


def test_nc_181_05_ended_in_app_gets_verdict_after_lag(ctx):
    made = connect(ctx)
    brief = make_brief(ctx, made["id"], goal_inquiries=0, goal_orders=0)
    send_accept(ctx, made, brief, "C-4")
    r = ctx["client"].post(f"/ext/v1/briefs/{brief['id']}/state", json={"state": "ended"},
                           headers=as_app(ctx, made["key"]))
    assert r.status_code == 200
    assert run(ctx) == 0  # the app's last figures may still be on their way
    later = datetime.now(UTC) + brief_review.REPORT_LAG + timedelta(minutes=1)
    assert run(ctx, now=later) == 1
    assert brief_row(ctx, brief["id"])["outcome"] == "no_goal"
    assert review_cases(ctx)[0]["title"].endswith("– Không đặt mục tiêu")


def test_nc_181_06_other_organization_untouched(ctx):
    made = connect(ctx)
    brief = past_brief(ctx, made["id"])
    send_accept(ctx, made, brief, "C-5")
    with tenant_transaction(engine(), TenantContext(ctx["b"])) as conn:
        assert brief_review.run(conn, ctx["b"]) == 0
    assert brief_row(ctx, brief["id"])["outcome"] is None


def test_nc_181_07_downgrade_refuses_to_drop_verdicts(ctx):
    made = connect(ctx)
    brief = past_brief(ctx, made["id"])
    send_accept(ctx, made, brief, "C-6")
    assert run(ctx) == 1
    result = subprocess.run(["alembic", "downgrade", "105_platform_org_delete"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    raised = [line for line in result.stderr.splitlines() if line.startswith("sqlalchemy.exc.")]
    assert result.returncode != 0
    expected = ("sqlalchemy.exc.ProgrammingError: (psycopg.errors.RaiseException) "
                "brief states or verdicts would be lost")
    assert raised == [expected]
    with ctx["admin"].begin() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == "110_content_skipped_by_app"

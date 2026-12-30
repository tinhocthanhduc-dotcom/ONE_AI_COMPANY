"""ONE-192: every evening ONE plans tomorrow from today's results; the CEO splits it and the Việc are made without
waiting for the owner (founder 19/12/2026); the morning brief follows today's and yesterday's plan."""
# ruff: noqa: F811
import json
import os
import subprocess
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import briefing
import daily_plan
import pytest
import request_plan
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_budget import budget_context, context  # noqa: F401  (fixtures)
from test_ceo_agent import cctx, run_worker, use_response  # noqa: F401
from test_request_plan189 import PLAN, connect_app, count
from test_request_plan189 import pctx as rctx  # noqa: F401
from test_worker_model import model_ctx  # noqa: F401  (fixture)

VN = ZoneInfo("Asia/Ho_Chi_Minh")
TODAY = datetime.now(VN).date()
EVENING = datetime.combine(TODAY, datetime.min.time(), VN).replace(hour=20, minute=30)


@pytest.fixture
def dctx(rctx):
    yield rctx
    with rctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("DELETE FROM auto_plans WHERE organization_id IN (:a, :b)"), rctx)
        c.execute(text("""DELETE FROM audit_events WHERE organization_id IN (:a, :b) AND (action LIKE 'request.%'
          OR action = 'auto_plan.day')"""), rctx)


def day_request(c, day):
    with c["admin"].connect() as conn:
        return conn.execute(text("""SELECT r.* FROM auto_plans p JOIN owner_requests r
            ON r.id = CAST(p.summary->>'request_id' AS uuid)
          WHERE p.organization_id = :a AND p.kind = 'day' AND p.period_start = :d"""),
                            {"a": c["a"], "d": day}).mappings().first()


def status(c, day):
    with tenant_transaction(engine(), TenantContext(c["a"])) as conn:
        return daily_plan.status(conn, day)


def test_nc_192_01_evening_plan_ceo_split_becomes_viec(dctx, monkeypatch):
    ctx = dctx
    connect_app(ctx)
    early = EVENING.replace(hour=19, minute=59)
    assert daily_plan.run_evening(engine(), ctx["a"], now=early) is None
    summary = daily_plan.run_evening(engine(), ctx["a"], now=EVENING)
    tomorrow = TODAY + timedelta(days=1)
    assert summary["day"] == tomorrow.isoformat() and summary["ceo"] == "asked" and summary["task_id"]
    assert daily_plan.run_evening(engine(), ctx["a"], now=EVENING + timedelta(minutes=50)) is None  # once a day
    req = day_request(ctx, tomorrow)
    assert req["title"] == f"Kế hoạch ngày {tomorrow:%d/%m}" and req["due_on"] == tomorrow and req["status"] == "open"
    assert req["result"].startswith(f"Lập kế hoạch làm việc cho ngày {tomorrow:%d/%m}") and "Hôm nay: xong" in req["result"]
    assert daily_plan.apply(engine(), ctx["a"], now=EVENING) == 0  # the CEO has not answered yet
    models = use_response(monkeypatch, request_plan, PLAN)
    run, error = run_worker(ctx)
    assert error is None and str(run["task_id"]) == summary["task_id"]
    assert "Kế hoạch ngày" in models[0].prompts[0]
    assert daily_plan.apply(engine(), ctx["a"], now=EVENING) == 2  # no waiting for the owner
    assert daily_plan.apply(engine(), ctx["a"], now=EVENING) == 0  # never twice
    with ctx["admin"].connect() as c:
        made = c.execute(text("""SELECT k.department, k.title, k.created_by, k.step_due_at FROM request_items i
          JOIN cases k ON k.id = i.case_id WHERE i.request_id = :r ORDER BY k.department"""),
                         {"r": req["id"]}).mappings().all()
        briefs = c.scalar(text("SELECT count(*) FROM app_briefs WHERE organization_id=:a"), ctx)
        actors = c.execute(text("""SELECT actor_type, metadata->>'source' FROM audit_events WHERE target_id=:r
          AND action='request.items'"""), {"r": req["id"]}).all()
    assert [m["department"] for m in made] == ["marketing", "sales"] and briefs == 0  # ONE-193: no campaign brief
    assert all(m["step_due_at"].astimezone(VN).date() == tomorrow for m in made)
    assert actors == [("system", "day_plan")]
    s = status(ctx, tomorrow)
    assert s["today"]["total"] == 2 and s["today"]["open"] == 2 and s["yesterday"] is None
    assert daily_plan.status_lines(s) == ["Kế hoạch hôm nay: 2 Việc CEO đã chia"]
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as conn:
        doc = briefing.build(conn, ctx["a"], "morning", tomorrow)
    assert doc["day_plan"]["today"]["total"] == 2
    assert "Kế hoạch hôm nay: 2 Việc CEO đã chia" in briefing.zalo_text(json.loads(briefing._json(doc)))
    # The next evening: one Việc done, one still open → it is carried into the next plan by name; the plan stays open.
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("""UPDATE cases SET status='done', closed_at=now(), step_due_at=NULL, next_check_at=NULL WHERE id IN (SELECT case_id FROM request_items
          WHERE request_id=:r) AND department='sales'"""), {"r": req["id"]})
    nxt = daily_plan.run_evening(engine(), ctx["a"], now=EVENING + timedelta(days=1))
    assert nxt["carry"] == 1 and nxt["closed"] == 0
    later = day_request(ctx, tomorrow + timedelta(days=1))
    assert "Kế hoạch hôm nay: 1/2 Việc xong, 1 còn mở" in later["result"]
    assert "- Chạy chiến dịch mực in" in later["result"]
    assert daily_plan.status_lines(status(ctx, tomorrow + timedelta(days=1)))[-1].startswith("Kế hoạch hôm qua: 1/2")
    # Review #403 L1: once its last Việc is done, the plan is closed as accepted the next evening.
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("""UPDATE cases SET status='done', closed_at=now(), step_due_at=NULL, next_check_at=NULL
          WHERE id IN (SELECT case_id FROM request_items WHERE request_id=:r)"""), {"r": req["id"]})
    third = daily_plan.run_evening(engine(), ctx["a"], now=EVENING + timedelta(days=2))
    assert third["closed"] >= 1
    done = day_request(ctx, tomorrow)
    assert done["status"] == "accepted" and done["decision_note"] == daily_plan.CLOSE_NOTE
    with ctx["admin"].connect() as c:
        made_by = c.execute(text("""SELECT actor_type, metadata->>'source' FROM audit_events WHERE target_id=:r
          AND action='request.create'"""), {"r": req["id"]}).all()
    assert made_by == [("system", "day_plan")]  # review #403 I4


def test_nc_192_02_sample_proposal_of_the_fake_model_is_never_applied(dctx, monkeypatch):
    ctx = dctx
    daily_plan.run_evening(engine(), ctx["a"], now=EVENING)
    use_response(monkeypatch, request_plan, request_plan.synthetic_plan())
    assert run_worker(ctx)[1] is None
    assert daily_plan.apply(engine(), ctx["a"], now=EVENING) == 0 and count(ctx, "cases") == 0


def test_nc_192_03_no_ceo_then_empty_plan_is_closed_next_evening(dctx):
    ctx = dctx
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE agents SET status='suspended' WHERE role_key='ceo' AND organization_id=:a"), ctx)
    try:
        summary = daily_plan.run_evening(engine(), ctx["a"], now=EVENING)
        assert summary["ceo"] == "no_ceo" and summary["task_id"] is None
        tomorrow = TODAY + timedelta(days=1)
        assert daily_plan.status_lines(status(ctx, tomorrow)) == [
            "Kế hoạch hôm nay: chưa có agent CEO hoạt động: anh tự chia ở trang Giao việc"]
        nxt = daily_plan.run_evening(engine(), ctx["a"], now=EVENING + timedelta(days=1))
        assert nxt["closed"] == 1
        old = day_request(ctx, tomorrow)
        assert old["status"] == "cancelled" and old["decision_note"] == daily_plan.EMPTY_NOTE
        assert day_request(ctx, tomorrow + timedelta(days=1))["status"] == "open"
    finally:
        with ctx["admin"].begin() as c:
            c.execute(text("UPDATE agents SET status='active' WHERE id=:agent"), ctx)


def test_nc_192_04_tomorrow_needs_and_text():
    view = {"today": "2026-12-20", "kpis": [
        {"key": "marketing.inquiries", "title": "Khách hỏi mới", "unit": "count", "kind": "flow", "better": "higher",
         "target": 60, "actual": 38},
        {"key": "sales.revenue", "title": "Doanh thu", "unit": "vnd", "kind": "flow", "better": "higher",
         "target": 100, "actual": 120},
        {"key": "finance.receivables_overdue", "title": "Nợ quá hạn", "unit": "vnd", "kind": "stock",
         "better": "lower", "target": 5, "actual": 9}]}
    assert daily_plan.tomorrow_needs(view, date(2026, 12, 21)) == [
        {"key": "marketing.inquiries", "title": "Khách hỏi mới", "unit": "count", "left": 22, "day": 2}]  # 22 over 11 days
    assert daily_plan.tomorrow_needs(view | {"today": "2026-12-31"}, date(2027, 1, 1)) == []  # a new month
    f = {"tomorrow": "2026-12-21", "cases": {"closed": 4, "closed_late": 1, "opened": 3},
         "plan_today": {"total": 3, "open": 1, "done": 2, "overdue": 1},
         "content": {"planned": 2, "posted": 1, "late": 1, "views": 340, "inquiries": 2},
         "needs": daily_plan.tomorrow_needs(view, date(2026, 12, 21)), "content_tomorrow": {"video": 1},
         "due_tomorrow": {"sales": 2}, "overdue": {"marketing": 1}, "unassigned": 1, "carry": ["Gọi khách cũ"]}
    out = daily_plan.result_text(f)
    for part in ("Hôm nay: xong 4 Việc (1 trễ hạn), mở mới 3.", "Kế hoạch hôm nay: 2/3 Việc xong, 1 còn mở, 1 quá hạn.",
                 "app đã đăng 1, 1 bài trễ", "- Khách hỏi mới: còn thiếu 22, ngày mai cần 2", "Nội dung ngày mai: 1 video.",
                 "theo phòng: Bán hàng 2.", "Việc quá hạn theo phòng: Marketing 1.", "1 Việc chưa có người phụ trách.",
                 "- Gọi khách cũ"):
        assert part in out
    assert len(daily_plan.result_text(f | {"carry": ["x" * 300] * 30})) <= daily_plan.MAX_RESULT
    assert daily_plan.status_lines(None) == [] and daily_plan.status_lines({"today": None, "yesterday": None}) == []


def test_nc_192_05_downgrade_refuses_to_lose_day_plans(dctx):
    ctx = dctx
    daily_plan.run_evening(engine(), ctx["a"], now=EVENING)
    result = subprocess.run(["alembic", "downgrade", "113_plan_daily"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    raised = [line for line in result.stderr.splitlines() if line.startswith("sqlalchemy.exc.")]
    assert result.returncode != 0
    assert raised == ["sqlalchemy.exc.ProgrammingError: (psycopg.errors.RaiseException) day plans would be lost"]


def test_nc_192_06_result_is_masked_and_older_open_viec_carried(dctx, monkeypatch):
    ctx = dctx
    # Review #403 L2: phone numbers and emails never reach the request (nor the CEO's prompt).
    monkeypatch.setattr(daily_plan, "result_text", lambda f: "Gọi lại 0912345678, mail khach@example.com. "
                        + " | ".join(f["carry"]))
    daily_plan.run_evening(engine(), ctx["a"], now=EVENING)
    req = day_request(ctx, TODAY + timedelta(days=1))
    assert "0912345678" not in req["result"] and "khach@example.com" not in req["result"]
    # Review #403 I2: a Việc still open from an older day plan is carried into later plans too.
    with ctx["admin"].connect() as c:
        owner = c.scalar(text("SELECT created_by FROM owner_requests WHERE id=:r"), {"r": req["id"]})
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        import owner_requests
        owner_requests._add_items(c, ctx["a"], req["id"], 1, [owner_requests.Item(department="sales",
                                  title="Việc cũ còn dở")], owner_requests._due_at(TODAY + timedelta(days=1),
                                                                                    "Asia/Ho_Chi_Minh"), owner)
    daily_plan.run_evening(engine(), ctx["a"], now=EVENING + timedelta(days=1))
    third = daily_plan.run_evening(engine(), ctx["a"], now=EVENING + timedelta(days=2))
    assert third["carry"] == 1
    assert "Việc cũ còn dở" in day_request(ctx, TODAY + timedelta(days=3))["result"]


def test_nc_192_07_split_failure_is_audited_once(dctx, monkeypatch):
    # Review #406 L1/I1: when the Việc cannot be made, the owner sees why, once per request.
    ctx = dctx
    daily_plan.run_evening(engine(), ctx["a"], now=EVENING)
    use_response(monkeypatch, request_plan, PLAN | {"items": PLAN["items"][:1]})
    assert run_worker(ctx)[1] is None

    def refuse(*_a, **_k):
        raise daily_plan.HTTPException(409, "no_assignee")
    monkeypatch.setattr(daily_plan.owner_requests, "_add_items", refuse)
    assert daily_plan.apply(engine(), ctx["a"], now=EVENING) == 0
    assert daily_plan.apply(engine(), ctx["a"], now=EVENING) == 0
    with ctx["admin"].connect() as c:
        rows = c.execute(text("""SELECT metadata->>'reason' FROM audit_events WHERE organization_id=:a
          AND action='auto_plan.day_not_applied'"""), ctx).scalars().all()
    assert rows == ["no_assignee"] and count(ctx, "cases") == 0


def test_nc_243_08_switched_off_day_plan_still_closes_finished_plans(dctx):
    """Review #502 L1: with the day plan off no new plan is made, but yesterday's finished or empty one closes."""
    ctx = dctx
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE agents SET status='suspended' WHERE role_key='ceo' AND organization_id=:a"), ctx)
    try:
        daily_plan.run_evening(engine(), ctx["a"], now=EVENING)
        tomorrow = TODAY + timedelta(days=1)
        for days in (0, 1):  # not over yet: tomorrow's plan, then the plan of the day itself (the owner may still split it)
            assert daily_plan.close_finished(engine(), ctx["a"], now=EVENING + timedelta(days=days)) == 0
            assert day_request(ctx, tomorrow)["status"] == "open"
        assert daily_plan.close_finished(engine(), ctx["a"], now=EVENING + timedelta(days=2)) == 1
        assert day_request(ctx, tomorrow)["status"] == "cancelled"
        assert day_request(ctx, tomorrow + timedelta(days=1)) is None
        assert daily_plan.close_finished(engine(), ctx["a"], now=EVENING + timedelta(days=2)) == 0
    finally:
        with ctx["admin"].begin() as c:
            c.execute(text("UPDATE agents SET status='active' WHERE id=:agent"), ctx)

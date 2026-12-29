"""ONE-183: ONE draws up next month's plan by itself from the 25th (synthetic data)."""
# ruff: noqa: F811
import json
import os
import subprocess
from datetime import date, datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

import campaign
import content_plan
import kpis
import month_plan
import pytest
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_app_briefs121 import connect, make_brief
from test_auth import context  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401

VN = ZoneInfo("Asia/Ho_Chi_Minh")
DAY_25 = datetime(2026, 12, 25, 9, tzinfo=VN)
JAN = date(2027, 1, 1)


@pytest.fixture
def ctx(mctx, monkeypatch):
    import main
    for key in [k for k in main._buckets if k and str(k[0]).startswith("app-")]:
        main._buckets.pop(key, None)
    monkeypatch.setattr(content_plan, "topic_sources",
                        lambda _engine, _org: (["mực máy in giá rẻ"], ["Mực HP 12A", "Máy in Canon 2900"],
                                               DAY_25.date()))
    yield mctx
    with mctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("auto_plans", "content_plan_items", "staff_targets", "action_plans", "kpi_targets", "goals", "case_events",
                      "cases", "app_results", "app_briefs", "app_tasks", "connected_apps"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), mctx)
        c.execute(text("""DELETE FROM audit_events WHERE organization_id IN (:a, :b) AND (action LIKE 'connected_app.%'
          OR action LIKE 'app_%' OR action LIKE 'case.%' OR action LIKE 'kpi.%' OR action LIKE 'goal.%'
          OR action LIKE 'content_plan.%' OR action LIKE 'auto_plan.%' OR action LIKE 'action_plan.%')"""), mctx)


def set_goal(c, month=JAN):
    with tenant_transaction(engine(), TenantContext(c["a"])) as conn:
        kpis.set_goal(conn, c["a"], month, "revenue", 300_000_000, "", actor_id=c["owner"])


def last_plan_by_person(c, **cadence):
    meta = {"month": "2026-12", "items": 10, "web_per_week": 0, "facebook_per_week": 0, "video_per_week": 0,
            "oa_per_week": 0, "oa_broadcasts": 0} | cadence
    with c["admin"].begin() as conn:
        conn.execute(text("""INSERT INTO audit_events(id, organization_id, actor_type, actor_id, action, target_type,
            metadata) VALUES (:id, :a, 'user', :o, 'content_plan.create', 'content_plan', CAST(:m AS jsonb))"""),
                     {"id": uuid4(), "a": c["a"], "o": c["owner"], "m": json.dumps(meta)})


def run(c, now=DAY_25):
    return month_plan.run(engine(), c["a"], now=now)


def plan_cases(c):
    with c["admin"].begin() as conn:
        return conn.execute(text("""SELECT c.title, c.assignee_id, c.department,
          (SELECT e.note FROM case_events e WHERE e.case_id = c.id AND e.kind = 'created') AS note
          FROM cases c WHERE c.organization_id = :a AND c.process_key = 'month_plan'"""), c).mappings().all()


def scalar(c, sql):
    with c["admin"].begin() as conn:
        return conn.scalar(text(sql), c)


def test_nc_183_01_nothing_before_the_25th(ctx):
    assert run(ctx, datetime(2026, 12, 24, 23, 30, tzinfo=VN)) is None
    assert plan_cases(ctx) == []


def test_nc_183_02_full_plan_once(ctx):
    set_goal(ctx)
    last_plan_by_person(ctx, web_per_week=2, facebook_per_week=1)
    app = connect(ctx)
    summary = run(ctx)
    assert summary["month"] == "2027-01" and summary["goals"] == "set" and summary["targets_written"] >= 1
    assert summary["content"] == "made" and summary["content_items"] > 0
    assert "brief_drafts" not in summary  # ONE-193: no campaign brief for the app any more
    assert scalar(ctx, "SELECT count(*) FROM kpi_targets WHERE organization_id=:a AND month='2027-01-01'") >= 1
    assert scalar(ctx, """SELECT count(*) FROM content_plan_items WHERE organization_id=:a AND month='2027-01-01'
      AND channel='wordpress'""") > 0
    assert scalar(ctx, f"SELECT count(*) FROM app_briefs WHERE organization_id=:a AND app_id='{app['id']}'") == 0
    assert scalar(ctx, """SELECT actor_type FROM audit_events WHERE organization_id=:a AND action='kpi.split'
      ORDER BY created_at DESC LIMIT 1""") == "system"
    [case] = plan_cases(ctx)
    assert case["title"] == "Duyệt kế hoạch tháng 01/2027" and case["assignee_id"] == ctx["owner"]
    assert case["department"] == "owner" and "CHỜ ANH DUYỆT" in case["note"] and "hạn 07/01/2027" in case["note"]
    assert run(ctx) is None and len(plan_cases(ctx)) == 1  # once a month
    assert scalar(ctx, "SELECT count(*) FROM auto_plans WHERE organization_id=:a AND kind='month'") == 1


def test_nc_183_03_no_goals_no_cadence_asks_owner(ctx):
    summary = run(ctx)
    assert summary["goals"] == "missing" and summary["content"] == "no_cadence"
    assert scalar(ctx, "SELECT count(*) FROM kpi_targets WHERE organization_id=:a") == 0
    [case] = plan_cases(ctx)
    assert "Chưa có mục tiêu" in case["note"] and "chưa có lịch tháng trước" in case["note"]
    assert "CHỜ ANH DUYỆT" not in case["note"]  # nothing for the apps, nothing to approve
    assert scalar(ctx, "SELECT status FROM action_plans WHERE organization_id=:a") == "empty"


def test_nc_183_04_month_plan_drafts_no_campaign_brief_since_one_193(ctx):
    app = connect(ctx)
    make_brief(ctx, app["id"], start_on="2027-01-05", due_on="2027-01-20")
    assert "brief_drafts" not in run(ctx)
    assert scalar(ctx, "SELECT count(*) FROM app_briefs WHERE organization_id=:a") == 1  # the owner's own brief stays


def test_nc_183_05_auto_plans_are_append_only_and_downgrade_refuses(ctx):
    run(ctx)
    with pytest.raises(Exception), tenant_transaction(engine(), TenantContext(ctx["a"])) as conn:  # noqa: B017
        conn.execute(text("DELETE FROM auto_plans"))
    with ctx["admin"].begin() as conn:  # the newer refusal (ONE-239) would answer first
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        conn.execute(text("DELETE FROM action_plans WHERE organization_id = :a"), ctx)
    result = subprocess.run(["alembic", "downgrade", "106_brief_outcome"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    raised = [line for line in result.stderr.splitlines() if line.startswith("sqlalchemy.exc.")]
    assert result.returncode != 0
    assert raised == ["sqlalchemy.exc.ProgrammingError: (psycopg.errors.RaiseException) auto plans would be lost"]


MONDAY = datetime(2026, 12, 21, 7, 30, tzinfo=VN)


def week_cases(c):
    with c["admin"].begin() as conn:
        return conn.execute(text("""SELECT c.title, c.assignee_id,
          (SELECT e.note FROM case_events e WHERE e.case_id = c.id AND e.kind = 'created') AS note
          FROM cases c WHERE c.organization_id = :a AND c.process_key = 'week_plan'"""), c).mappings().all()


def test_nc_183_06_week_plan_monday_once(ctx):
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as conn:
        kpis.set_target(conn, ctx["a"], date(2026, 12, 1), "sales.revenue", 110_000_000, actor_id=ctx["owner"])
    app = connect(ctx)
    running = make_brief(ctx, app["id"], start_on="2026-12-15", due_on="2026-12-24")
    import test_app_briefs121 as t121
    assert t121.sign_in(ctx).post(f"/org/app-briefs/{running['id']}/send").status_code == 200
    make_brief(ctx, app["id"], start_on="2026-12-28", due_on="2027-01-10")  # a draft
    with ctx["admin"].begin() as conn:
        for day, channel in (("2026-12-22", "wordpress"), ("2026-12-23", "wordpress"), ("2026-12-26", "facebook_page"),
                             ("2026-12-29", "wordpress")):
            conn.execute(text("""INSERT INTO content_plan_items(id, organization_id, month, planned_on, channel, topic,
                keyword, campaign, created_by) VALUES (:id, :a, '2026-12-01', :d, :ch, 'Chủ đề', '', :code, :o)"""),
                         {"id": uuid4(), "a": ctx["a"], "d": day, "ch": channel, "code": campaign.new_code(),
                          "o": ctx["owner"]})
    assert month_plan.run_week(engine(), ctx["a"], now=datetime(2026, 12, 21, 6, 59, tzinfo=VN)) is None  # too early
    assert month_plan.run_week(engine(), ctx["a"], now=datetime(2026, 12, 22, 9, tzinfo=VN)) is None  # Tuesday
    summary = month_plan.run_week(engine(), ctx["a"], now=MONDAY)
    revenue = [t for t in summary["targets"] if t["key"] == "sales.revenue"]
    assert revenue == [{"key": "sales.revenue", "title": revenue[0]["title"], "unit": "vnd", "left": 110_000_000,
                        "week": 70_000_000}]  # 7 of the 11 days left
    assert summary["content"] == {"wordpress": 2, "facebook_page": 1}
    assert summary["apps"] == [{"name": "App marketing", "running": 1, "ending": 1}] and summary["drafts"] == 1
    [case] = week_cases(ctx)
    assert case["title"] == "Việc tuần 21/12" and case["assignee_id"] == ctx["owner"]
    assert "cần 70.000.000 đ" in case["note"] and "2 bài web" in case["note"] and "1 bài Facebook" in case["note"]
    assert "App marketing: 1 yêu cầu đang chạy, 1 hết hạn trong tuần." in case["note"]
    assert month_plan.run_week(engine(), ctx["a"], now=MONDAY) is None and len(week_cases(ctx)) == 1


def test_nc_236_13_the_25th_plan_looks_at_this_month_videos(ctx):
    last_plan_by_person(ctx, video_per_week=2)
    with ctx["admin"].begin() as conn:
        conn.execute(text("""INSERT INTO content_plan_items(id, organization_id, month, planned_on, channel, topic,
            campaign, created_by, platforms, product)
          VALUES (:id, :a, '2026-12-01', '2026-12-30', 'video', 'Video giới thiệu: Mực HP 12A', 'ONE-ABCDEFGH', :o,
            ARRAY['tiktok'], 'Mực HP 12A')"""), {**ctx, "id": uuid4(), "o": ctx["owner"]})
    assert run(ctx)["content"] == "made"
    with ctx["admin"].begin() as conn:
        first = conn.execute(text("""SELECT product FROM content_plan_items WHERE organization_id=:a
          AND month='2027-01-01' ORDER BY planned_on LIMIT 1"""), ctx).scalar()
    assert first == "Máy in Canon 2900"

"""ONE-184: today's work in the morning brief, and a draft "giao bù" brief when marketing inquiries fall behind."""
# ruff: noqa: F811
from datetime import date, datetime

import briefing
import kpis
import month_plan
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_app_briefs121 import connect, make_brief, sign_in
from test_auth import context  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401
from test_month_plan183 import VN, ctx  # noqa: F401

WEDNESDAY = datetime(2026, 12, 23, 9, 5, tzinfo=VN)
DEC = date(2026, 12, 1)


def target(c, value):
    with tenant_transaction(engine(), TenantContext(c["a"])) as conn:
        kpis.set_target(conn, c["a"], DEC, "marketing.inquiries", value, actor_id=c["owner"])


def judged(c, brief, outcome):
    with c["admin"].begin() as conn:
        conn.execute(text("""UPDATE app_briefs SET status='sent', sent_at=now(), outcome=:o, outcome_at=now(),
            outcome_metrics='{}'::jsonb, version=version+1 WHERE id=:id"""), {"o": outcome, "id": brief["id"]})


def drafts(c):
    with c["admin"].begin() as conn:
        return conn.execute(text("""SELECT title, products, goal_inquiries, start_on, due_on FROM app_briefs
          WHERE organization_id=:a AND status='draft' AND title LIKE 'Giao bù%'"""), c).mappings().all()


def topup_cases(c):
    with c["admin"].begin() as conn:
        return conn.execute(text("""SELECT c.title, (SELECT e.note FROM case_events e WHERE e.case_id = c.id
          AND e.kind = 'created') AS note FROM cases c WHERE c.organization_id=:a AND c.process_key='topup_plan'"""),
                            c).mappings().all()


def test_nc_184_01_rank_by_past_verdicts():
    s = [{"title": "Đẩy bán: A", "products": "A"}, {"title": "Đẩy bán: B", "products": "B"},
         {"title": "Đẩy bán: C", "products": "C"}]
    past = [{"title": "x", "products": "C", "outcome": "met", "this_month": False},
            {"title": "y", "products": "A", "outcome": "missed", "this_month": False},
            {"title": "Giao bù: Đẩy bán: B", "products": "B", "outcome": None, "this_month": True}]
    assert [x["products"] for x in month_plan.rank(s, past)] == ["C", "A"]  # B already briefed this month
    s.append({"title": "Đẩy bán: D", "products": "D"})  # never briefed: neutral, ahead of a missed topic
    assert [x["products"] for x in month_plan.rank(s, past)] == ["C", "D", "A"]
    assert month_plan.split_goal(61, 2) == [31, 30] and month_plan.split_goal(1, 3) == [1, 0, 0]


def test_nc_184_02_topup_when_inquiries_behind_once_a_week(ctx):
    target(ctx, 60)
    app = connect(ctx)
    old = make_brief(ctx, app["id"], products="Máy in Canon 2900", start_on="2026-10-01", due_on="2026-10-31")
    judged(ctx, old, "met")
    assert month_plan.run_topup(engine(), ctx["a"], now=datetime(2026, 12, 22, 10, tzinfo=VN)) is None  # Tuesday
    summary = month_plan.run_topup(engine(), ctx["a"], now=WEDNESDAY)
    assert summary["shortfall"] == 60 and summary["brief_drafts"] == 1
    [d] = drafts(ctx)
    assert d["title"] == "Giao bù: Đẩy bán: Máy in Canon 2900" and d["goal_inquiries"] == 60  # learned: it met
    assert d["start_on"] == date(2026, 12, 23) and d["due_on"] == date(2026, 12, 31)
    [case] = topup_cases(ctx)
    assert case["title"] == "Giao bù: khách hỏi chậm (tuần 21/12)" and "dự phóng 0/60" in case["note"]
    assert month_plan.run_topup(engine(), ctx["a"], now=WEDNESDAY) is None and len(drafts(ctx)) == 1


def test_nc_184_03_no_topup_without_target(ctx):
    connect(ctx)
    assert month_plan.run_topup(engine(), ctx["a"], now=WEDNESDAY) is None
    assert drafts(ctx) == [] and topup_cases(ctx) == []


def test_nc_184_04_morning_brief_lists_today_work(ctx):
    app = connect(ctx)
    today = date.today()
    running = make_brief(ctx, app["id"], start_on=today.isoformat(), due_on=today.isoformat())
    assert sign_in(ctx).post(f"/org/app-briefs/{running['id']}/send").status_code == 200
    make_brief(ctx, app["id"])  # a draft
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as conn:
        work = briefing.apps_today(conn, today)
    assert work["apps"] == [{"name": "App marketing", "starting": 1, "running": 1, "ending": 1}]
    assert work["brief_drafts"] == 1
    assert briefing.work_lines(work) == ["Việc hôm nay:",
                                         "- App marketing: 1 chiến dịch đang chạy, 1 bắt đầu, 1 hết hạn hôm nay"]
    assert briefing.work_lines({"content": {}, "apps": [], "brief_drafts": 0}) == []
    assert briefing._actions({"brief_drafts": 2})[0]["text"].startswith("Có 2 yêu cầu nháp cho app")


def test_nc_184_05_no_topup_in_the_first_days_of_the_month(ctx):
    target(ctx, 60)
    connect(ctx)
    assert month_plan.run_topup(engine(), ctx["a"], now=datetime(2026, 12, 2, 10, tzinfo=VN)) is None  # Wed 02/12
    assert drafts(ctx) == [] and topup_cases(ctx) == []


def test_nc_184_06_shortfall_shared_over_apps_that_read_briefs(ctx):
    target(ctx, 61)
    connect(ctx)
    connect(ctx, name="App thứ hai")
    connect(ctx, scopes=["tasks.write"], name="App không đọc việc")
    summary = month_plan.run_topup(engine(), ctx["a"], now=WEDNESDAY)
    assert summary["shortfall"] == 61 and summary["brief_drafts"] == 2
    assert sorted(d["goal_inquiries"] for d in drafts(ctx)) == [30, 31]
    assert "tổng mục tiêu 61 khách hỏi" in topup_cases(ctx)[0]["note"]

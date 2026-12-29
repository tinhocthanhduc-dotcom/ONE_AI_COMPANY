"""ONE-184: today's work in the morning brief, and a draft "giao bù" brief when marketing inquiries fall behind."""
# ruff: noqa: F811
from datetime import date, datetime
from uuid import uuid4

import briefing
import campaign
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


def added(c):
    with c["admin"].begin() as conn:
        return conn.execute(text("""SELECT planned_on, channel, topic, product, keyword, status FROM content_plan_items
          WHERE organization_id=:a AND topic LIKE 'Giao bù:%' ORDER BY planned_on, channel"""), c).mappings().all()


def plan_item(c, day, channel):
    with c["admin"].begin() as conn:
        conn.execute(text("""INSERT INTO content_plan_items(id, organization_id, month, planned_on, channel, topic,
            campaign, created_by, platforms)
          VALUES (:id, :a, :m, :d, :ch, 'Bài thường', :code, :o, CASE WHEN :ch = 'video' THEN ARRAY['tiktok'] END)"""),
                     {"id": uuid4(), "a": c["a"], "m": day.replace(day=1), "d": day, "ch": channel,
                      "code": campaign.new_code(), "o": c["owner"]})


def topup_cases(c):
    with c["admin"].begin() as conn:
        return conn.execute(text("""SELECT c.title, (SELECT e.note FROM case_events e WHERE e.case_id = c.id
          AND e.kind = 'created') AS note FROM cases c WHERE c.organization_id=:a AND c.process_key='topup_plan'"""),
                            c).mappings().all()


def test_nc_184_01_topup_items_best_viewed_topics_first():
    first, today = DEC, date(2026, 12, 23)
    items = month_plan.topup_items(first, today, ["facebook_page", "video"], ["mực rẻ"], ["A", "B"], ["B"], set(), 3)
    assert [(i["channel"], i["topic"]) for i in items] == [
        ("facebook_page", "Giao bù: Giới thiệu sản phẩm: B"), ("video", "Giao bù: Video giới thiệu: A"),
        ("facebook_page", "Giao bù: Bài về từ khóa: mực rẻ")]
    assert all(date(2026, 12, 24) <= i["planned_on"] <= date(2026, 12, 31) for i in items)
    assert items[1]["platforms"] and items[1]["product"] == "A" and items[2]["keyword"] == "mực rẻ"
    assert "product" not in items[0]  # a Facebook item carries no product (schema)
    used = month_plan.topup_items(first, today, ["zalo_oa"], [], ["A", "B"], ["Video giới thiệu: B"],
                                  {"Giao bù: Giới thiệu sản phẩm: B"}, 1)
    assert used[0]["topic"] == "Giao bù: Bài OA giới thiệu: A"  # B was topped up already this month
    assert month_plan.topup_items(first, date(2026, 12, 31), ["video"], [], ["A"], [], set(), 2) == []  # no day left
    assert month_plan.topup_items(first, today, ["video"], [], ["A"], [], set(), 0) == []
    generic = month_plan.topup_items(first, today, ["facebook_page"], [], [], [], set(), 1)
    assert generic[0]["topic"].startswith("Giao bù: ") and generic[0]["keyword"] is None


def test_nc_184_02_topup_adds_plan_items_when_inquiries_behind_once_a_week(ctx):
    target(ctx, 60)
    connect(ctx)
    assert month_plan.run_topup(engine(), ctx["a"], now=datetime(2026, 12, 22, 10, tzinfo=VN)) is None  # Tuesday
    summary = month_plan.run_topup(engine(), ctx["a"], now=WEDNESDAY)
    assert summary["shortfall"] == 60 and summary["content_items"] == 6 and summary["channels"] == ["facebook_page"]
    rows = added(ctx)
    assert len(rows) == 6 and {r["status"] for r in rows} == {"proposed"}  # ONE-239: until the owner approves
    assert all(date(2026, 12, 24) <= r["planned_on"] <= date(2026, 12, 31) for r in rows)
    with ctx["admin"].begin() as conn:
        assert conn.scalar(text("SELECT count(*) FROM app_briefs WHERE organization_id=:a"), ctx) == 0  # no campaign
        audit = conn.execute(text("""SELECT actor_type, metadata FROM audit_events WHERE organization_id=:a
          AND action='content_plan.add'"""), ctx).one()
    assert audit.actor_type == "system" and audit.metadata == {"month": "2026-12", "items": 6, "source": "topup"}
    [case] = topup_cases(ctx)
    assert case["title"] == "Giao bù: khách hỏi chậm (tuần 21/12)" and "dự phóng 0/60" in case["note"]
    assert "ONE đề xuất thêm 6 mục nội dung từ 24/12 đến 31/12 (6 bài Facebook)" in case["note"]
    assert month_plan.run_topup(engine(), ctx["a"], now=WEDNESDAY) is None and len(added(ctx)) == 6


def test_nc_184_03_no_topup_without_target(ctx):
    connect(ctx)
    assert month_plan.run_topup(engine(), ctx["a"], now=WEDNESDAY) is None
    assert added(ctx) == [] and topup_cases(ctx) == []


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
    assert added(ctx) == [] and topup_cases(ctx) == []


def test_nc_184_06_topup_uses_the_channels_of_the_month_and_learns_from_views(ctx):
    target(ctx, 11)
    plan_item(ctx, date(2026, 12, 10), "video")
    plan_item(ctx, date(2026, 12, 12), "zalo_oa")
    with ctx["admin"].begin() as conn:  # an earlier item about the Canon printer got the most views
        conn.execute(text("""UPDATE content_plan_items SET product='Máy in Canon 2900', app_id=NULL
          WHERE organization_id=:a AND channel='video'"""), ctx)
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        conn.execute(text("""INSERT INTO content_item_stats(id, organization_id, item_id, app_id, day, metrics)
          SELECT gen_random_uuid(), organization_id, id, gen_random_uuid(), '2026-12-15', '{"views": 900}'::jsonb
          FROM content_plan_items WHERE organization_id=:a AND channel='video'"""), ctx)
    try:
        summary = month_plan.run_topup(engine(), ctx["a"], now=WEDNESDAY)
        assert summary["shortfall"] == 11 and summary["content_items"] == 3
        rows = added(ctx)
        assert sorted(summary["channels"]) == ["video", "zalo_oa"] and {r["channel"] for r in rows} == {"video", "zalo_oa"}
        first = min(rows, key=lambda r: (r["planned_on"], r["channel"]))
        assert "Máy in Canon 2900" in first["topic"]  # the best viewed topic first
    finally:
        with ctx["admin"].begin() as conn:
            conn.execute(text("SET LOCAL session_replication_role = replica"))
            conn.execute(text("DELETE FROM content_item_stats WHERE organization_id=:a"), ctx)


def test_nc_184_07_a_channel_with_only_skipped_items_is_not_in_use(ctx):
    # Review #406 L2.
    target(ctx, 5)
    plan_item(ctx, date(2026, 12, 10), "video")
    with ctx["admin"].begin() as conn:
        conn.execute(text("UPDATE content_plan_items SET status='skipped' WHERE organization_id=:a"), ctx)
    summary = month_plan.run_topup(engine(), ctx["a"], now=WEDNESDAY)
    assert summary["channels"] == ["facebook_page"] and {r["channel"] for r in added(ctx)} == {"facebook_page"}


def test_nc_236_14_topup_passes_the_planned_videos_on(ctx, monkeypatch):
    target(ctx, 5)
    plan_item(ctx, date(2026, 12, 10), "video")
    got = []
    real = month_plan.topup_items
    monkeypatch.setattr(month_plan, "topup_items", lambda *a: got.append(a[-1]) or real(*a))
    assert month_plan.run_topup(engine(), ctx["a"], now=WEDNESDAY)["channels"] == ["video"]
    assert [u["day"] for u in got[0]] == [date(2026, 12, 10)]

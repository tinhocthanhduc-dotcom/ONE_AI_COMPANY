"""ONE-191 (L4 M2): daily figures of plan items from the app, late items become Việc, the morning brief's yesterday."""
# ruff: noqa: F811
from datetime import datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import briefing
import campaign
import cases
import plan_daily
import pytest
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_app_briefs121 import as_app, connect, ctx  # noqa: F401
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401
from test_video_plan156 import VIDEO_APP, accept, vctx  # noqa: F401

VN = ZoneInfo("Asia/Ho_Chi_Minh")


def today():
    return datetime.now(VN).date()


@pytest.fixture
def dctx(vctx):
    yield vctx
    with vctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("DELETE FROM content_item_stats WHERE organization_id IN (:a, :b)"), vctx)
        c.execute(text("""DELETE FROM case_events WHERE case_id IN (SELECT id FROM cases WHERE process_key='plan_late'
          AND organization_id IN (:a, :b))"""), vctx)
        c.execute(text("DELETE FROM cases WHERE process_key='plan_late' AND organization_id IN (:a, :b)"), vctx)


def item(c, day, channel="facebook_page", topic="Mực HP 12A có sẵn", org="a"):
    iid = uuid4()
    with c["admin"].begin() as conn:
        conn.execute(text("""INSERT INTO content_plan_items(id, organization_id, month, planned_on, channel, topic,
            campaign, created_by, platforms)
          VALUES (:id, :org, :m, :d, :ch, :t, :code, :owner, CASE WHEN :ch = 'video' THEN ARRAY['tiktok'] END)"""),
                     {"id": iid, "org": c[org], "m": day.replace(day=1), "d": day, "ch": channel, "t": topic,
                      "code": campaign.new_code(), "owner": c["owner"]})
    return str(iid)


def stats(c, key, items, day=None):
    return c["client"].post("/ext/v1/content-plan/stats", json={"day": (day or today()).isoformat(), "items": items},
                            headers=as_app(c, key))


def posted(c, key, iid, ref):
    return c["client"].post(f"/ext/v1/content-plan/{iid}/posted", json={"app_ref": ref}, headers=as_app(c, key))


def test_nc_191_01_app_reports_daily_totals_of_its_items(dctx):
    y = today() - timedelta(days=1)
    mine, other_item = item(dctx, y), item(dctx, y, topic="Bài khác")
    made = connect(dctx, scopes=VIDEO_APP)
    other = connect(dctx, scopes=VIDEO_APP, name="App khác")
    assert accept(dctx, made["key"], mine, "BAI-1").status_code == 200
    assert accept(dctx, other["key"], other_item, "BAI-2").status_code == 200
    r = stats(dctx, made["key"], [{"id": mine, "app_ref": "BAI-9", "metrics": {"views": 1}},  # wrong reference
                                  {"id": mine, "app_ref": "BAI-1", "metrics": {"views": 120, "reactions": 4}},
                                  {"id": other_item, "app_ref": "BAI-2", "metrics": {"views": 9}},  # not this app's
                                  {"id": str(uuid4()), "app_ref": "BAI-3", "metrics": {"views": 1}},
                                  {"id": "x", "app_ref": "BAI-1", "metrics": {}},
                                  {"id": mine, "app_ref": "BAI-1", "metrics": {"likes": 1}}], day=y)
    # The last well-formed entry of an item counts; a malformed one is ignored and does not replace it.
    assert r.status_code == 200, r.text
    assert r.json()["saved"] == 1 and r.json()["ignored"] == 4
    with dctx["admin"].begin() as c:
        assert c.scalar(text("SELECT metrics FROM content_item_stats WHERE item_id=:i"), {"i": mine}) == \
            {"views": 120, "reactions": 4}
    assert stats(dctx, made["key"], [{"id": mine, "app_ref": "BAI-1", "metrics": {"views": 150}}], day=y).json()["saved"] == 1
    assert stats(dctx, made["key"], [{"id": mine, "app_ref": "BAI-1", "metrics": {"views": 200}}]).json()["saved"] == 1
    with dctx["admin"].begin() as c:
        rows = c.execute(text("""SELECT day, metrics FROM content_item_stats WHERE organization_id=:a ORDER BY day"""),
                         dctx).all()
    assert [(d, m) for d, m in rows] == [(y, {"views": 150}), (today(), {"views": 200})]  # one row per day, last wins
    shown = {i["id"]: i for i in sign_in(dctx).get(f"/org/content-plan?month={y.strftime('%Y-%m')}").json()["items"]}
    assert shown[mine]["app_stats"]["views"] in (150, 200)
    for bad_day in (today() - timedelta(days=2), today() + timedelta(days=1)):
        assert stats(dctx, made["key"], [], day=bad_day).status_code == 422
    assert stats(dctx, made["key"], [{"id": mine}] * 501).status_code == 422
    for bad in ({"views": -1}, {"views": True}, {"views": 1.5}, {"views": 10**13}):
        assert stats(dctx, made["key"], [{"id": mine, "app_ref": "BAI-1", "metrics": bad}]).json()["saved"] == 0
    no_scope = connect(dctx, scopes=["content.read"], name="App chỉ đọc")
    assert stats(dctx, no_scope["key"], []).status_code == 401


def test_nc_191_02_late_items_become_cases_that_close_themselves(dctx):
    t = today()
    late = item(dctx, t - timedelta(days=2), topic="Bài trễ 1")
    taken = item(dctx, t - timedelta(days=1), channel="wordpress", topic="Bài trễ 2")
    item(dctx, t, topic="Hôm nay chưa trễ")
    item(dctx, t - timedelta(days=30), topic="Quá cũ")
    skipped = item(dctx, t - timedelta(days=1), topic="Bỏ qua")
    with dctx["admin"].begin() as c:
        c.execute(text("UPDATE content_plan_items SET status='skipped' WHERE id=:id"), {"id": skipped})
    made = connect(dctx, scopes=VIDEO_APP)
    assert accept(dctx, made["key"], taken, "BAI-7").status_code == 200
    now = datetime.now(VN)
    assert plan_daily.run_late(engine(), dctx["a"], now=now) == 2
    assert plan_daily.run_late(engine(), dctx["a"], now=now) == 0  # one Việc per item
    with dctx["admin"].begin() as c:
        rows = {r.subject_ref: r for r in c.execute(text("""SELECT id, subject_ref, title, assignee_id, status FROM cases
          WHERE organization_id=:a AND process_key='plan_late'"""), dctx)}
    assert set(rows) == {late, taken}
    assert rows[late].title.startswith("Bài trễ kế hoạch: bài Facebook") and rows[late].assignee_id == dctx["owner"]
    # The app reports the post: the check closes the Việc.
    assert posted(dctx, made["key"], taken, "BAI-7").status_code == 200
    later = now + timedelta(hours=2)
    with tenant_transaction(engine(), TenantContext(dctx["a"])) as c:
        row = c.execute(text("SELECT * FROM cases WHERE id=:id FOR UPDATE"), {"id": rows[taken].id}).mappings().one()
        assert cases.tick(c, dctx["a"], row, later) == "checked"
        row = c.execute(text("SELECT * FROM cases WHERE id=:id FOR UPDATE"), {"id": rows[late].id}).mappings().one()
        assert cases.tick(c, dctx["a"], row, later) == "check_pending"
    with dctx["admin"].begin() as c:
        closed = c.execute(text("SELECT status, outcome_code FROM cases WHERE id=:id"), {"id": rows[taken].id}).one()
    assert tuple(closed) == ("done", "posted")


def test_nc_191_03_morning_brief_tells_yesterday(dctx):
    y = today() - timedelta(days=1)
    a, b = item(dctx, y, topic="Bài A"), item(dctx, y, topic="Bài B")
    item(dctx, y, topic="Bài C")
    made = connect(dctx, scopes=VIDEO_APP)
    for iid, ref in ((a, "BAI-1"), (b, "BAI-2")):
        assert accept(dctx, made["key"], iid, ref).status_code == 200
    assert posted(dctx, made["key"], a, "BAI-1").status_code == 200
    with dctx["admin"].begin() as c:  # the post went out yesterday (local time)
        c.execute(text("UPDATE content_plan_items SET posted_at = :t WHERE id=:id"),
                  {"t": datetime.combine(y, datetime.min.time(), VN) + timedelta(hours=10), "id": a})
    two_ago = y - timedelta(days=1)
    with dctx["admin"].begin() as c:
        for day, views in ((two_ago, 100), (y, 160)):
            c.execute(text("""INSERT INTO content_item_stats(id, organization_id, item_id, app_id, day, metrics)
              VALUES (gen_random_uuid(), :o, :i, :app, :d, CAST(:m AS jsonb))"""),
                      {"o": dctx["a"], "i": a, "app": made["id"], "d": day, "m": f'{{"views": {views}}}'})
        c.execute(text("""INSERT INTO content_item_stats(id, organization_id, item_id, app_id, day, metrics)
          VALUES (gen_random_uuid(), :o, :i, :app, :d, '{"views": 30}'::jsonb)"""),
                  {"o": dctx["a"], "i": b, "app": made["id"], "d": y})
    plan_daily.run_late(engine(), dctx["a"])
    with tenant_transaction(engine(), TenantContext(dctx["a"])) as c:
        got = plan_daily.yesterday(c, today())
        doc = briefing.morning(c, dctx["a"], today())
    assert got == {"day": y.isoformat(), "planned": 3, "posted": 1, "late": 2, "views": 90, "inquiries": got["inquiries"]}
    assert doc["yesterday"]["views"] == 90
    line = plan_daily.yesterday_line(got)
    assert line.startswith("Hôm qua: kế hoạch 3 bài, đã đăng 1, 2 bài trễ chưa đăng (tính đến nay), +90 lượt xem")
    assert line in briefing.zalo_text(doc | {"day": today().isoformat()})
    assert plan_daily.yesterday_line({"planned": 0, "posted": 0, "late": 0}) is None


def test_nc_191_04_schema_keeps_known_figures_only(dctx):
    iid = item(dctx, today())
    made = connect(dctx, scopes=VIDEO_APP)
    with pytest.raises(Exception, match="content_item_stats_metrics_check"), dctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO content_item_stats(id, organization_id, item_id, app_id, day, metrics)
          VALUES (gen_random_uuid(), :o, :i, :app, current_date, '{"phone": 1}'::jsonb)"""),
                  {"o": dctx["a"], "i": iid, "app": made["id"]})


def test_nc_191_05_items_with_a_live_one_post_do_not_hide_late_items(dctx):
    # Review #401 L1: more items with a live ONE post than one pass looks at must not hide a truly late item.
    t = today()
    held = [item(dctx, t - timedelta(days=5), topic=f"ONE đã soạn {n}") for n in range(plan_daily.LATE_PER_RUN * 3 + 1)]
    late = item(dctx, t - timedelta(days=1), topic="Trễ thật")
    try:
        with dctx["admin"].begin() as c:
            c.execute(text("SET LOCAL session_replication_role = replica"))
            for iid in held:
                c.execute(text("""INSERT INTO approvals(id, organization_id, task_id, action_type, action_payload,
                    action_hash, policy_version_id, requested_by_type, requested_by, expires_at)
                  VALUES (:id, :a, :id, 'outbound.facebook', CAST(:p AS jsonb), repeat('0', 64), :id, 'user', :o,
                    now() + interval '1 day')"""),
                          {"id": uuid4(), "a": dctx["a"], "o": dctx["owner"],
                           "p": f'{{"op": "publish", "source": {{"plan_item_id": "{iid}"}}}}'})
        assert plan_daily.run_late(engine(), dctx["a"], now=datetime.now(VN)) == 1
        with dctx["admin"].begin() as c:
            refs = c.execute(text("""SELECT subject_ref FROM cases WHERE organization_id=:a
              AND process_key='plan_late'"""), dctx).scalars().all()
        assert refs == [late]
    finally:
        with dctx["admin"].begin() as c:
            c.execute(text("SET LOCAL session_replication_role = replica"))
            c.execute(text("""DELETE FROM approvals WHERE organization_id=:a
              AND action_payload->'source'->>'plan_item_id' IS NOT NULL"""), dctx)

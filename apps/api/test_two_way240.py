"""ONE-240 (ADR-0010 đợt 3): the apps say why they left ONE's work, and what they plan by themselves (synthetic data)."""
# ruff: noqa: F811
from datetime import UTC, date, datetime, timedelta

import action_plans
import app_schedule
import main
import month_plan
import pytest
import send_switches
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_action_plans239 import APP, decide, pctx, plans, seller  # noqa: F401
from test_agent_staff139 import actx, case_for, drafts, enable, open_due, seed  # noqa: F401
from test_app_briefs121 import as_app
from test_app_briefs121 import connect as connect_marketing
from test_app_outbox153 import (  # noqa: F401
    app_get,
    connect,
    customer_source,
    octx,
    ready,
    sending_apps,
    tie,
    zalo,
)
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401
from test_month_plan183 import (  # noqa: F401
    VN,
    ctx,
    last_plan_by_person,
    run,
    set_goal,
)
from test_repurchase085 import case_for as buyer_case
from test_repurchase085 import open_due as open_buyers
from test_repurchase085 import rctx  # noqa: F401
from test_repurchase085 import seed as seed_buyers
from test_topup184 import WEDNESDAY, added, plan_item, target


@pytest.fixture(autouse=True)
def clean(mctx):
    main._buckets.clear()  # test only: the many sign-ins here would hit the sign-in limit
    yield
    with mctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("app_schedules", "sent_messages", "connected_apps", "staff_profiles"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), mctx)


def result(c, key, outbox_id, **body):
    return c["client"].post(f"/ext/v1/outbox/{outbox_id}/result", json=body, headers=as_app(c, key))


def tenant(c):
    return tenant_transaction(engine(), TenantContext(c["a"]))


def own_schedule(c, app, items=(), off=(), start=date(2026, 12, 20), days=31):
    with tenant(c) as conn:
        app_schedule.record(conn, c["a"], app["id"], start, days,
                            [{"day": d, "channel": ch, "topic": t} for d, ch, t in items], list(off))


@pytest.mark.parametrize("reason,words", [("app_sent", "vừa nhắn khách này"), ("app_off", "tắt nhận tin"),
                                          ("over_cap", "đủ số tin")])
def test_nc_240_01_app_leaves_a_message_unsent_with_a_reason(octx, reason, words):
    app = connect(octx)
    debt, row, d = ready(octx)
    zalo(octx, d["id"])
    [item] = app_get(octx, app["key"]).json()["items"]
    assert result(octx, app["key"], item["id"], result="skipped").status_code == 422  # a reason is needed
    assert result(octx, app["key"], item["id"], result="sent", reason=reason).status_code == 422
    assert result(octx, app["key"], item["id"], result="skipped", reason="other").status_code == 422
    for _ in range(2):  # the same report again changes nothing
        assert result(octx, app["key"], item["id"], result="skipped", reason=reason).json() == {"status": "skipped"}
    assert result(octx, app["key"], item["id"], result="sent").status_code == 409
    assert case_for(octx, debt)["step_key"] == "remind1"  # the message stays with the owner
    assert sign_in(octx).get("/org/agent-staff").json()["drafts"][0]["zalo"] == reason
    [shown] = [m for m in sign_in(octx).get("/org/sent-today").json()["rows"] if m["source"] == "one"]
    assert (shown["status"], shown["reason"]) == ("blocked", reason)  # "Tin gửi đi" still opens (review #496)
    with octx["admin"].connect() as c:
        notes = c.execute(text("SELECT note FROM case_events WHERE case_id=:c AND kind='note'"), {"c": row["id"]}).scalars()
        assert sum(words in (n or "") for n in notes) == 1
    with pytest.raises(DBAPIError), octx["admin"].begin() as c:  # closed for good
        c.execute(text("UPDATE app_outbox SET status='sent', skip_reason=NULL WHERE id=:i"), {"i": item["id"]})


def test_nc_240_02_the_app_takes_no_more_than_its_room(octx):
    app = connect(octx)
    _debt, _row, d = ready(octx)
    zalo(octx, d["id"])

    def take(body):
        return octx["client"].post("/ext/v1/outbox/take", json=body, headers=as_app(octx, app["key"]))
    assert take({"limit": 0}).json()["items"] == []
    assert take({"limit": -1}).status_code == 422 and take({"room": 1}).status_code == 422
    assert len(take({"limit": 500}).json()["items"]) == 1


def wrote(c, app_id, code, kind="zns_followup", days=1, status="sent"):
    with tenant(c) as conn:
        send_switches.record(conn, c["a"], app_id, [{"id": f"t-{kind}-{days}-{status}", "kind": kind, "channel": "zns",
            "status": status, "customer_code": code, "at": datetime.now(UTC) - timedelta(days=days)}])


def test_nc_240_03_no_draft_for_a_customer_the_app_just_wrote_to(octx):
    app = connect(octx)
    debt = seed(octx)
    with octx["admin"].begin() as c:
        c.execute(text("""UPDATE biz_customers SET external_id='KTD042' WHERE id =
          (SELECT customer_id FROM biz_receivables WHERE id=:d)"""), {"d": debt})
    tie(octx, app["id"], customer_source(octx, debt))
    wrote(octx, app["id"], "KTD042")
    open_due(octx)
    enable(sign_in(octx))
    row = case_for(octx, debt)
    assert drafts(octx, row["id"]) == []
    assert row["step_due_at"] > datetime.now(UTC) + timedelta(days=6)  # waiting is not being late
    enable(sign_in(octx))  # another pass: still waiting, one note
    with octx["admin"].begin() as c:
        assert c.scalar(text("""SELECT count(*) FROM case_events WHERE case_id=:c
          AND note LIKE 'App vừa tự nhắn khách này%'"""), {"c": row["id"]}) == 1
        c.execute(text("UPDATE sent_messages SET sent_at = now() - interval '8 days' WHERE organization_id=:a"), octx)
    enable(sign_in(octx))
    assert len(drafts(octx, row["id"])) == 1


@pytest.mark.parametrize("kind,days,status,waits", [
    ("repurchase", 1, "sent", True), ("repurchase", 8, "sent", False), ("repurchase", 1, "failed", False),
    ("zns_order_confirm", 1, "sent", False)])
def test_nc_240_04_buyers_the_app_wrote_to_are_not_proposed(rctx, kind, days, status, waits):
    ids, _s = seed_buyers(rctx)
    app = connect(rctx)
    with rctx["admin"].begin() as c:
        c.execute(text("UPDATE biz_customers SET external_id='KTD7' WHERE id=:i"), {"i": ids["due"]})
        source = c.scalar(text("SELECT source_id FROM biz_customers WHERE id=:i"), {"i": ids["due"]})
    tie(rctx, app["id"], str(source))
    wrote(rctx, app["id"], "KTD7", kind, days, status)
    open_buyers(rctx)
    assert (buyer_case(rctx, ids["due"]) is None) is waits
    assert buyer_case(rctx, ids["upcoming"]) is not None


def test_nc_240_05_schedule_is_replaced_checked_and_needs_the_scope(ctx):
    app = connect_marketing(ctx, scopes=APP)
    today = datetime.now(VN).date()

    def send(key=app["key"], **over):
        body = {"from": today.isoformat(), "days": 14, "off": ["video", "campaign"],
                "items": [{"day": today.isoformat(), "channel": "zalo_oa", "topic": "Mực  A"}]} | over
        return ctx["client"].post("/ext/v1/schedule", json=body, headers=as_app(ctx, key))
    assert send().json() == {"stored": 1}
    with tenant(ctx) as c:
        own = app_schedule.ahead(c)
    assert own.busy == {("zalo_oa", today)} and own.topics == {"Mực A"} and own.off == {"video", "campaign"}
    late = [{"day": (today + timedelta(days=14)).isoformat(), "channel": "zalo_oa", "topic": "x"}]
    assert send(items=late).status_code == 422
    assert send(**{"from": (today - timedelta(days=5)).isoformat()}).status_code == 422
    assert send(items=[{"day": today.isoformat(), "channel": "tiktok", "topic": "x"}]).status_code == 422
    assert send(items=[], off=[]).json() == {"stored": 0}
    with tenant(ctx) as c:
        own = app_schedule.ahead(c)
    assert not own.busy and not own.off
    other = connect_marketing(ctx, scopes=["targets.read"], name="App khác")
    assert send(key=other["key"]).status_code == 401  # not its scope
    # Silent for two days: the schedule says nothing any more.
    send()
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE app_schedules SET received_at = now() - interval '49 hours' WHERE organization_id=:a"), ctx)
    with tenant(ctx) as c:
        assert not app_schedule.ahead(c).busy
    with tenant_transaction(engine(), TenantContext(ctx["b"])) as c:
        assert c.scalar(text("SELECT count(*) FROM app_schedules")) == 0


def test_nc_240_06_month_plan_leaves_out_what_the_app_does_or_does_not_take(ctx):
    seller(ctx)
    set_goal(ctx)
    last_plan_by_person(ctx, web_per_week=7, facebook_per_week=2)
    app = connect_marketing(ctx, scopes=APP)
    busy = [date(2027, 1, 1) + timedelta(days=n) for n in range(5)]
    own_schedule(ctx, app, [(d, "wordpress", "Bài app") for d in busy], off=["facebook_page"])
    assert run(ctx)["content"] == "made"
    [plan] = plans(ctx)["pending"]
    days = {i["planned_on"] for i in plan["items"] if i["channel"] == "wordpress"}
    assert days and not days & {d.isoformat() for d in busy}
    assert {i["channel"] for i in plan["items"]} == {"wordpress"}
    assert {i["clash"] for i in plan["items"]} == {None}
    # The app fills another day after ONE made the plan: the line says so.
    day = min(days)
    own_schedule(ctx, app, [(date.fromisoformat(day), "wordpress", "Bài app")])
    assert {i["planned_on"] for i in plans(ctx)["pending"][0]["items"] if i["clash"] == "busy"} == {day}
    own_schedule(ctx, app, off=["wordpress"])
    assert {i["clash"] for i in plans(ctx)["pending"][0]["items"]} == {"off"}


def test_nc_240_07_topup_goes_where_the_app_has_room(ctx):
    target(ctx, 60)
    app = connect_marketing(ctx, scopes=APP)
    for channel in ("facebook_page", "zalo_oa", "video"):
        plan_item(ctx, date(2026, 12, 2), channel)
    free = {date(2026, 12, 28), date(2026, 12, 30)}
    every = [date(2026, 12, 23) + timedelta(days=n) for n in range(9)]
    own_schedule(ctx, app, [(d, "facebook_page", "Bài app") for d in every]
                 + [(d, "zalo_oa", "Bài app") for d in every if d not in free], off=["video"])
    month_plan.run_topup(engine(), ctx["a"], now=WEDNESDAY)
    rows = added(ctx)
    assert {(r["channel"], r["planned_on"]) for r in rows} == {("zalo_oa", d) for d in free}


def test_nc_240_08_topup_with_every_channel_closed_proposes_nothing(ctx):
    target(ctx, 60)
    app = connect_marketing(ctx, scopes=APP)
    own_schedule(ctx, app, off=["facebook_page", "zalo_oa", "video"])
    assert month_plan.run_topup(engine(), ctx["a"], now=WEDNESDAY)["content_items"] == 0
    assert added(ctx) == [] and plans(ctx)["pending"] == []


def test_nc_240_09_topup_topics_the_app_posts_itself_come_last():
    own = app_schedule.Ahead(topics={"Giới thiệu mực A"})
    [item] = month_plan.topup_items(date(2026, 12, 1), date(2026, 12, 23), ["zalo_oa"], [], ["mực A", "mực B"], [], set(),
                                    1, (), own)
    assert "mực B" in item["topic"]


def test_nc_240_10_dropped_items_keep_the_reason_until_restored(pctx):
    app = connect_marketing(pctx, scopes=APP)
    [plan] = plans(pctx)["pending"]
    web = [i for i in plan["items"] if i["channel"] == "wordpress" and i["planned_on"] >= "2027-01-02"]
    assert decide(pctx, plan, items=[i["id"] for i in web]).status_code == 200

    def call(n, op, **body):
        return pctx["client"].post(f"/ext/v1/content-plan/{web[n]['id']}/{op}", json={"app_ref": f"BAI-{n}"} | body,
                                   headers=as_app(pctx, app["key"]))

    def shown(n):
        main._buckets.clear()
        return next(i for i in sign_in(pctx).get("/org/content-plan?month=2027-01").json()["items"] if i["id"] == web[n]["id"])
    for n in range(3):
        assert call(n, "accept").status_code == 200
    assert call(0, "skip", reason="whatever").status_code == 422
    assert call(0, "skip", reason="app_taken").status_code == 200 and call(1, "skip", reason="over_cap").status_code == 200
    assert call(2, "skip").status_code == 200  # an app of before gives no reason
    assert [shown(n)["skip_reason"] for n in range(3)] == ["app_taken", "over_cap", None]
    [recent] = plans(pctx)["recent"]
    assert recent["app_dropped"] == {"app_taken": 1, "over_cap": 1, "other": 1}
    assert recent["handed"] == len(web) - 3 and recent["dropped"] == len(plan["items"]) - len(web)
    assert call(0, "unskip").status_code == 200 and shown(0)["skip_reason"] is None
    assert sign_in(pctx).post(f"/org/content-plan/items/{web[1]['id']}", json={"status": "planned"}).status_code == 200
    assert shown(1)["skip_reason"] is None


def test_nc_240_11_plan_alert_once_and_again_on_the_last_day(pctx, monkeypatch):
    key = connect_marketing(pctx, scopes=["reports.read"])["key"]

    def alert():
        r = pctx["client"].get("/ext/v1/plan-alert", headers=as_app(pctx, key))
        assert r.status_code == 200, r.text
        return r.json()["plans"]
    [plan] = plans(pctx)["pending"]
    [first] = alert()
    assert first["key"] == f"plan:{plan['id']}"
    assert first["text"] == f"Kế hoạch tháng 01/2027: {len(plan['items'])} mục nội dung và chỉ tiêu nhân viên, hạn duyệt 07/01"
    monkeypatch.setattr(action_plans, "_today", lambda c, now=None: date(2027, 1, 7))
    [last] = alert()
    assert last["key"] == first["key"] + ":last" and "HÔM NAY" in last["text"]
    monkeypatch.setattr(action_plans, "_today", lambda c, now=None: date(2027, 1, 8))
    assert alert() == []
    monkeypatch.setattr(action_plans, "_today", lambda c, now=None: date(2027, 1, 2))
    decide(pctx, plan, "reject")
    assert alert() == []
    other = connect_marketing(pctx, scopes=APP, name="App khác")["key"]
    assert pctx["client"].get("/ext/v1/plan-alert", headers=as_app(pctx, other)).status_code == 401  # not its scope

"""ONE-214, ONE-215: Zalo OA and Google Business posts up to one a day, and the posts a week of every channel changed on
a month that is already planned (synthetic data)."""
# ruff: noqa: F811
import os
import subprocess
from datetime import date, datetime, timedelta

import content_plan
import month_plan
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_app_briefs121 import as_app, connect, ctx  # noqa: F401
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401
from test_video_plan156 import VIDEO_APP, next_month, vctx  # noqa: F401

BOTH = ["zalo_oa", "google_business"]


def pace(c, month=None, **per_week):
    return c["client"].post("/org/content-plan/pace", json={"month": month or next_month(), **per_week})


def fill(c, channels=BOTH, month=None):
    return pace(c, month, **{content_plan.DAILY_CHANNELS[ch]: 7 for ch in channels})


def days_of(items, channel):
    return [i["planned_on"] for i in items if i["channel"] == channel and i.get("status", "planned") == "planned"]


def month_days(month):
    first = content_plan.parse_month(month)
    return [(first + timedelta(days=n)).isoformat()
            for n in range((content_plan.add_months(first, 1) - first).days)]


def test_nc_214_01_topics_and_angles_do_not_start_over():
    first = date(2027, 3, 1)
    products, keywords = ["Mực HP 12A", "Mực Canon 337"], ["nạp mực bình tân"]
    made = content_plan.build_items(first, first - timedelta(days=1), 0, 0, keywords, products, 0, 7, 0, 7)
    assert len(days_of(made, "zalo_oa")) == len(set(days_of(made, "google_business"))) == 31
    oa = [i for i in made if i["channel"] == "zalo_oa"]
    google = [i for i in made if i["channel"] == "google_business"]
    assert oa[0]["product"] == "Mực HP 12A" and google[0]["keyword"] == "nạp mực bình tân"  # search terms lead on Google
    assert len({i["topic"] for i in oa[:12]}) == len({i["topic"] for i in google[:12]}) == 12  # 3 labels x 4 angles
    later = content_plan.build_items(first, first - timedelta(days=1), 0, 0, keywords, products, 0, 1, 0, 0,
                                     {"zalo_oa": 4})
    assert later[0]["topic"] == oa[4]["topic"]


def test_nc_214_02_fill_an_existing_plan_once(vctx):
    client = sign_in(vctx)
    r = client.post("/org/content-plan", json={"month": next_month(), "web_per_week": 1, "facebook_per_week": 0,
                                               "oa_per_week": 1})
    before = r.json()["items"]
    kept = next(i for i in before if i["channel"] == "zalo_oa")
    client.post(f"/org/content-plan/items/{kept['id']}", json={"status": "skipped"})
    r = fill(vctx)
    assert r.status_code == 201, r.text
    items = r.json()["items"]
    for channel in BOTH:
        assert sorted(days_of(items, channel)) == month_days(next_month())  # every day once, the skipped day too
    assert next(i for i in items if i["id"] == kept["id"])["state"] == "skipped"
    assert len(days_of(items, "wordpress")) == len(days_of(before, "wordpress"))
    assert not any(i["broadcast"] for i in items if i["channel"] == "google_business")
    assert fill(vctx).json()["added"] == 0
    assert fill(vctx, []).status_code == pace(vctx, oa_per_week=8).status_code == pace(vctx, other=1).status_code == 422
    assert fill(vctx, month="2020-01").status_code == 422


def test_nc_214_03_fill_a_month_without_a_plan_and_operator_refused(vctx):
    sign_in(vctx)
    assert fill(vctx, ["google_business"]).json()["added"] == len(month_days(next_month()))
    with vctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='operator' WHERE organization_id=:a"), {"a": vctx["a"]})
    assert fill(vctx).status_code == 403


def test_nc_214_04_app_reads_takes_and_reports_google_posts(vctx):
    sign_in(vctx)
    items = fill(vctx, ["google_business"]).json()["items"]
    key = connect(vctx, scopes=VIDEO_APP)["key"]
    r = vctx["client"].get(f"/ext/v1/content-plan?month={next_month()}&channel=google_business",
                           headers=as_app(vctx, key))
    assert r.status_code == 200, r.text
    got = r.json()["items"]
    assert len(got) == len(items) and set(got[0]) == set(content_plan.GOOGLE_APP_KEYS) | {"taken_by_other_app"}
    url = f"/ext/v1/content-plan/{got[0]['id']}"
    assert vctx["client"].post(f"{url}/accept", json={"app_ref": "BAI-1"}, headers=as_app(vctx, key)).status_code == 200
    r = vctx["client"].post(f"{url}/posted", json={"app_ref": "BAI-1", "url": "https://local.google.com/p/1"},
                            headers=as_app(vctx, key))
    assert r.status_code == 200, r.text
    plan = sign_in(vctx).get(f"/org/content-plan?month={next_month()}").json()["items"]
    assert next(i for i in plan if i["id"] == got[0]["id"])["state"] == "posted"
    # Texts the app reads are masked, and a Google post is never a broadcast.
    edit = f"/org/content-plan/items/{got[1]['id']}"
    assert "0912345678" not in vctx["client"].post(edit, json={"key_message": "Gọi 0912345678"}).json()["key_message"]
    assert vctx["client"].post(edit, json={"broadcast": True}).status_code == 422


def test_nc_214_05_next_months_keep_the_daily_cadence(vctx):
    client = sign_in(vctx)
    client.post("/org/content-plan", json={"month": next_month(), "web_per_week": 2, "facebook_per_week": 1})
    fill(vctx, ["google_business"])
    import main
    with tenant_transaction(main.engine(), TenantContext(vctx["a"])) as c:
        cadence = month_plan.last_cadence(c)
    assert (cadence["web_per_week"], cadence["google_per_week"], cadence["oa_per_week"]) == (2, 7, 0)
    # A plan the owner makes later decides again.
    client.post("/org/content-plan", json={"month": content_plan.add_months(
        content_plan.parse_month(next_month()), 1).isoformat()[:7], "web_per_week": 1, "facebook_per_week": 0})
    with tenant_transaction(main.engine(), TenantContext(vctx["a"])) as c:
        assert month_plan.last_cadence(c)["google_per_week"] == 0


def test_nc_214_06_downgrade_refuses_to_drop_google_items(vctx):
    sign_in(vctx)
    fill(vctx, ["google_business"])
    result = subprocess.run(["alembic", "downgrade", "121_order_confirm_kind"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    assert result.returncode != 0 and "Google Business plan items would be lost" in result.stderr


def test_nc_214_07_this_month_starts_tomorrow(vctx):
    sign_in(vctx)
    today = datetime.now(month_plan.ZoneInfo("Asia/Ho_Chi_Minh")).date()
    r = fill(vctx, ["zalo_oa"], today.isoformat()[:7])
    assert r.status_code == 201, r.text
    assert all(i["planned_on"] > today.isoformat() for i in r.json()["items"])


def test_nc_215_01_a_week_keeps_or_gets_the_wanted_posts():
    days = [date(2027, 3, 1) + timedelta(days=n) for n in range(7)]
    full = [{"id": n, "planned_on": d, "fixed": False, "taken": False} for n, d in enumerate(days)]
    add, skip = content_plan.pace_week(days, 3, full)
    assert add == [] and sorted(set(range(7)) - set(skip)) == [1, 3, 5]  # spread over the week
    full[0]["fixed"] = True
    assert 0 not in content_plan.pace_week(days, 1, full)[1] and len(content_plan.pace_week(days, 0, full)[1]) == 6
    assert content_plan.pace_week(days, 3, full[:2]) == ([days[4]], [])
    assert len(content_plan.pace_week(days, 14, full)[0]) == 7  # Facebook may go up to two a day
    assert content_plan.pace_week(days, 7, full) == ([], [])
    for r in full[:4]:
        r["taken"] = True
    assert sorted(content_plan.pace_week(days, 4, full)[1]) == [4, 5, 6]  # what no app took goes first
    assert {4, 5, 6} < set(content_plan.pace_week(days, 2, full)[1])


def test_nc_215_02_lower_then_raise_only_the_channel_sent(vctx):
    client = sign_in(vctx)
    client.post("/org/content-plan", json={"month": next_month(), "web_per_week": 2, "facebook_per_week": 0,
                                           "oa_per_week": 7, "google_per_week": 7})
    before = client.get(f"/org/content-plan?month={next_month()}").json()
    assert before["pace"] == {"web_per_week": 2, "facebook_per_week": 0, "video_per_week": 0, "oa_per_week": 7,
                              "google_per_week": 7}
    r = pace(vctx, oa_per_week=3)
    assert r.status_code == 201, r.text
    low, first = r.json(), content_plan.parse_month(next_month())
    today = datetime.now(month_plan.ZoneInfo("Asia/Ho_Chi_Minh")).date()
    assert len(days_of(low["items"], "zalo_oa")) == len(content_plan.plan_days(first, today, 3))
    assert low["skipped"] == len(month_days(next_month())) - len(days_of(low["items"], "zalo_oa")) and low["added"] == 0
    assert low["pace"] == before["pace"] | {"oa_per_week": 3}
    for channel in ("wordpress", "google_business"):
        assert days_of(low["items"], channel) == days_of(before["items"], channel)
    high = pace(vctx, oa_per_week=7).json()
    assert sorted(days_of(high["items"], "zalo_oa")) == month_days(next_month()) and high["skipped"] == 0
    assert days_of(pace(vctx, google_per_week=0).json()["items"], "google_business") == []


def test_nc_215_03_posted_and_broadcast_items_stay(vctx):
    client = sign_in(vctx)
    items = fill(vctx, ["zalo_oa"]).json()["items"]
    client.post(f"/org/content-plan/items/{items[3]['id']}", json={"broadcast": True})
    key = connect(vctx, scopes=VIDEO_APP)["key"]
    url = f"/ext/v1/content-plan/{items[4]['id']}"
    vctx["client"].post(f"{url}/accept", json={"app_ref": "BAI-4"}, headers=as_app(vctx, key))
    assert vctx["client"].post(f"{url}/posted", json={"app_ref": "BAI-4"}, headers=as_app(vctx, key)).status_code == 200
    sign_in(vctx)
    left = [i["id"] for i in pace(vctx, oa_per_week=0).json()["items"] if i["status"] == "planned"]
    assert sorted(left) == sorted([items[3]["id"], items[4]["id"]])


def test_nc_215_04_items_the_app_took_reach_it_as_skipped(vctx):
    sign_in(vctx)
    items = fill(vctx, ["google_business"]).json()["items"]
    key = connect(vctx, scopes=VIDEO_APP)["key"]
    vctx["client"].post(f"/ext/v1/content-plan/{items[0]['id']}/accept", json={"app_ref": "BAI-1"},
                        headers=as_app(vctx, key))
    sign_in(vctx)
    pace(vctx, google_per_week=0)
    got = vctx["client"].get(f"/ext/v1/content-plan?month={next_month()}&channel=google_business",
                             headers=as_app(vctx, key)).json()["items"]
    assert next(i for i in got if i["id"] == items[0]["id"])["status"] == "skipped"


def test_nc_215_05_the_last_number_is_kept_for_later_months(vctx):
    client = sign_in(vctx)
    client.post("/org/content-plan", json={"month": next_month(), "web_per_week": 2, "facebook_per_week": 1,
                                           "google_per_week": 7})
    pace(vctx, google_per_week=4)
    pace(vctx, google_per_week=5, web_per_week=3)
    import main
    with tenant_transaction(main.engine(), TenantContext(vctx["a"])) as c:
        cadence = month_plan.last_cadence(c)
    assert (cadence["google_per_week"], cadence["web_per_week"], cadence["facebook_per_week"]) == (5, 3, 1)


def test_nc_215_06_month_with_only_daily_posts_still_gets_its_plan(vctx):
    client = sign_in(vctx)
    client.post("/org/content-plan", json={"month": next_month(), "web_per_week": 2, "facebook_per_week": 1})
    later = content_plan.add_months(content_plan.parse_month(next_month()), 1)
    fill(vctx, ["zalo_oa"], later.isoformat()[:7])
    import main
    with vctx["admin"].begin() as c:
        owner = c.scalar(text("SELECT user_id FROM memberships WHERE organization_id=:a LIMIT 1"), {"a": vctx["a"]})
    made = month_plan._content(main.engine(), vctx["a"], owner, later, [], [], later - timedelta(days=5))
    assert made["content"] == "made"
    items = client.get(f"/org/content-plan?month={later.isoformat()[:7]}").json()["items"]
    assert {i["channel"] for i in items} == {"wordpress", "facebook_page", "zalo_oa"}
    assert sorted(days_of(items, "zalo_oa")) == month_days(later.isoformat()[:7])  # nothing added to the daily channel
    again = month_plan._content(main.engine(), vctx["a"], owner, later, [], [], later - timedelta(days=5))
    assert again == {"content": "exists"}


def accept(c, key, item, ref):
    r = c["client"].post(f"/ext/v1/content-plan/{item['id']}/accept", json={"app_ref": ref}, headers=as_app(c, key))
    assert r.status_code == 200, r.text


def test_nc_215_07_videos_being_made_and_edited_items_stay(vctx):
    client = sign_in(vctx)
    items = client.post("/org/content-plan", json={"month": next_month(), "web_per_week": 0, "facebook_per_week": 0,
                                                   "video_per_week": 3, "oa_per_week": 7}).json()["items"]
    videos = [i for i in items if i["channel"] == "video"]
    edited = next(i for i in items if i["channel"] == "zalo_oa")
    client.post(f"/org/content-plan/items/{edited['id']}", json={"topic": "Bài anh tự viết"})
    key = connect(vctx, scopes=VIDEO_APP)["key"]
    for n, item in enumerate(videos):
        accept(vctx, key, item, f"VID-{n}")
    sign_in(vctx)
    r = pace(vctx, video_per_week=1, oa_per_week=0).json()
    assert len(days_of(r["items"], "video")) == len(videos) and r["kept_over"] > 0
    assert r["pace"]["video_per_week"] == 3  # what the month still holds, not what was asked
    assert [i["id"] for i in r["items"] if i["channel"] == "zalo_oa" and i["status"] == "planned"] == [edited["id"]]


def test_nc_215_08_a_post_that_went_out_first_is_still_counted(vctx):
    sign_in(vctx)
    item = fill(vctx, ["google_business"]).json()["items"][0]
    key = connect(vctx, scopes=VIDEO_APP)["key"]
    accept(vctx, key, item, "BAI-1")
    sign_in(vctx)
    assert pace(vctx, google_per_week=0).json()["kept_over"] == 0
    r = vctx["client"].post(f"/ext/v1/content-plan/{item['id']}/posted", headers=as_app(vctx, key),
                            json={"app_ref": "BAI-1", "url": "https://local.google.com/p/1"})
    assert r.status_code == 200, r.text
    plan = sign_in(vctx).get(f"/org/content-plan?month={next_month()}").json()["items"]
    assert next(i for i in plan if i["id"] == item["id"])["state"] == "posted"


def test_nc_215_09_today_and_live_one_posts_are_left_alone(vctx, monkeypatch):
    sign_in(vctx)
    today = datetime.now(month_plan.ZoneInfo("Asia/Ho_Chi_Minh")).date()
    first = today.replace(day=1)
    import main
    with vctx["admin"].begin() as c:
        owner = c.scalar(text("SELECT user_id FROM memberships WHERE organization_id=:a LIMIT 1"), {"a": vctx["a"]})
    with tenant_transaction(main.engine(), TenantContext(vctx["a"])) as c:
        item = content_plan.plan_item("zalo_oa", [("g", "Bài")], 0, today)
        [kept] = content_plan.add_items(c, vctx["a"], first, [item], user_id=owner, source="test")
    pace(vctx, first.isoformat()[:7], oa_per_week=0)
    plan = vctx["client"].get(f"/org/content-plan?month={first.isoformat()[:7]}").json()["items"]
    assert next(i for i in plan if i["id"] == kept)["status"] == "planned"
    # A website item with a post waiting for approval or approved on ONE is never skipped.
    web = pace(vctx, web_per_week=2).json()["items"]
    live = next(i for i in web if i["channel"] == "wordpress")["id"]
    monkeypatch.setattr(content_plan, "has_live_posts", lambda c, ids: {i for i in ids if str(i) == live})
    left = pace(vctx, web_per_week=0).json()
    assert [i["id"] for i in left["items"] if i["channel"] == "wordpress" and i["status"] == "planned"] == [live]
    assert left["kept_over"] == 1


def test_nc_216_01_an_app_takes_a_full_month_in_one_run(vctx, monkeypatch):
    import main
    main._buckets.clear()
    sign_in(vctx)
    items = fill(vctx).json()["items"]
    key = connect(vctx, scopes=VIDEO_APP)["key"]
    assert len(items) > 50
    for n, item in enumerate(items):
        accept(vctx, key, item, f"BAI-{n}")
    for channel in ("wordpress", *BOTH):
        r = vctx["client"].get(f"/ext/v1/content-plan?month={next_month()}&channel={channel}", headers=as_app(vctx, key))
        assert r.status_code == 200, r.text
    # Still limited, and the other doors keep their own lower limit.
    monkeypatch.setattr("connected_apps_api.CONTENT_PER_IP_MINUTE", 1)
    r = vctx["client"].get(f"/ext/v1/content-plan?month={next_month()}&channel=video", headers=as_app(vctx, key))
    assert r.status_code == 429
    codes = [vctx["client"].get("/ext/v1/briefs", headers=as_app(vctx, "x" * 40)).status_code for _ in range(31)]
    assert codes[:30] == [401] * 30 and codes[30] == 429

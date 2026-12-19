"""ONE-156: short videos in the monthly content plan, read by the marketing app with a content.read key (synthetic data)."""
# ruff: noqa: F811
import os
import subprocess
from uuid import uuid4

import content_plan
import kpis
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_app_briefs121 import as_app, connect, ctx, results, this_month  # noqa: F401
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401

VIDEO_APP = ["content.read", "results.write"]


@pytest.fixture
def vctx(ctx):
    yield ctx
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("DELETE FROM content_plan_items WHERE organization_id IN (:a, :b)"), ctx)
        c.execute(text("DELETE FROM audit_events WHERE organization_id IN (:a, :b) AND action LIKE 'content_plan.%'"), ctx)


def next_month():
    return content_plan.add_months(this_month(), 1).isoformat()[:7]


def make_plan(c, video=2, web=0, fb=0, month=None):
    r = sign_in(c).post("/org/content-plan", json={"month": month or next_month(), "web_per_week": web,
                                                   "facebook_per_week": fb, "video_per_week": video})
    assert r.status_code == 201, r.text
    return r.json()["items"]


def read(c, key, month=None, channel="video"):
    return c["client"].get(f"/ext/v1/content-plan?month={month or next_month()}&channel={channel}",
                           headers=as_app(c, key))


def accept(c, key, item_id, ref):
    return c["client"].post(f"/ext/v1/content-plan/{item_id}/accept", json={"app_ref": ref}, headers=as_app(c, key))


def test_nc_156_01_plan_builds_videos_with_brief_fields():
    first = content_plan.parse_month("2027-02")
    items = content_plan.build_items(first, first.replace(day=1) - content_plan.timedelta(days=1), 0, 0,
                                     ["mực máy in giá rẻ"], ["Mực HP 12A"], 2)
    assert len(items) == 8 and {i["channel"] for i in items} == {"video"}
    product, keyword = items[0], items[1]
    assert product["product"] == "Mực HP 12A" and product["keyword"] is None and "Mực HP 12A" in product["topic"]
    assert keyword["product"] is None and keyword["keyword"] == "mực máy in giá rẻ"
    assert all(i["platforms"] == ["tiktok", "reels", "shorts"] and i["cta"] and i["key_message"] for i in items)
    assert not any(ch.isdigit() for i in items for ch in i["cta"])  # no phone number in the default call to action
    # Without any source the plan still has a generic video.
    assert content_plan.build_items(first, first, 0, 0, [], [], 1)[0]["topic"] == content_plan.GENERIC["video"]


def test_nc_156_02_owner_plans_and_edits_videos(vctx):
    items = make_plan(vctx, video=2, web=1)
    videos = [i for i in items if i["channel"] == "video"]
    assert videos and all(i["state"] == "planned" and i["video"] is None for i in videos)
    assert all(i["script_brief"].startswith(f"# Bản giao kịch bản video {i['campaign']}") for i in videos)
    assert all("script_brief" not in i and i["platforms"] is None for i in items if i["channel"] != "video")
    client = sign_in(vctx)
    item = videos[0]
    r = client.post(f"/org/content-plan/items/{item['id']}", json={
        "product": "Máy in Canon 2900", "key_message": "Máy bền, gọi 0912345678 nhé", "cta": "",
        "platforms": ["facebook", "tiktok", "tiktok"]})
    assert r.status_code == 200, r.text
    changed = r.json()
    assert changed["product"] == "Máy in Canon 2900" and changed["cta"] is None
    assert "0912345678" not in changed["key_message"]  # text that goes to the app is masked like a brief
    assert changed["platforms"] == ["tiktok", "facebook"]
    assert "Máy in Canon 2900" in changed["script_brief"] and "Facebook" in changed["script_brief"]
    assert client.post(f"/org/content-plan/items/{item['id']}", json={"key_message": "  "}).status_code == 422
    assert client.post(f"/org/content-plan/items/{item['id']}", json={"platforms": []}).status_code == 422
    assert client.post(f"/org/content-plan/items/{item['id']}", json={"platforms": ["zalo"]}).status_code == 422
    post = next(i for i in items if i["channel"] == "wordpress")
    assert client.post(f"/org/content-plan/items/{post['id']}", json={"product": "x"}).status_code == 422
    assert sign_in(vctx, "viewer").post(f"/org/content-plan/items/{item['id']}",
                                        json={"product": "x"}).status_code == 403


def test_nc_156_03_app_reads_month_videos_with_content_read_only(vctx):
    items = make_plan(vctx, video=2, web=1, fb=1)
    videos = [i for i in items if i["channel"] == "video"]
    made = connect(vctx, scopes=VIDEO_APP)
    r = read(vctx, made["key"])
    assert r.status_code == 200, r.text
    got = r.json()["items"]
    assert [i["id"] for i in got] == [i["id"] for i in sorted(videos, key=lambda v: (v["planned_on"], v["id"]))]
    assert set(got[0]) == set(content_plan.APP_KEYS) | {"taken_by_other_app"}
    assert got[0]["campaign"].startswith("ONE-") and got[0]["app_ref"] is None
    # No key, a key without content.read, a wrong channel or month, another organization: nothing.
    assert vctx["client"].get(f"/ext/v1/content-plan?month={next_month()}&channel=video").status_code == 401
    other = connect(vctx, scopes=["briefs.read"], name="App khác")
    assert read(vctx, other["key"]).status_code == 401
    assert read(vctx, made["key"], channel="tiktok").status_code == 422  # wordpress is allowed since ONE-190
    assert read(vctx, made["key"], month="2020-01").status_code == 422
    assert read(vctx, made["key"], month="2027-13").status_code == 422
    sign_in(vctx).post(f"/org/apps/{made['id']}/revoke")
    assert read(vctx, made["key"]).status_code == 401


def test_nc_156_04_app_accepts_once_and_reports_views(vctx):
    videos = [i for i in make_plan(vctx, video=2) if i["channel"] == "video"]
    made = connect(vctx, scopes=VIDEO_APP)
    first, second = videos[0], videos[1]
    assert accept(vctx, made["key"], first["id"], "VID-1").json()["status"] == "accepted"
    assert accept(vctx, made["key"], first["id"], "VID-1").status_code == 200  # repeat is a no-op
    assert accept(vctx, made["key"], first["id"], "VID-2").status_code == 409  # already taken by another record
    assert accept(vctx, made["key"], second["id"], "VID-1").status_code == 409  # one record takes one item
    assert accept(vctx, made["key"], second["id"], "bad ref").status_code == 422
    assert accept(vctx, made["key"], uuid4(), "VID-3").status_code == 404
    other = connect(vctx, scopes=VIDEO_APP, name="App khác")
    assert accept(vctx, other["key"], first["id"], "X-1").status_code == 409
    seen = {i["id"]: i for i in read(vctx, other["key"]).json()["items"]}
    assert seen[first["id"]]["taken_by_other_app"] and seen[first["id"]]["app_ref"] is None
    seen = {i["id"]: i for i in read(vctx, made["key"]).json()["items"]}
    assert seen[first["id"]]["app_ref"] == "VID-1" and not seen[first["id"]]["taken_by_other_app"]
    # The app reports the figures of its record; the plan shows them on the item and the KPIs count them.
    month = this_month().isoformat()[:7]
    r = results(vctx, made["key"], [{"id": "VID-1", "kind": "video", "title": "Video mực 12A", "month": month,
                                     "metrics": {"posts": 1, "posts_video": 1, "video_views": 1250}}])
    assert r.status_code == 200, r.text
    plan = sign_in(vctx).get(f"/org/content-plan?month={next_month()}").json()["items"]
    shown = next(i for i in plan if i["id"] == first["id"])
    assert shown["state"] == "in_app" and shown["video"] == {"app_name": "App marketing", "posts": 1, "views": 1250,
                                                             "reported": True}
    assert next(i for i in plan if i["id"] == second["id"])["video"] is None
    by = {k["key"]: k for k in sign_in(vctx).get(f"/org/goals/{month}").json()["kpis"]}
    assert (by["marketing.videos"]["actual"], by["marketing.video_views"]["actual"]) == (1, 1250)


def test_nc_156_05_skipped_video_cannot_be_taken_but_the_app_still_sees_it(vctx):
    videos = [i for i in make_plan(vctx, video=1) if i["channel"] == "video"]
    made = connect(vctx, scopes=VIDEO_APP)
    sign_in(vctx).post(f"/org/content-plan/items/{videos[0]['id']}", json={"status": "skipped"})
    assert accept(vctx, made["key"], videos[0]["id"], "VID-9").status_code == 409
    seen = {i["id"]: i["status"] for i in read(vctx, made["key"]).json()["items"]}
    assert seen[videos[0]["id"]] == "skipped" and len(seen) == len(videos)


def test_nc_156_06_database_keeps_video_fields_consistent(vctx):
    videos = [i for i in make_plan(vctx, video=1, web=1) if i["channel"] == "video"]
    post_id = next(i["id"] for i in sign_in(vctx).get(f"/org/content-plan?month={next_month()}").json()["items"]
                   if i["channel"] == "wordpress")
    bad = [("UPDATE content_plan_items SET platforms=NULL WHERE id=:v", {"v": videos[0]["id"]}),
           ("UPDATE content_plan_items SET platforms=ARRAY['zalo'] WHERE id=:v", {"v": videos[0]["id"]}),
           ("UPDATE content_plan_items SET product='x' WHERE id=:v", {"v": post_id}),
           ("UPDATE content_plan_items SET app_ref='X', accepted_at=now() WHERE id=:v", {"v": videos[0]["id"]})]
    for sql, values in bad:
        with pytest.raises(DBAPIError), vctx["admin"].begin() as c:
            c.execute(text(sql), values)


def test_nc_156_07_kpi_catalog_and_scope():
    keys = {k.key for k in kpis.CATALOG}
    assert {"marketing.videos", "marketing.video_views"} <= keys
    import connected_apps
    assert "content.read" in connected_apps.SCOPES


def test_nc_156_08_downgrade_refuses_to_drop_video_items(vctx):
    make_plan(vctx, video=1)
    result = subprocess.run(["alembic", "downgrade", "082_effect_holdout"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    raised = [line for line in result.stderr.splitlines() if line.startswith("sqlalchemy.exc.")]
    assert result.returncode != 0
    assert raised == [("sqlalchemy.exc.ProgrammingError: (psycopg.errors.RaiseException) "
                      "video plan items or content.read scopes would be lost")]


def test_nc_157_01_video_topic_and_keyword_are_masked_for_the_app(vctx):
    items = make_plan(vctx, video=1, web=1)
    video = next(i for i in items if i["channel"] == "video")
    post = next(i for i in items if i["channel"] == "wordpress")
    client = sign_in(vctx)
    changed = client.post(f"/org/content-plan/items/{video['id']}", json={
        "topic": "Gọi chị Lan 0909123456 lan@x.vn", "keyword": "mực 0909123456"}).json()
    assert "0909123456" not in changed["topic"] + changed["keyword"] and "lan@x.vn" not in changed["topic"]
    made = connect(vctx, scopes=VIDEO_APP)
    seen = {i["id"]: i for i in read(vctx, made["key"]).json()["items"]}[video["id"]]
    assert "0909123456" not in seen["topic"] + seen["keyword"] + seen["script_brief"]
    # A website post stays as typed: it never goes to an app.
    kept = sign_in(vctx).post(f"/org/content-plan/items/{post['id']}", json={"topic": "Mực 12A giá tốt"}).json()
    assert kept["topic"] == "Mực 12A giá tốt"


def test_nc_157_02_app_takes_a_post_item_since_one_190(vctx):
    # ONE-157 refused website / Facebook items; ONE-190 (founder 19/12/2026, L4 M1) lets the app take them.
    items = make_plan(vctx, video=1, web=1, fb=1)
    made = connect(vctx, scopes=VIDEO_APP)
    for channel in ("wordpress", "facebook_page"):
        item = next(i for i in items if i["channel"] == channel)
        assert accept(vctx, made["key"], item["id"], f"P-{channel}").status_code == 200
    with vctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM content_plan_items WHERE app_id IS NOT NULL AND organization_id=:a"),
                        vctx) == 2

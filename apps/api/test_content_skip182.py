"""ONE-182: the marketing app that took a video or Zalo OA item skips it or restores it (synthetic data)."""
# ruff: noqa: F811
from uuid import uuid4

from sqlalchemy import text
from test_app_briefs121 import as_app, connect, ctx  # noqa: F401
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401
from test_video_plan156 import VIDEO_APP, accept, make_plan, next_month, read, vctx  # noqa: F401


def status(c, key, item_id, ref, action="skip"):
    return c["client"].post(f"/ext/v1/content-plan/{item_id}/{action}", json={"app_ref": ref}, headers=as_app(c, key))


def seen(c, key, channel="video"):
    return {i["id"]: i for i in read(c, key, channel=channel).json()["items"]}


def test_nc_182_01_app_skips_and_restores_its_video(vctx):
    videos = [i for i in make_plan(vctx, video=1) if i["channel"] == "video"]
    made = connect(vctx, scopes=VIDEO_APP)
    item = videos[0]["id"]
    assert accept(vctx, made["key"], item, "VID-12").status_code == 200
    r = status(vctx, made["key"], item, "VID-12")
    assert r.status_code == 200 and r.json() == {"id": item, "status": "skipped"}
    assert seen(vctx, made["key"])[item]["status"] == "skipped"
    assert seen(vctx, made["key"])[item]["app_ref"] == "VID-12"  # the app keeps its record
    plan = sign_in(vctx).get(f"/org/content-plan?month={next_month()}").json()["items"]
    assert next(i for i in plan if i["id"] == item)["state"] == "skipped"
    again = status(vctx, made["key"], item, "VID-12")  # repeat is a no-op
    assert again.status_code == 200 and again.json()["status"] == "skipped"
    r = status(vctx, made["key"], item, "VID-12", "unskip")
    assert r.status_code == 200 and r.json() == {"id": item, "status": "planned"}
    assert seen(vctx, made["key"])[item]["status"] == "planned"
    assert status(vctx, made["key"], item, "VID-12", "unskip").json()["status"] == "planned"
    with vctx["admin"].begin() as c:
        rows = c.execute(text("""SELECT action, metadata FROM audit_events WHERE organization_id=:a
          AND action IN ('content_plan.app_skip', 'content_plan.app_unskip') ORDER BY created_at"""), vctx).all()
        taken = c.execute(text("SELECT app_id, app_ref FROM content_plan_items WHERE id=:id"), {"id": item}).one()
    # Only real changes are logged, with the app and its record.
    assert [a for a, _ in rows] == ["content_plan.app_skip", "content_plan.app_unskip"]
    assert all(m == {"app_id": made["id"], "app_ref": "VID-12"} for _, m in rows)
    assert (str(taken.app_id), taken.app_ref) == (made["id"], "VID-12")


def test_nc_182_02_only_the_app_that_took_the_item_with_its_reference(vctx):
    items = make_plan(vctx, video=1, web=1)
    video = next(i["id"] for i in items if i["channel"] == "video")
    made = connect(vctx, scopes=VIDEO_APP)
    other = connect(vctx, scopes=VIDEO_APP, name="App khác")
    assert status(vctx, made["key"], video, "VID-12").status_code == 404  # not taken yet
    assert accept(vctx, made["key"], video, "VID-12").status_code == 200
    for action in ("skip", "unskip"):
        assert status(vctx, other["key"], video, "VID-12", action).status_code == 404
        assert status(vctx, made["key"], video, "VID-99", action).status_code == 404
        assert status(vctx, made["key"], video, "bad ref", action).status_code == 422
        assert status(vctx, made["key"], uuid4(), "VID-12", action).status_code == 404
    assert seen(vctx, made["key"])[video]["status"] == "planned"
    # A website post is never an app's item, even if a row somehow carried this app.
    plan = sign_in(vctx).get(f"/org/content-plan?month={next_month()}").json()["items"]
    post = next(i["id"] for i in plan if i["channel"] == "wordpress")
    assert status(vctx, made["key"], post, "VID-12").status_code == 404
    no_scope = connect(vctx, scopes=["results.write"], name="App không quyền")
    assert status(vctx, no_scope["key"], video, "VID-12").status_code == 401


def test_nc_182_03_skipping_an_oa_post_frees_its_broadcast_like_the_owner(vctx):
    r = sign_in(vctx).post("/org/content-plan", json={"month": next_month(), "web_per_week": 0,
                                                      "facebook_per_week": 0, "oa_per_week": 1, "oa_broadcasts": 1})
    assert r.status_code == 201, r.text
    oa = next(i for i in r.json()["items"] if i["channel"] == "zalo_oa" and i["broadcast"])
    made = connect(vctx, scopes=VIDEO_APP)
    assert accept(vctx, made["key"], oa["id"], "OA-1").status_code == 200
    assert status(vctx, made["key"], oa["id"], "OA-1").json()["status"] == "skipped"
    got = seen(vctx, made["key"], "zalo_oa")[oa["id"]]
    assert got["status"] == "skipped" and got["broadcast"] is False
    assert status(vctx, made["key"], oa["id"], "OA-1", "unskip").json()["status"] == "planned"
    got = seen(vctx, made["key"], "zalo_oa")[oa["id"]]
    assert got["status"] == "planned" and got["broadcast"] is False  # the owner marks it again if wanted


def test_nc_188_01_app_restores_only_what_it_skipped(vctx):
    """ONE-188 (founder 19/12/2026): an item the owner skipped on ONE stays skipped until the owner restores it."""
    videos = [i for i in make_plan(vctx, video=1) if i["channel"] == "video"]
    made = connect(vctx, scopes=VIDEO_APP)
    item = videos[0]["id"]
    assert accept(vctx, made["key"], item, "VID-12").status_code == 200
    assert sign_in(vctx).post(f"/org/content-plan/items/{item}", json={"status": "skipped"}).status_code == 200
    r = status(vctx, made["key"], item, "VID-12", "unskip")
    assert r.status_code == 409 and r.json()["detail"] == "owner_skipped"
    assert seen(vctx, made["key"])[item]["status"] == "skipped"
    assert status(vctx, made["key"], item, "VID-12").json()["status"] == "skipped"  # skip again: still a no-op
    assert status(vctx, made["key"], item, "VID-12", "unskip").status_code == 409  # and still the owner's skip
    # The owner restores it; then the app skips and restores it itself.
    assert sign_in(vctx).post(f"/org/content-plan/items/{item}", json={"status": "planned"}).status_code == 200
    assert status(vctx, made["key"], item, "VID-12").json()["status"] == "skipped"
    # The owner editing the topic of an item the app skipped keeps it the app's skip.
    assert sign_in(vctx).post(f"/org/content-plan/items/{item}", json={"topic": "Video mới"}).status_code == 200
    assert status(vctx, made["key"], item, "VID-12", "unskip").json()["status"] == "planned"
    # The owner skipping an item the app skipped makes it the owner's skip.
    assert status(vctx, made["key"], item, "VID-12").status_code == 200
    assert sign_in(vctx).post(f"/org/content-plan/items/{item}", json={"status": "skipped"}).status_code == 200
    assert status(vctx, made["key"], item, "VID-12", "unskip").status_code == 409
    with vctx["admin"].begin() as c:
        assert c.scalar(text("SELECT skipped_by_app FROM content_plan_items WHERE id=:id"), {"id": item}) is False


def test_nc_188_02_only_plan_channels_whatever_the_row_says():
    """Review #385 L2: the channel check stands on its own, not only on the database rules. Since ONE-190 an app may
    take a website or Facebook item too, so only a channel outside the plan's channels is refused here."""
    import connected_apps
    import content_plan
    import pytest

    app_id = uuid4()

    class Rows:
        def mappings(self):
            return self

        def first(self):
            return {"channel": "email", "status": "planned", "broadcast": False, "skipped_by_app": False,
                    "app_id": app_id, "app_ref": "VID-12"}

    class Conn:
        def execute(self, *_args, **_kwargs):
            return Rows()

    for wanted in ("skipped", "planned"):
        with pytest.raises(content_plan.Refused, match="not_found"):
            content_plan.app_set_status(Conn(), uuid4(), {"app_id": app_id}, uuid4(), "VID-12", wanted,
                                        connected_apps.EXT_ID_RE)

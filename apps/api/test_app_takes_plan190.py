"""ONE-190 (L4 M1): the marketing app takes website and Facebook items of ONE's plan too, and reports the post."""
# ruff: noqa: F811
from uuid import uuid4

import content_plan
import pytest
from fastapi.testclient import TestClient
from main import app as api
from sqlalchemy import text
from test_app_briefs121 import as_app, connect, ctx  # noqa: F401
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401
from test_content_plan050 import connect_wp, create, pctx, prepare_wp  # noqa: F401
from test_content_plan050 import next_month as first_of_next
from test_outbound046 import KEYS, actx, wctx  # noqa: F401
from test_video_plan156 import VIDEO_APP, accept, make_plan, next_month, read, vctx  # noqa: F401

URL = "https://www.facebook.com/100_200"


def posted(c, key, item_id, ref, url=URL):
    return c["client"].post(f"/ext/v1/content-plan/{item_id}/posted", json={"app_ref": ref, "url": url},
                            headers=as_app(c, key))


def plan_items(c):
    return {i["id"]: i for i in sign_in(c).get(f"/org/content-plan?month={next_month()}").json()["items"]}


def test_nc_190_01_app_takes_website_and_facebook_items_and_reports_the_post(vctx):
    items = make_plan(vctx, video=0, web=1, fb=1)
    web = next(i["id"] for i in items if i["channel"] == "wordpress")
    fb = next(i["id"] for i in items if i["channel"] == "facebook_page")
    made = connect(vctx, scopes=VIDEO_APP)
    got = read(vctx, made["key"], channel="facebook_page")
    assert got.status_code == 200
    item = next(i for i in got.json()["items"] if i["id"] == fb)
    assert {i["id"] for i in got.json()["items"]} == {i["id"] for i in items if i["channel"] == "facebook_page"}
    assert set(item) == {"id", "planned_on", "topic", "keyword", "campaign", "status", "app_ref", "taken_by_other_app"}
    assert item["id"] == fb and item["app_ref"] is None and item["taken_by_other_app"] is False
    assert accept(vctx, made["key"], fb, "BAI-7").status_code == 200
    assert accept(vctx, made["key"], web, "BAI-8").status_code == 200
    assert plan_items(vctx)[fb]["state"] == "in_app"
    r = posted(vctx, made["key"], fb, "BAI-7")
    assert r.status_code == 200 and r.json()["id"] == fb
    first_at = r.json()["posted_at"]
    shown = plan_items(vctx)[fb]
    assert shown["state"] == "posted" and shown["post_url"] == URL and shown["went_out_on"] is not None
    assert posted(vctx, made["key"], fb, "BAI-7").json()["posted_at"] == first_at  # same link: no-op
    fixed = posted(vctx, made["key"], fb, "BAI-7", url="https://www.facebook.com/100_201")
    assert fixed.json()["posted_at"] == first_at  # a corrected link keeps the first time
    assert plan_items(vctx)[fb]["post_url"] == "https://www.facebook.com/100_201"
    # Posted by hand without a link: the time is set, a link may come later.
    assert accept(vctx, made["key"], web, "BAI-8").status_code == 200
    bare = vctx["client"].post(f"/ext/v1/content-plan/{web}/posted", json={"app_ref": "BAI-8"},
                               headers=as_app(vctx, made["key"]))
    assert bare.status_code == 200 and plan_items(vctx)[web]["state"] == "posted"
    assert plan_items(vctx)[web]["post_url"] is None
    assert posted(vctx, made["key"], web, "BAI-8", url=None).json()["posted_at"] == bare.json()["posted_at"]
    assert posted(vctx, made["key"], web, "BAI-8", url="https://shop.example/bai-8").status_code == 200
    assert plan_items(vctx)[web]["post_url"] == "https://shop.example/bai-8"
    assert posted(vctx, made["key"], web, "BAI-8", url=None).status_code == 200  # no link: keeps the one it has
    assert plan_items(vctx)[web]["post_url"] == "https://shop.example/bai-8"
    with vctx["admin"].begin() as c:
        rows = c.execute(text("""SELECT metadata FROM audit_events WHERE organization_id=:a
          AND action='content_plan.app_posted' AND metadata->>'app_ref' = 'BAI-7' ORDER BY created_at"""),
                         vctx).scalars().all()
    assert [m["first"] for m in rows] == [True, False]
    assert all(m["app_ref"] == "BAI-7" and m["app_id"] == made["id"] for m in rows)


def test_nc_190_02_only_the_taking_app_reports_and_links_are_checked(vctx):
    items = make_plan(vctx, video=1, web=1)
    web = next(i["id"] for i in items if i["channel"] == "wordpress")
    made = connect(vctx, scopes=VIDEO_APP)
    other = connect(vctx, scopes=VIDEO_APP, name="App khác")
    assert posted(vctx, made["key"], web, "BAI-8").status_code == 404  # not taken yet
    assert accept(vctx, made["key"], web, "BAI-8").status_code == 200
    assert accept(vctx, other["key"], web, "BAI-9").status_code == 409
    seen = {i["id"]: i for i in read(vctx, other["key"], channel="wordpress").json()["items"]}
    assert seen[web]["taken_by_other_app"] is True and seen[web]["app_ref"] is None
    assert posted(vctx, other["key"], web, "BAI-8").status_code == 404
    assert posted(vctx, made["key"], web, "BAI-9").status_code == 404
    assert posted(vctx, made["key"], uuid4(), "BAI-8").status_code == 404
    for bad in ("http://shop.example/a", "javascript:alert(1)", "https://a.vn/x y", 'https://a.vn/"><b>',
                "https://" + "a" * 495):
        assert posted(vctx, made["key"], web, "BAI-8", url=bad).status_code == 422, bad
    no_scope = connect(vctx, scopes=["results.write"], name="App không quyền")
    assert posted(vctx, no_scope["key"], web, "BAI-8").status_code == 401
    assert plan_items(vctx)[web]["state"] == "in_app"
    # A skipped item cannot be reported as posted.
    assert vctx["client"].post(f"/ext/v1/content-plan/{web}/skip", json={"app_ref": "BAI-8"},
                               headers=as_app(vctx, made["key"])).status_code == 200
    assert posted(vctx, made["key"], web, "BAI-8").status_code == 409


def test_nc_190_03_one_and_the_app_never_both_make_the_same_post(pctx):
    ctx = pctx
    items = create(ctx["admin2"], first_of_next(), web=2, fb=0).json()["items"]
    web1, web2 = [i["id"] for i in items if i["channel"] == "wordpress"][:2]
    assert connect_wp(ctx["owner_client"]).status_code == 201
    assert prepare_wp(ctx["admin2"], ctx, plan_item_id=web1).status_code == 201  # ONE prepares a post for item 1
    r = ctx["owner_client"].post("/org/apps", json={"name": "App marketing", "department": "marketing",
                                                    "base_url": "https://marketing.example.invalid",
                                                    "scopes": ["content.read"]})
    assert r.status_code == 201, r.text
    key = r.json()["key"]
    try:
        with TestClient(api) as app_client:
            head = {"Authorization": f"Bearer {key}"}
            month = first_of_next().strftime("%Y-%m")
            seen = {i["id"]: i for i in app_client.get(f"/ext/v1/content-plan?month={month}&channel=wordpress",
                                                        headers=head).json()["items"]}
            assert seen[web1]["taken_by_other_app"] is True and seen[web2]["taken_by_other_app"] is False
            took = lambda item, ref: app_client.post(f"/ext/v1/content-plan/{item}/accept",
                                                     json={"app_ref": ref}, headers=head)
            assert took(web1, "BAI-1").status_code == 409  # ONE's live post holds it
            assert took(web2, "BAI-2").status_code == 200
        held = prepare_wp(ctx["admin2"], ctx, plan_item_id=web2, title="Bài khác cho mục 2")  # not a duplicate
        assert held.status_code == 409 and held.json()["detail"] == "Plan item taken by an app"  # review #399 L1
    finally:
        with ctx["admin"].begin() as c:
            c.execute(text("SET LOCAL session_replication_role = replica"))
            c.execute(text("UPDATE content_plan_items SET app_id=NULL, app_ref=NULL, accepted_at=NULL "
                           "WHERE organization_id IN (:a, :b)"), ctx)
            c.execute(text("DELETE FROM connected_apps WHERE organization_id IN (:a, :b)"), ctx)


def test_nc_190_04_schema_keeps_posted_fields_consistent(vctx):
    item = make_plan(vctx, video=0, web=1)[0]
    with pytest.raises(Exception, match="content_plan_items_posted_check"), vctx["admin"].begin() as c:
        c.execute(text("UPDATE content_plan_items SET posted_at=now() WHERE id=:id"), {"id": item["id"]})
    with pytest.raises(Exception, match="post_url_check|content_plan_items_post_url"), vctx["admin"].begin() as c:
        c.execute(text("UPDATE content_plan_items SET post_url='http://x.vn' WHERE id=:id"), {"id": item["id"]})
    assert content_plan.POST_URL.fullmatch(URL)

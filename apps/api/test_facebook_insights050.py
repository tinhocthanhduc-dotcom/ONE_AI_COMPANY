"""ONE-050 PR2 (ADR-0006 D3, D4, D5): Facebook Page read source, post engagement in the content calendar."""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import facebook_insights as fi
import httpx
import outbound
import pytest
import secret_box
import sync
from main import engine
from sqlalchemy import text
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_content_plan050 import (  # noqa: F401  (fixture)
    create,
    month_text,
    next_month,
    pctx,
    row,
    source,
)
from test_outbound042 import decide
from test_outbound046 import actx, wctx  # noqa: F401  (fixtures)
from test_outbound049 import FakeGraph
from test_outbound049 import connect as connect_fb
from test_outbound049 import prepare as prepare_fb
from test_sync import runs, sync_engine, yctx  # noqa: F401  (fixtures)

PAGE = "102938475610"
TOKEN = "EAAB" + "r" * 120
NOW = datetime(2026, 12, 9, 3, 0, tzinfo=UTC)


def body(**extra):
    return {"kind": "facebook_page", "entity": "post_metrics", "name": "Facebook Thành Đức",
            "config": {"page_id": PAGE}, "secret": TOKEN} | extra


def post(n, days_ago=1, page=PAGE, reactions=3, comments=1, shares=None):
    item = {"id": f"{page}_{n}", "created_time": (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%S+0000"),
            "reactions": {"data": [], "summary": {"total_count": reactions}},
            "comments": {"data": [], "summary": {"total_count": comments}}}
    if shares is not None:
        item["shares"] = {"count": shares}
    return item


class FakePage:
    """Graph API double for reading: /me, published_posts in pages of 2, insights per post."""

    def __init__(self, me=PAGE, posts=None, status=200, error=None, insights=None):
        self.me, self.status, self.error = me, status, error
        self.posts = [post(1, shares=2), post(2), post(3, page="999999999")] if posts is None else posts
        self.insights = insights if insights is not None else {}
        self.requests = []

    def handler(self, request):
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"code": self.error}} if self.error else {})
        path = request.url.path
        if path == "/v25.0/me":
            return httpx.Response(200, json={"id": self.me})
        if path == f"/v25.0/{PAGE}/published_posts":
            start = int(request.url.params.get("after") or 0)
            page = self.posts[start:start + 2]
            paging = {"cursors": {"after": str(start + 2)}}
            if start + 2 < len(self.posts):
                paging["next"] = "https://graph.facebook.com/next"
            return httpx.Response(200, json={"data": page, "paging": paging})
        if path.endswith("/insights"):
            post_id = path.split("/")[2]
            if self.insights.get(post_id) == "gone":
                return httpx.Response(400, json={"error": {"code": 100}})
            views, clicks = self.insights.get(post_id, (40, 5))
            return httpx.Response(200, json={"data": [{"name": "post_media_view", "values": [{"value": views}]},
                                                      {"name": "post_clicks", "values": [{"value": clicks}]}]})
        return httpx.Response(404, json={})

    def connector(self):
        return fi.make_connector(lambda: httpx.Client(transport=httpx.MockTransport(self.handler)), now=NOW)


@pytest.fixture
def keys(monkeypatch):
    public, private = secret_box.generate_keypair()
    monkeypatch.setenv("ONE_SECRETS_PUBLIC_KEY", public)
    return private


def add(ctx, data):
    r = ctx["client"].post("/org/data-sources", json=data)
    assert r.status_code == 201, r.text
    return r.json()


def run(ctx, src, page, private):
    assert ctx["client"].post(f"/org/data-sources/{src['id']}/sync").status_code == 201
    return sync.process_due(ctx["sync"], uuid4(), {"facebook_page": page.connector()}, private)


def test_nc_050_f01_source_shape(yctx, keys):  # noqa: F811
    src = add(yctx, body(config={"page_id": f" {PAGE} "}))
    assert src["config"] == {"page_id": PAGE} and src["has_secret"] and src["source_ref"] is None
    for bad in (body(entity="orders"), body(secret=None), body(secret="short"), body(config={"page_id": "abc"}),
                body(config={}), body(config={"page_id": PAGE, "x": 1}), body(source_ref="x"),
                body(mapping={"external_id": "A"}), {"kind": "google_sheets", "entity": "post_metrics", "name": "x",
                                                     "source_ref": "a" * 30, "config": {"sheet": "S"},
                                                     "mapping": {"external_id": "A"}}):
        assert yctx["client"].post("/org/data-sources", json=bad).status_code == 422, bad
    assert yctx["client"].post(f"/org/data-sources/{src['id']}/secret", json={"secret": "bad"}).status_code == 422
    with yctx["admin"].begin() as c, pytest.raises(Exception, match="facebook_shape"):
        c.execute(text("""INSERT INTO data_sources(id,organization_id,kind,entity,name,config,mapping,verify_code,created_by)
          VALUES (:id,:a,'facebook_page','post_metrics','x','{"page_id":"12345"}','{}',:code,:o)"""),
                  {"id": uuid4(), "a": yctx["a"], "code": "ONE-" + uuid4().hex, "o": yctx["owner"]})


def test_nc_050_f02_reads_only_this_pages_posts(yctx, keys):  # noqa: F811
    page = FakePage(insights={f"{PAGE}_2": "gone"})
    src = add(yctx, body())
    assert run(yctx, src, page, keys) == {"succeeded": 1}
    assert page.requests and all(r.method == "GET" for r in page.requests)
    assert all(r.url.host == "graph.facebook.com" and r.headers["authorization"] == f"Bearer {TOKEN}" for r in page.requests)
    assert all(TOKEN not in str(r.url) for r in page.requests)
    assert page.requests[0].url.path == "/v25.0/me"
    with yctx["admin"].connect() as c:
        rows = c.execute(text("""SELECT external_id, reactions, comments, shares, views, clicks FROM biz_post_metrics
          WHERE source_id=:s ORDER BY 1"""), {"s": src["id"]}).all()
    # The other Page's post is never stored; a metric Graph refuses is unknown (NULL), not 0.
    assert rows == [(f"{PAGE}_1", 3, 1, 2, 40, 5), (f"{PAGE}_2", 3, 1, 0, None, None)]


def test_nc_050_f03_person_token_and_errors(yctx, keys):  # noqa: F811
    src = add(yctx, body())
    person = FakePage(me="555555555")
    assert run(yctx, src, person, keys) == {"failed": 1}
    assert runs(yctx, src["id"])[-1]["error_code"] == "token_not_page"
    assert [r.url.path for r in person.requests] == ["/v25.0/me"]  # nothing else read
    for status, error, code in ((400, 190, "provider_auth_failed"), (403, 200, "no_access"), (400, 4, "provider_unavailable"),
                                (503, None, "provider_unavailable"), (302, None, "redirect_refused"), (400, 1, "provider_error")):
        other = add(yctx, body(name=f"Facebook {status} {error}"))  # manual syncs are limited per source and hour
        assert run(yctx, other, FakePage(status=status, error=error), keys) == {"failed": 1}
        assert runs(yctx, other["id"])[-1]["error_code"] == code


def test_nc_050_f04_parsing_limits():
    assert fi.check_page_id(" 12345 ") == "12345" and fi.check_page_id("12a45") is None and fi.check_page_id(5) is None
    assert fi._time("2026-12-09T03:04:05+0000") == datetime(2026, 12, 9, 3, 4, 5, tzinfo=UTC)
    assert fi._time("hôm qua") is None
    assert fi._count({"reactions": {"summary": {"total_count": -1}}}, "reactions") == 0
    assert fi._count({"shares": {"count": True}}, "shares") == 0
    with pytest.raises(fi.FacebookReadError):
        fi.Reader(None, "short")
    odd = FakePage(insights={f"{PAGE}_1": ("x", -1)})
    with httpx.Client(transport=httpx.MockTransport(odd.handler)) as client:
        assert fi.Reader(client, TOKEN).insights(f"{PAGE}_1") == {"post_media_view": None, "post_clicks": None}
    many = FakePage(posts=[post(n) for n in range(fi.MAX_POSTS + 2)])
    with httpx.Client(transport=httpx.MockTransport(many.handler)) as client, pytest.raises(fi.FacebookReadError) as exc:
        fi.read_page({"config": {"page_id": PAGE}, "entity": "post_metrics"}, TOKEN, client, NOW)
    assert exc.value.code == "too_many_rows"


def test_nc_050_f05_calendar_shows_facebook_engagement(pctx):  # noqa: F811
    ctx = pctx
    first = next_month()
    item = next(i for i in create(ctx["admin2"], first, web=0, fb=1).json()["items"])
    assert connect_fb(ctx["owner_client"]).status_code == 201
    approval = prepare_fb(ctx["admin2"], ctx, plan_item_id=item["id"]).json()
    assert decide(ctx["owner_client"], approval["id"]).status_code == 200
    graph = FakeGraph()
    assert outbound.process_next(engine(), ctx["a"], uuid4(), {"facebook_page": graph.channel(ctx)}) == "sent"
    url = f"/org/content-plan?month={month_text(first)}"
    listed = ctx["owner_client"].get(url).json()["items"][0]
    assert listed["state"] == "sent" and listed["facebook"] is None  # not synced yet
    with ctx["admin"].begin() as c:
        live = source(c, ctx["a"], ctx["owner"], "post_metrics")
        gone = source(c, ctx["a"], ctx["owner"], "post_metrics", deleted=True)
        when = datetime.now(UTC)
        row(c, "biz_post_metrics", ctx["a"], live, external_id=f"{PAGE}_700", posted_at=when, reactions=9, comments=4,
            shares=1, views=120, clicks=None)
        row(c, "biz_post_metrics", ctx["a"], gone, external_id=f"{PAGE}_700", posted_at=when, reactions=999, comments=0,
            shares=0, synced_at=when + timedelta(minutes=5))  # newer, but its source is deleted
        row(c, "biz_post_metrics", ctx["a"], live, external_id=f"{PAGE}_701", posted_at=when, reactions=50, comments=0,
            shares=0)
    fb = ctx["owner_client"].get(url).json()["items"][0]["facebook"]
    assert {k: fb[k] for k in ("reactions", "comments", "shares", "views", "clicks")} == \
        {"reactions": 9, "comments": 4, "shares": 1, "views": 120, "clicks": None}


def test_nc_065_05_post_metrics_purged_30_days_after_source_deleted(yctx, keys):  # noqa: F811
    """Review #126 L1: a deleted Page source's metrics go with the 30-day purge."""
    src = add(yctx, body())
    assert run(yctx, src, FakePage(), keys) == {"succeeded": 1}

    def stored():
        with yctx["admin"].connect() as c:
            return c.scalar(text("SELECT count(*) FROM biz_post_metrics WHERE source_id=:s"), {"s": src["id"]})

    assert stored() > 0
    assert yctx["client"].delete(f"/org/data-sources/{src['id']}").status_code == 200
    sync.purge_due(yctx["sync"])
    assert stored() > 0  # kept during the 30 days
    with yctx["admin"].begin() as c:
        c.execute(text("UPDATE data_sources SET deleted_at=now() - interval '31 days' WHERE id=:s"), {"s": src["id"]})
    assert sync.purge_due(yctx["sync"]) >= 1
    assert stored() == 0

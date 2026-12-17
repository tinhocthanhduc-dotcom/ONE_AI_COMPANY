"""ONE-162: the marketing board per channel and the inquiry sources Zalo OA, TikTok, YouTube (synthetic data only)."""
# ruff: noqa: F811
import os
import subprocess
from datetime import timedelta
from uuid import uuid4

import app_inquiries
import channel_board
import inquiries
import main
import pytest
from sqlalchemy import text
from test_app_briefs121 import connect, results, this_month
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401
from test_first_orders099 import KEY, ask, customer, match, now, order, seed

MONTH = this_month().isoformat()[:7]


@pytest.fixture
def bctx(mctx, monkeypatch):
    monkeypatch.setenv("ONE_CONTACT_HASH_KEY", KEY)
    for key in [k for k in main._buckets if k and str(k[0]).startswith("app-")]:
        main._buckets.pop(key, None)
    yield mctx
    with mctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("app_results", "app_briefs", "app_tasks", "connected_apps", "app_outbox", "collection_subjects",
                      "case_events", "cases", "inquiries"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), mctx)
        c.execute(text("""DELETE FROM audit_events WHERE organization_id IN (:a, :b)
          AND (action LIKE 'connected_app.%' OR action LIKE 'app_%')"""), mctx)
        c.execute(text("UPDATE memberships SET role='viewer' WHERE organization_id=:a AND user_id<>:owner"), mctx)


def board(ctx, **params):
    main._buckets.clear()  # test only: many sign-ins
    return sign_in(ctx).get("/org/marketing/channels", params={"month": MONTH} | params)


def by_key(body):
    return {r["key"]: r for r in body["channels"]}


def test_nc_162_01_every_source_in_exactly_one_channel():
    sources = [s for c in channel_board.CHANNELS for s in c.sources]
    assert len(sources) == len(set(sources)) and set(sources) == set(inquiries.SOURCES)
    assert {"zalo_oa", "tiktok", "youtube"} <= set(inquiries.SOURCES) and {"zalo_oa", "tiktok", "youtube"} <= set(
        app_inquiries.SOURCES)
    assert len({c.key for c in channel_board.CHANNELS}) == len(channel_board.CHANNELS)


def test_nc_162_02_board_per_channel(bctx):
    empty = board(bctx)
    assert empty.status_code == 200, empty.text
    body = empty.json()
    assert body["month"] == MONTH and body["apps_reported"] is False
    tiktok = by_key(body)["tiktok"]
    assert (tiktok["posts"], tiktok["views"], tiktok["inquiries"], tiktok["new_customers"]) == (None, None, 0, 0)
    assert by_key(body)["phone_call"]["content"] is False and tiktok["content"] is True

    a = ask(bctx, source="tiktok")
    ask(bctx, name="Chị Hoa", phone="0987000222", source="tiktok")
    ask(bctx, name="Anh Ba", phone="0987000333", source="zalo_oa")
    ask(bctx, name="Cô Tư", phone="0987000555", source="new_business")
    s = seed(bctx)
    ca = customer(bctx, s)
    walk_in = customer(bctx, s, name="Khách lẻ", phone="0987000444")
    order(bctx, s, ca, now() + timedelta(minutes=5), total=2_000_000)
    order(bctx, s, walk_in, now(), total=500_000)  # new customer with no inquiry behind
    assert match(bctx) == 1
    app = connect(bctx, scopes=["results.write"])
    r = results(bctx, app["key"], [
        {"id": "BAI-DANG", "kind": "posts", "title": "Bài đã đăng", "month": MONTH,
         "metrics": {"posts": 9, "posts_web": 3, "posts_facebook": 2, "posts_google": 1, "oa_posts": 2}},
        {"id": "VID-1", "kind": "video", "title": "Video thay mực", "month": MONTH,
         "metrics": {"posts": 3, "posts_video": 3, "video_views": 700, "video_tiktok": 1, "views_tiktok": 500,
                     "video_shorts": 1, "views_shorts": 150, "video_reels": 1, "views_reels": 50}}])
    assert r.status_code == 200, r.text
    body = board(bctx).json()
    rows = by_key(body)
    assert body["apps_reported"] is True
    assert (rows["tiktok"]["posts"], rows["tiktok"]["views"], rows["tiktok"]["inquiries"]) == (1, 500, 2)
    assert (rows["tiktok"]["new_customers"], rows["tiktok"]["first_orders_minor"]) == (1, 2_000_000)
    assert (rows["youtube"]["posts"], rows["youtube"]["views"]) == (1, 150)
    assert (rows["facebook"]["posts"], rows["facebook"]["views"]) == (3, 50)
    # Review #342 M1: no views_zalo reported → no figure for the OA, though TikTok has one
    assert (rows["zalo_oa"]["posts"], rows["zalo_oa"]["views"], rows["zalo_oa"]["inquiries"]) == (2, None, 1)
    assert (rows["website"]["posts"], rows["google_maps"]["posts"], rows["google_ads"]["posts"]) == (3, 1, None)
    assert rows["outreach"]["inquiries"] == 1 and rows["outreach"]["posts"] is None
    assert body["totals"] == {"posts": 12, "views": 700, "inquiries": 4, "new_customers": 1,
                              "first_orders_minor": 2_000_000}
    assert (body["all_new_customers"], body["unattributed_new_customers"]) == (2, 1)
    assert a  # the inquiry exists


def test_nc_162_03_views_unknown_until_reported_per_platform_and_oa_fallback(bctx):
    app = connect(bctx, scopes=["results.write"])
    results(bctx, app["key"], [{"id": "BAI-DANG", "kind": "posts", "title": "Bài", "month": MONTH,
                                "metrics": {"posts": 4, "posts_zalo": 1, "video_views": 90, "posts_video": 2,
                                            "video_zalo": 1, "oa_followers": 320}}])
    rows = by_key(board(bctx).json())
    assert rows["zalo_oa"]["posts"] == 2  # no oa_posts yet: article + video posts on the OA
    assert rows["tiktok"]["views"] is None and rows["facebook"]["views"] is None  # total views, no platform split
    assert rows["tiktok"]["posts"] == 0  # the app reported the month: no TikTok video posted
    assert board(bctx).json()["oa_followers"] == 320


def test_nc_162_04_access_month_and_isolation(bctx):
    assert board(bctx, month="2026-13").status_code == 422
    assert board(bctx, month="2020-01").status_code == 422
    main._buckets.clear()
    assert sign_in(bctx, "viewer").get("/org/marketing/channels").status_code == 403
    with bctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO memberships(id, organization_id, user_id, role, status) VALUES
          (gen_random_uuid(), :b, :owner, 'owner', 'active')"""), bctx)
        c.execute(text("""INSERT INTO inquiries(id, organization_id, name, phone, source, created_by)
          VALUES (:id, :b, 'Khách nơi khác', '0912345678', 'tiktok', :owner)"""), bctx | {"id": uuid4()})
    try:
        assert by_key(board(bctx).json())["tiktok"]["inquiries"] == 0  # B's inquiry is not A's
    finally:
        with bctx["admin"].begin() as c:
            c.execute(text("SET LOCAL session_replication_role = replica"))
            c.execute(text("DELETE FROM inquiries WHERE organization_id=:b"), bctx)
            c.execute(text("DELETE FROM memberships WHERE organization_id=:b AND user_id=:owner"), bctx)


def test_nc_162_05_new_sources_accepted_and_app_names(bctx):
    owner = sign_in(bctx)
    for source in ("zalo_oa", "tiktok", "youtube"):
        r = owner.post("/org/inquiries", json={"name": "Khách", "phone": "0912345670", "source": source})
        assert r.status_code == 201, r.text
    assert owner.post("/org/inquiries", json={"name": "Khách", "phone": "0912345670",
                                              "source": "instagram"}).status_code == 422
    assert app_inquiries.NAMES["tiktok"] == "Khách TikTok"
    listed = owner.get("/org/inquiries", params={"source": "youtube"}).json()["inquiries"]
    assert len(listed) == 1


def test_nc_162_06_downgrade_refuses_to_drop_new_sources(bctx):
    ask(bctx, source="youtube")
    result = subprocess.run(["alembic", "downgrade", "087_send_switches"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    raised = [line for line in result.stderr.splitlines() if line.startswith("sqlalchemy.exc.")]
    assert result.returncode != 0
    expected = ("sqlalchemy.exc.ProgrammingError: (psycopg.errors.RaiseException) "
                "inquiries with the new sources would be lost")
    assert raised == [expected]
    with bctx["admin"].connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == "099_platform_owner_password"


def test_nc_162_07_unattributed_never_negative(bctx, monkeypatch):
    """Review #342 L1: the two counts use different dates (inquiry first order vs the customer's earliest order)."""
    real = inquiries.new_customers

    def fake(conn, start, end):
        return real(conn, start, end) | {"all_new_customers": 1, "via_inquiries": 3}
    monkeypatch.setattr(inquiries, "new_customers", fake)
    body = board(bctx).json()
    assert body["unattributed_new_customers"] == 0 and body["all_new_customers"] == 1


def test_nc_162_08_views_of_one_platform_leave_the_others_unknown(bctx):
    app = connect(bctx, scopes=["results.write"])
    results(bctx, app["key"], [{"id": "VID-9", "kind": "video", "title": "Video", "month": MONTH,
                                "metrics": {"posts": 2, "posts_video": 2, "video_tiktok": 1, "views_tiktok": 40,
                                            "video_ig": 1}}])
    rows = by_key(board(bctx).json())
    assert rows["tiktok"]["views"] == 40
    assert rows["facebook"]["views"] is None and rows["facebook"]["posts"] == 1  # IG posted, views not read yet
    assert rows["youtube"]["views"] is None and rows["zalo_oa"]["views"] is None

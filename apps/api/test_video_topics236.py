"""ONE-236: planned videos do not crowd on a few products, and two videos about one product are two scripts
(synthetic data)."""
# ruff: noqa: F811
from datetime import date, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import biz_metrics
import campaign
import content_plan
import month_plan
import pytest
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_app_briefs121 import as_app, connect, ctx  # noqa: F401
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401
from test_video_plan156 import VIDEO_APP, accept, next_month, read, vctx  # noqa: F401

FIRST = date(2027, 1, 1)
BEFORE = FIRST - timedelta(days=1)
PRODUCTS = [f"Hộp mực {n}A" for n in range(101, 121)]


def videos(products, per_week, keywords=(), uses=(), first=FIRST):
    return content_plan.build_items(first, first - timedelta(days=1), 0, 0, list(keywords), list(products), per_week,
                                    videos=uses)


def nearest(items):
    names = [(i["planned_on"], content_plan.topic_name(i["product"] or i["keyword"])) for i in items]
    return min(abs((d - e).days) for n, (d, a) in enumerate(names) for e, b in names[:n] if content_plan.same_topic(a, b))


@pytest.mark.parametrize("a,b,same", [
    ("Mực nạp chai 12A 140g", "Mực nạp 12A / 303", True),
    ("Hộp mực 136X", "Hộp mực HP 136X/ W1360X có chip", True),
    ("Trống drum 12A", "Mực nạp chai 12A", False),
    ("Hộp mực Canon 051", "Hộp mực Canon 051H", False),
    ("Mực nạp chai 140g", "Mực nạp chai 1kg", True),
    ("Mực nạp Brother 140g", "Mực nạp Canon 140g", False),
    ("Máy in A4 Canon 2900", "Máy in A4 Brother L2321D", False),
    ("Áo thun trắng", "Áo thun đen", False),
    ("Máy in HP 107w", "Máy in HP 135w", False),
    ("Máy in Canon 6030w", "Máy in Canon 243w", False),
    ("Máy in Canon LBP 6030w", "Máy in Canon LBP6030", True),
    ("Hộp mực TN2385", "Hộp mực Brother TN-2385", True),
    ("Hộp mực TN 2385 chai 100 g", "Hộp mực TN2385", True),
    ("Giấy A4 Double A 500 tờ", "Giấy A4 IK 500 tờ", False),
    ("Giấy A4 IK 500 tờ", "Giấy A4 IK", True),
])
def test_nc_236_01_same_product_under_other_names(a, b, same):
    assert content_plan.same_topic(content_plan.topic_name(a), content_plan.topic_name(b)) is same


def test_nc_236_02_a_month_does_not_repeat_a_product_when_there_are_enough():
    items = videos(PRODUCTS, 3)
    assert len(items) == 13 and len({i["product"] for i in items}) == 13
    assert items[0]["product"] == PRODUCTS[0]  # best seller first
    eight = videos(PRODUCTS[:8], 3)
    assert nearest(eight) >= content_plan.VIDEO_GAP_DAYS
    assert max(sum(i["product"] == p for i in eight) for p in PRODUCTS) == 2


def test_nc_236_03_few_products_stay_far_apart_with_other_angles():
    items = videos(PRODUCTS[:4], 7)
    assert nearest(items) == 4 and len({i["topic"] for i in items}) == 24  # 4 products x 6 angles, then again
    assert len({i["key_message"] for i in items[:24]}) == 24
    # An angle comes back only after the others, the one used longest ago first.
    assert items[24]["topic"] == items[0]["topic"]
    generic = videos([], 2)
    assert {i["topic"] for i in generic} == {content_plan.GENERIC["video"]}


def test_nc_236_04_next_month_goes_on_from_the_videos_before():
    uses = [content_plan.video_use(date(2026, 12, 30), f"Video giới thiệu: {PRODUCTS[0]}", PRODUCTS[0]),
            content_plan.video_use(date(2026, 11, 3), f"Giao bù: Video giới thiệu: {PRODUCTS[1]}", PRODUCTS[1])]
    items = videos(PRODUCTS[:3], 1, uses=uses)
    assert [i["product"] for i in items[:3]] == [PRODUCTS[2], PRODUCTS[0], PRODUCTS[1]]
    assert items[2]["topic"] == f"Video cách chọn đúng: {PRODUCTS[1]}"
    assert len(uses) == 2  # the caller's list is not changed


def test_nc_236_05_topup_video_keeps_away_and_changes_angle():
    today = date(2027, 1, 20)
    uses = [content_plan.video_use(date(2027, 1, 19), "Video giới thiệu: A", "A")]
    items = month_plan.topup_items(FIRST, today, ["video"], [], ["A", "B"], ["A"], set(), 1, uses)
    assert items[0]["topic"] == "Giao bù: Video giới thiệu: B"
    # Most viewed first even when another product was made less often.
    seen = [content_plan.video_use(date(2026, 12, 1), "Video giới thiệu: A", "A")]
    assert month_plan.topup_items(FIRST, today, ["video"], [], ["B", "A"], ["A"], set(), 1, seen)[0]["product"] == "A"
    alone = month_plan.topup_items(FIRST, today, ["video"], [], ["A"], ["A"], set(), 1, uses)
    assert alone[0]["topic"] == "Giao bù: Video cách chọn đúng: A"


def test_nc_236_06_topic_sources_merge_names_and_read_past_ten(vctx, monkeypatch):
    names = ["Mực nạp chai 12A 140g", "Mực nạp 12A / 303", *PRODUCTS, "Hộp mực 999A"]
    asked = []

    def top(_conn, _params, limit=biz_metrics.TOP_N):
        asked.append(limit)
        return [{"key": str(n), "label": label} for n, label in enumerate(names)][:limit], False

    monkeypatch.setattr(biz_metrics, "_top_products", top)
    import main
    _keywords, products, _today = content_plan.topic_sources(main.engine(), vctx["a"])
    assert asked == [content_plan.PRODUCTS_READ]
    assert products == [names[0], *PRODUCTS][:content_plan.PRODUCT_TOPICS]


def put(c, day, product, topic=None):
    item = str(uuid4())
    with c["admin"].begin() as conn:
        conn.execute(text("""INSERT INTO content_plan_items(id, organization_id, month, planned_on, channel, topic,
            campaign, created_by, platforms, product, key_message)
          VALUES (:id, :a, :m, :d, 'video', :t, :code, :o, ARRAY['tiktok'], :p, 'Ý chính')"""),
                     {"id": item, "a": c["a"], "m": day.replace(day=1), "d": day, "p": product, "o": c["owner"],
                      "t": topic or f"Video giới thiệu: {product}", "code": campaign.new_code()})
    return item


def sources(monkeypatch, products):
    real = content_plan.topic_sources
    monkeypatch.setattr(content_plan, "topic_sources", lambda engine, org: ([], products, real(engine, org)[2]))


def refresh(c, month=None):
    return sign_in(c).post("/org/content-plan/videos/refresh", json={"month": month or next_month()})


def test_nc_236_07_refresh_replaces_only_the_crowded_videos_and_the_app_follows(vctx, monkeypatch):
    sign_in(vctx)
    sources(monkeypatch, PRODUCTS[:6])
    first = content_plan.parse_month(next_month())
    a, b = PRODUCTS[:2]
    days = [first + timedelta(days=n) for n in (2, 4, 6, 24)]
    first_a, second_a, only_b, far_a = put(vctx, days[0], a), put(vctx, days[1], a), put(vctx, days[2], b), put(
        vctx, days[3], a)
    edited = put(vctx, days[1], a)
    posted = put(vctx, days[2], a)
    vctx["client"].post(f"/org/content-plan/items/{edited}", json={"key_message": "Anh tự viết"})
    key = connect(vctx, scopes=VIDEO_APP)["key"]
    assert accept(vctx, key, posted, "VID-0").status_code == 200
    assert vctx["client"].post(f"/ext/v1/content-plan/{posted}/posted", json={"app_ref": "VID-0"},
                               headers=as_app(vctx, key)).status_code == 200
    assert accept(vctx, key, second_a, "VID-1").status_code == 200
    r = refresh(vctx)
    assert r.status_code == 201, r.text
    items = {i["id"]: i for i in r.json()["items"]}
    # The edited and the posted video about A stay, so the two plain ones next to them go; B stays. The last one is
    # far enough, but repeats the introduction.
    assert r.json()["replaced"] == 3
    assert {i for i in items if items[i]["status"] == "skipped"} == {first_a, second_a, far_a}
    new = [i for i in items.values() if i["id"] not in {first_a, second_a, only_b, far_a, edited, posted}]
    assert sorted(i["planned_on"] for i in new) == [d.isoformat() for d in (days[0], days[1], days[3])]
    assert not {a, b} & {i["product"] for i in new} and len({i["product"] for i in new}) == 3
    seen = {i["id"]: i for i in read(vctx, key).json()["items"]}
    assert seen[second_a]["status"] == "skipped"
    assert all(accept(vctx, key, i["id"], f"VID-{n}").status_code == 200 for n, i in enumerate(new, 10))
    again = refresh(vctx).json()
    assert again["replaced"] == 0 and len(again["items"]) == len(items)


def test_nc_236_08_refresh_leaves_what_it_cannot_improve(vctx, monkeypatch):
    sign_in(vctx)
    sources(monkeypatch, PRODUCTS[:1])
    first = content_plan.parse_month(next_month())
    put(vctx, first + timedelta(days=2), PRODUCTS[0])
    put(vctx, first + timedelta(days=4), PRODUCTS[0])
    r = refresh(vctx).json()  # one product only: the second video keeps its day and gets another angle
    assert r["replaced"] == 1
    assert {i["topic"] for i in r["items"] if i["status"] == "planned"} == {
        f"Video giới thiệu: {PRODUCTS[0]}", f"Video cách chọn đúng: {PRODUCTS[0]}"}
    assert refresh(vctx).json()["replaced"] == 0
    assert refresh(vctx, "2020-01").status_code == refresh(vctx, "x" * 7).status_code == 422
    with vctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='operator' WHERE organization_id=:a"), {"a": vctx["a"]})
    assert refresh(vctx).status_code == 403


def test_nc_236_09_raising_the_pace_keeps_new_videos_away_from_planned_ones(vctx, monkeypatch):
    sign_in(vctx)
    sources(monkeypatch, PRODUCTS)
    client = vctx["client"]
    client.post("/org/content-plan", json={"month": next_month(), "web_per_week": 0, "facebook_per_week": 0,
                                           "video_per_week": 2})
    r = client.post("/org/content-plan/pace", json={"month": next_month(), "video_per_week": 4})
    assert r.status_code == 201 and r.json()["added"] > 0
    planned = [i for i in r.json()["items"] if i["status"] == "planned"]
    assert len({i["product"] for i in planned}) == len(planned)


def test_nc_236_10_without_products_nothing_is_replaced(vctx, monkeypatch):
    sign_in(vctx)
    first = content_plan.parse_month(next_month())
    for n in (2, 4):
        put(vctx, first + timedelta(days=n), PRODUCTS[0])
    real = content_plan.topic_sources
    monkeypatch.setattr(content_plan, "topic_sources", lambda engine, org: (["mực in"], [], real(engine, org)[2]))
    assert refresh(vctx).json()["replaced"] == 0


def test_nc_236_11_refresh_from_tomorrow_never_nearer_and_audited(vctx, monkeypatch):
    sign_in(vctx)
    sources(monkeypatch, PRODUCTS)
    today = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()
    now, later = put(vctx, today, PRODUCTS[0]), put(vctx, today, PRODUCTS[0])
    r = refresh(vctx, today.isoformat()[:7])
    assert r.json()["replaced"] == 0 and {i["id"] for i in r.json()["items"]} == {now, later}
    with vctx["admin"].begin() as c:
        assert c.scalar(text("""SELECT metadata FROM audit_events WHERE organization_id=:a
          AND action='content_plan.video_refresh'"""), vctx) == {"month": today.isoformat()[:7], "replaced": 0}
    # A repeated topic far from its twin stays when the only other angle would land nearer another video.
    pool, intro = [("p", PRODUCTS[0])], f"Video giới thiệu: {PRODUCTS[0]}"
    twin = [content_plan.video_use(FIRST, intro, PRODUCTS[0])]
    far = content_plan.video_use(FIRST + timedelta(days=20), intro, PRODUCTS[0])
    skip, items = content_plan.replacements(pool, [("x", far)], twin)
    assert skip == ["x"] and items[0]["topic"].startswith("Video cách chọn đúng")
    near = [content_plan.video_use(FIRST + timedelta(days=21), "Video giới thiệu: Trống 9X1", "Trống 9X1")]
    skip, items = content_plan.replacements([("p", "Trống 9X1")], [("x", far)], [*twin, *near])
    assert skip == [] and items == []


def test_nc_236_12_plans_look_at_the_videos_of_the_months_before(vctx, monkeypatch):
    sign_in(vctx)
    sources(monkeypatch, PRODUCTS[:2])
    first = content_plan.parse_month(next_month())
    put(vctx, first - timedelta(days=1), PRODUCTS[0])
    old = put(vctx, content_plan.add_months(first, -content_plan.RECENT_MONTHS - 1), PRODUCTS[1])
    import main
    with tenant_transaction(main.engine(), TenantContext(vctx["a"])) as c:
        assert [u["day"] for u in content_plan.video_uses(c, first)] == [first - timedelta(days=1)]
        assert content_plan.video_uses(c, content_plan.add_months(first, -1))[0]["day"].month == (
            content_plan.add_months(first, -4).month)
    made = vctx["client"].post("/org/content-plan", json={"month": next_month(), "web_per_week": 0,
                                                          "facebook_per_week": 0, "video_per_week": 3}).json()["items"]
    assert made[0]["product"] == PRODUCTS[1] and old
    assert next(i for i in made if i["product"] == PRODUCTS[0])["topic"].startswith("Video cách chọn đúng")

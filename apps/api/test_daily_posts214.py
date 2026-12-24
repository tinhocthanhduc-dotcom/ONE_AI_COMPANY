"""ONE-214: one Zalo OA and one Google Business post a day in the content plan (synthetic data)."""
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


def fill(c, channels=BOTH, month=None):
    return c["client"].post("/org/content-plan/fill", json={"month": month or next_month(), "channels": channels})


def days_of(items, channel):
    return [i["planned_on"] for i in items if i["channel"] == channel]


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
        assert sorted(days_of(items, channel)) == month_days(next_month())  # every day once, skipped day left alone
    assert next(i for i in items if i["id"] == kept["id"])["state"] == "skipped"
    assert len(days_of(items, "wordpress")) == len(days_of(before, "wordpress"))
    assert not any(i["broadcast"] for i in items if i["channel"] == "google_business")
    assert fill(vctx).json()["added"] == 0
    assert fill(vctx, ["wordpress"]).status_code == fill(vctx, []).status_code == 422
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

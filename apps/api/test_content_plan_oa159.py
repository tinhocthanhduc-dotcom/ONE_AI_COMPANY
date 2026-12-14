"""ONE-159: Zalo OA posts and broadcasts in the monthly content plan, read by the marketing app (synthetic data)."""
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
from test_video_plan156 import VIDEO_APP, next_month, vctx  # noqa: F401


def make_plan(c, oa=2, broadcasts=0, video=0, web=0):
    r = sign_in(c).post("/org/content-plan", json={"month": next_month(), "web_per_week": web, "facebook_per_week": 0,
                                                   "video_per_week": video, "oa_per_week": oa,
                                                   "oa_broadcasts": broadcasts})
    assert r.status_code == 201, r.text
    return r.json()["items"]


def read(c, key, channel="zalo_oa"):
    return c["client"].get(f"/ext/v1/content-plan?month={next_month()}&channel={channel}", headers=as_app(c, key))


def accept(c, key, item_id, ref):
    return c["client"].post(f"/ext/v1/content-plan/{item_id}/accept", json={"app_ref": ref}, headers=as_app(c, key))


def change(c, item_id, **values):
    """With the session the test signed in once (login is rate limited)."""
    return c["client"].post(f"/org/content-plan/items/{item_id}", json=values)


def test_nc_159_01_plan_builds_oa_posts_and_spreads_broadcasts():
    first = content_plan.parse_month("2027-02")
    items = content_plan.build_items(first, first - content_plan.timedelta(days=1), 0, 0, ["mực máy in giá rẻ"],
                                     ["Mực HP 12A"], 0, 2, 4)
    oa = [i for i in items if i["channel"] == "zalo_oa"]
    assert len(oa) == len(items) == 8
    assert all(i["key_message"] and i["cta"] and "platforms" not in i for i in oa)
    assert oa[0]["product"] == "Mực HP 12A" and oa[1]["keyword"] == "mực máy in giá rẻ"
    marked = [i["planned_on"] for i in oa if i["broadcast"]]
    assert len(marked) == 4 and len({d.isocalendar()[1] for d in marked}) == 4  # one a week, not four on day one
    # Never more than the cap, never more than there are OA posts.
    assert sum(i.get("broadcast", False) for i in content_plan.build_items(first, first, 0, 0, [], [], 0, 1, 9)) <= 4
    few = content_plan.build_items(content_plan.parse_month("2027-02"), content_plan.parse_month("2027-02")
                                   .replace(day=25), 0, 0, [], [], 0, 1, 4)
    assert sum(i["broadcast"] for i in few) == len(few) <= 4
    assert content_plan.build_items(first, first, 0, 0, [], [], 0, 1)[0]["topic"] == content_plan.GENERIC["zalo_oa"]


def test_nc_159_02_owner_marks_broadcasts_up_to_the_cap(vctx):
    items = make_plan(vctx, oa=3, broadcasts=2, web=1)  # signs in; change() reuses that session
    oa = [i for i in items if i["channel"] == "zalo_oa"]
    assert sum(i["broadcast"] for i in oa) == 2 and all(i["state"] == "planned" and i["zalo_oa"] is None for i in oa)
    assert all(not i["broadcast"] for i in items if i["channel"] != "zalo_oa")
    free = [i for i in oa if not i["broadcast"]]
    assert change(vctx, free[0]["id"], broadcast=True).json()["broadcast"] is True
    assert change(vctx, free[1]["id"], broadcast=True).json()["broadcast"] is True
    assert change(vctx, free[2]["id"], broadcast=True).status_code == 409  # 4 already marked
    # Skipping a marked post frees its place; a skipped post cannot be marked.
    skipped = change(vctx, free[0]["id"], status="skipped").json()
    assert skipped["broadcast"] is False and skipped["state"] == "skipped"
    assert change(vctx, free[0]["id"], broadcast=True).status_code == 422
    assert change(vctx, free[2]["id"], broadcast=True).json()["broadcast"] is True
    # OA texts are masked like a video's; posts take no OA or video-only fields.
    masked = change(vctx, oa[0]["id"], key_message="Gọi 0912345678 nhé", topic="Mực cho chị Lan lan@x.vn").json()
    assert "0912345678" not in masked["key_message"] and "lan@x.vn" not in masked["topic"]
    assert change(vctx, oa[0]["id"], platforms=["tiktok"]).status_code == 422
    post = next(i for i in items if i["channel"] == "wordpress")
    assert change(vctx, post["id"], broadcast=True).status_code == 422
    assert vctx["client"].post("/org/content-plan", json={"month": content_plan.add_months(this_month(), 2)
                                                         .isoformat()[:7], "web_per_week": 1, "facebook_per_week": 0,
                                                         "oa_broadcasts": 1}).status_code == 422


def test_nc_159_03_app_reads_oa_posts_and_reports_figures(vctx):
    items = make_plan(vctx, oa=2, broadcasts=1, video=1)
    oa = [i for i in items if i["channel"] == "zalo_oa"]
    made = connect(vctx, scopes=VIDEO_APP)
    r = read(vctx, made["key"])
    assert r.status_code == 200, r.text
    got = r.json()["items"]
    assert r.json()["channel"] == "zalo_oa" and {i["id"] for i in got} == {i["id"] for i in oa}
    assert set(got[0]) == set(content_plan.OA_APP_KEYS) | {"taken_by_other_app"}
    assert sum(i["broadcast"] for i in got) == 1
    assert {i["id"] for i in read(vctx, made["key"], "video").json()["items"]} == {
        i["id"] for i in items if i["channel"] == "video"}
    first = oa[0]
    assert accept(vctx, made["key"], first["id"], "OA-1").json()["status"] == "accepted"
    assert accept(vctx, made["key"], uuid4(), "OA-2").status_code == 404
    month = this_month().isoformat()[:7]
    r = results(vctx, made["key"], [
        {"id": "OA-1", "kind": "zalo_oa", "title": "Bài OA mực 12A", "month": month,
         "metrics": {"oa_posts": 1, "oa_broadcasts": 1}},
        {"id": "OA-FOLLOWERS", "kind": "zalo_oa", "title": "Người quan tâm OA", "month": month,
         "metrics": {"oa_followers": 1250}}])
    assert r.status_code == 200, r.text
    plan = sign_in(vctx).get(f"/org/content-plan?month={next_month()}").json()["items"]
    shown = next(i for i in plan if i["id"] == first["id"])
    assert shown["state"] == "in_app" and shown["zalo_oa"] == {"app_name": "App marketing", "posts": 1,
                                                               "broadcasts": 1, "reported": True}
    assert shown["video"] is None and "script_brief" not in shown
    by = {k["key"]: k for k in sign_in(vctx).get(f"/org/goals/{month}").json()["kpis"]}
    assert (by["marketing.oa_posts"]["actual"], by["marketing.oa_broadcasts"]["actual"]) == (1, 1)
    assert by["marketing.oa_followers"]["actual"] == 1250 and by["marketing.oa_followers"]["projected"] is None


def test_nc_159_04_followers_absent_until_reported(vctx):
    made = connect(vctx, scopes=VIDEO_APP)
    month = this_month().isoformat()[:7]
    results(vctx, made["key"], [{"id": "C-1", "kind": "campaign", "title": "Chiến dịch", "month": month,
                                 "metrics": {"posts": 1}}])
    by = {k["key"]: k for k in sign_in(vctx).get(f"/org/goals/{month}").json()["kpis"]}
    assert by["marketing.oa_followers"]["actual"] is None and by["marketing.oa_posts"]["actual"] == 0


def test_nc_159_05_database_keeps_broadcast_on_oa_posts(vctx):
    items = make_plan(vctx, oa=1, web=1)
    post = next(i for i in items if i["channel"] == "wordpress")
    oa = next(i for i in items if i["channel"] == "zalo_oa")
    bad = [("UPDATE content_plan_items SET broadcast=true WHERE id=:v", {"v": post["id"]}),
           ("UPDATE content_plan_items SET platforms=ARRAY['tiktok'] WHERE id=:v", {"v": oa["id"]})]
    for sql, values in bad:
        with pytest.raises(DBAPIError), vctx["admin"].begin() as c:
            c.execute(text(sql), values)


def test_nc_159_06_kpi_catalog():
    keys = {k.key: k for k in kpis.CATALOG}
    assert {"marketing.oa_posts", "marketing.oa_broadcasts", "marketing.oa_followers"} <= set(keys)
    assert keys["marketing.oa_followers"].kind == "level"


def test_nc_159_07_downgrade_refuses_to_drop_oa_items(vctx):
    make_plan(vctx, oa=1)
    result = subprocess.run(["alembic", "downgrade", "084_reports_read"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    raised = [line for line in result.stderr.splitlines() if line.startswith("sqlalchemy.exc.")]
    assert result.returncode != 0
    assert raised == [("sqlalchemy.exc.ProgrammingError: (psycopg.errors.RaiseException) "
                      "Zalo OA plan items would be lost")]



def test_nc_159_08_marking_waits_for_the_broadcast_lock_before_locking_its_row(vctx):
    """Review #336 L1: a marking takes the organization's broadcast lock BEFORE it locks its own row, so two markings
    queue on that lock instead of each holding one row and waiting for the other's (deadlock, 500)."""
    import threading
    import time
    oa = [i for i in make_plan(vctx, oa=2, broadcasts=0) if i["channel"] == "zalo_oa"]
    done = []
    with vctx["admin"].connect() as holder:
        holder.execute(text("SELECT pg_advisory_lock(hashtextextended(:key, 0))"),
                       {"key": f"content-plan-broadcast:{vctx['a']}"})
        worker = threading.Thread(target=lambda: done.append(change(vctx, oa[0]["id"], broadcast=True).status_code))
        worker.start()
        time.sleep(1.5)
        assert done == []  # waiting on the lock, its row not yet taken
        with vctx["admin"].connect() as other:  # so the row is still free for anyone else
            other.execute(text("SET lock_timeout = '1s'"))
            other.execute(text("SELECT 1 FROM content_plan_items WHERE id=:id FOR UPDATE"), {"id": oa[0]["id"]})
            other.rollback()
        holder.execute(text("SELECT pg_advisory_unlock(hashtextextended(:key, 0))"),
                       {"key": f"content-plan-broadcast:{vctx['a']}"})
        holder.commit()
        worker.join(30)
    assert done == [200]
    # Other changes never wait on it.
    assert change(vctx, oa[1]["id"], topic="Bài OA khác").status_code == 200

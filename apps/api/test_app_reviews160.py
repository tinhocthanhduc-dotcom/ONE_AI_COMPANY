"""ONE-160: Google reviews sent by the marketing app, replies approved by the owner and posted by the app."""
import os
import subprocess
from datetime import UTC, datetime, timedelta

import app_reviews
import main
import pytest
import test_finance_agent as tf
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_auth import sign_in
from test_customer_care054 import capture, cctx  # noqa: F401  (fixture)
from test_google_reviews055 import REVIEWER, review_plan
from test_ledger import as_role

budget_context = tf.budget_context
context = tf.context
model_ctx = tf.model_ctx

LOCATION = "accounts/111/locations/222"
NOW = datetime.now(UTC)


@pytest.fixture
def vctx(cctx):  # noqa: F811
    for key in [k for k in main._buckets if k and str(k[0]) in ("app-reviews-ip", "app-replies-ip")]:
        main._buckets.pop(key, None)
    yield cctx
    with cctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("review_replies", "app_reviews", "connected_apps"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), cctx)


def connect(ctx, scopes=("reviews.write", "reviews.reply"), name="App Marketing"):
    main._buckets.clear()  # test only: many owner sign-ins
    r = sign_in(ctx).post("/org/apps", json={"name": name, "department": "marketing",
                                            "base_url": "https://marketing.example.invalid", "scopes": list(scopes)})
    assert r.status_code == 201, r.text
    return r.json()


def item(n, rating=5, days=1, comment="Dịch vụ tốt", **extra):
    return {"id": f"rev{n}", "location": LOCATION, "rating": rating, "comment": comment,
            "created_at": (NOW - timedelta(days=days)).isoformat()} | extra


def ext(ctx, key, path, body=None):
    client = ctx["client"]
    client.cookies.clear()
    return client.post(path, json=body, headers={"Authorization": f"Bearer {key}"})


def send(ctx, key, items):
    return ext(ctx, key, "/ext/v1/reviews", {"items": items})


def overview(ctx):
    main._buckets.clear()
    r = sign_in(ctx).get("/org/support")
    assert r.status_code == 200, r.text
    return r.json()


def app_review(ctx, ext_id="rev1"):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM app_reviews WHERE organization_id=:a AND ext_id=:x"),
                         {"a": ctx["a"], "x": ext_id}).mappings().first()


def approve(ctx, review_id, body="Cảm ơn anh/chị đã đánh giá.", role="owner"):
    main._buckets.clear()
    client = sign_in(ctx) if role == "owner" else as_role(ctx, role)
    return client.post(f"/org/support/reviews/{review_id}/reply", json={"body": body})


def test_nc_160_01_app_sends_reviews_masked_no_reviewer_upsert(vctx):
    app = connect(vctx)
    r = send(vctx, app["key"], [item(1, 2, comment="Gọi 0912345678 hoặc a@b.vn"), item(2, 5, replied=True,
                                replied_at=NOW.isoformat(), reply_state="APPROVED")])
    assert r.status_code == 200, r.text
    assert r.json()["created"] == 2 and r.json()["masked"] >= 2
    row = app_review(vctx)
    assert "0912345678" not in row["comment"] and "a@b.vn" not in row["comment"] and row["rating"] == 2
    data = overview(vctx)
    assert [(x["rating"], x["origin"]) for x in data["reviews"]] == [(2, "app")]
    assert data["review_metrics"]["total"] == 2 and data["review_metrics"]["unanswered"] == 1
    # Same id again: updated, not duplicated.
    assert send(vctx, app["key"], [item(1, 3, comment="Đã sửa")]).json()["updated"] == 1
    assert app_review(vctx)["rating"] == 3
    # The reviewer's name is refused (extra field), never stored.
    assert send(vctx, app["key"], [item(3) | {"reviewer": REVIEWER}]).status_code == 422
    with vctx["admin"].connect() as c:
        everything = str(c.execute(text("SELECT * FROM app_reviews WHERE organization_id=:a"), vctx).all())
    assert REVIEWER not in everything


@pytest.mark.parametrize("bad", [{"rating": 6}, {"rating": "5"}, {"id": "bad id!"}, {"location": "accounts/x"},
                                 {"created_at": "2026-12-01T00:00:00"}, {"comment": "x" * 4001}])
def test_nc_160_02_bad_items_refused(vctx, bad):
    app = connect(vctx)
    assert send(vctx, app["key"], [item(1) | bad]).status_code == 422
    assert send(vctx, app["key"], [item(1), item(1)]).status_code == 422  # duplicate id
    assert send(vctx, app["key"], [item(n) for n in range(app_reviews.MAX_ITEMS + 1)]).status_code == 422


def test_nc_160_03_scopes_and_other_tenant(vctx):
    reader = connect(vctx, scopes=("inquiries.read",), name="Khác")
    assert send(vctx, reader["key"], [item(1)]).status_code == 401
    assert send(vctx, "one_app_" + "x" * 43, [item(1)]).status_code == 401
    assert ext(vctx, reader["key"], "/ext/v1/review-replies/take").status_code == 401
    writer = connect(vctx, scopes=("reviews.write",))
    assert send(vctx, writer["key"], [item(1)]).status_code == 200
    assert ext(vctx, writer["key"], "/ext/v1/review-replies/take").status_code == 401
    # Without reviews.reply on the review's app the owner cannot approve a reply.
    assert approve(vctx, app_review(vctx)["id"]).status_code == 409
    with vctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM app_reviews WHERE organization_id=:b"), vctx) == 0


def test_nc_160_04_owner_approves_app_posts_exact_text(vctx):
    app = connect(vctx)
    send(vctx, app["key"], [item(1, 1, comment="Chậm")])
    rid = app_review(vctx)["id"]
    text_ = "  Dạ cửa hàng xin lỗi anh/chị, mời anh/chị gọi 028 1234 5678 để được hỗ trợ.  "
    r = approve(vctx, rid, text_)
    assert r.status_code == 200 and r.json()["status"] == "queued"
    assert overview(vctx)["reviews"][0]["reply"]["status"] == "queued"
    assert approve(vctx, rid).status_code == 409  # one live reply per review
    [taken] = ext(vctx, app["key"], "/ext/v1/review-replies/take").json()["items"]
    assert taken["review_id"] == "rev1" and taken["location"] == LOCATION and taken["text"] == text_.strip()
    assert ext(vctx, app["key"], "/ext/v1/review-replies/take").json()["items"] == []  # taken once
    r = ext(vctx, app["key"], f"/ext/v1/review-replies/{taken['id']}/result", {"result": "posted"})
    assert r.status_code == 200 and r.json() == {"status": "posted"}
    row = app_review(vctx)
    assert row["replied"] and row["reply_state"] == "PENDING"
    assert overview(vctx)["reviews"] == []
    # Same report again is fine, a different one is refused; the text cannot change.
    assert ext(vctx, app["key"], f"/ext/v1/review-replies/{taken['id']}/result", {"result": "posted"}).status_code == 200
    assert ext(vctx, app["key"], f"/ext/v1/review-replies/{taken['id']}/result", {"result": "failed"}).status_code == 409
    with pytest.raises(DBAPIError), vctx["admin"].begin() as c:
        c.execute(text("UPDATE review_replies SET body='khác' WHERE id=:id"), {"id": taken["id"]})


def test_nc_160_05_only_owner_approves(vctx):
    app = connect(vctx)
    send(vctx, app["key"], [item(1, 2)])
    rid = app_review(vctx)["id"]
    for role in ("admin", "operator", "viewer"):
        assert approve(vctx, rid, role=role).status_code == 403, role
    assert approve(vctx, rid, "").status_code == 422
    assert approve(vctx, rid, "x" * 4001).status_code == 422


def test_nc_160_06_failed_and_cancel_and_reclaim(vctx):
    app = connect(vctx)
    send(vctx, app["key"], [item(1, 2), item(2, 3)])
    r1, r2 = app_review(vctx, "rev1")["id"], app_review(vctx, "rev2")["id"]
    approve(vctx, r1)
    main._buckets.clear()
    assert sign_in(vctx).post(f"/org/support/reviews/{r1}/reply/cancel").json() == {"status": "cancelled"}
    assert ext(vctx, app["key"], "/ext/v1/review-replies/take").json()["items"] == []
    approve(vctx, r2)
    [taken] = ext(vctx, app["key"], "/ext/v1/review-replies/take").json()["items"]
    # Claimed: the owner cannot take it back yet; after CLAIM_AGAIN the app gets the same id again.
    main._buckets.clear()
    assert sign_in(vctx).post(f"/org/support/reviews/{r2}/reply/cancel").status_code == 409
    with vctx["admin"].begin() as c:
        c.execute(text("UPDATE review_replies SET claimed_at = now() - interval '20 minutes' WHERE id=:id"),
                  {"id": taken["id"]})
    assert [i["id"] for i in ext(vctx, app["key"], "/ext/v1/review-replies/take").json()["items"]] == [taken["id"]]
    r = ext(vctx, app["key"], f"/ext/v1/review-replies/{taken['id']}/result", {"result": "failed", "error": "quota"})
    assert r.json() == {"status": "failed"}
    reply = next(x for x in overview(vctx)["reviews"] if x["id"] == str(r2))["reply"]
    assert reply["status"] == "failed" and reply["error"] == "quota"
    assert approve(vctx, r2).status_code == 200  # the owner may approve again
    assert ext(vctx, app["key"], f"/ext/v1/review-replies/{taken['id']}/result",
               {"result": "failed", "error": "Bad Code"}).status_code == 422


def test_nc_160_07_other_app_cannot_report_and_daily_cap(vctx, monkeypatch):
    app = connect(vctx)
    other = connect(vctx, name="App khác")
    send(vctx, app["key"], [item(1, 2), item(2, 2)])
    approve(vctx, app_review(vctx)["id"])
    [taken] = ext(vctx, app["key"], "/ext/v1/review-replies/take").json()["items"]
    assert ext(vctx, other["key"], "/ext/v1/review-replies/take").json()["items"] == []
    assert ext(vctx, other["key"], f"/ext/v1/review-replies/{taken['id']}/result",
               {"result": "posted"}).status_code == 404
    monkeypatch.setattr(app_reviews, "PER_DAY", 1)
    assert approve(vctx, app_review(vctx, "rev2")["id"]).status_code == 429


def test_nc_160_08_agent_drafts_for_app_reviews_reach_the_page(vctx, monkeypatch):
    app = connect(vctx)
    send(vctx, app["key"], [item(1, 1, comment="Nhân viên thái độ kém")])
    models = capture(monkeypatch, review_plan())
    assert tf.run_worker(vctx)[1] is None
    assert '"rating": 1' in models[0].prompts[0] and "thái độ kém" not in models[0].prompts[0]
    [row] = overview(vctx)["reviews"]
    assert row["origin"] == "app" and row["draft"].startswith("Dạ cửa hàng xin lỗi") and row["reply"] is None


def test_nc_160_09_downgrade_refuses_to_drop_reviews(vctx):
    app = connect(vctx)
    send(vctx, app["key"], [item(1)])
    out = subprocess.run(["alembic", "downgrade", "085_content_plan_oa"], cwd=os.path.dirname(__file__), check=False,
                         capture_output=True, text=True)
    assert out.returncode != 0 and "would be lost" in out.stderr
    with vctx["admin"].connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == "099_platform_owner_password"


def test_nc_163_01_old_unanswered_review_listed_and_approvable(vctx):
    """ONE-163: 9 Google reviews older than 90 days had no reply and the page showed none. Unanswered reviews of any
    age are listed (and can be approved); the 90-day metrics do not count them."""
    app = connect(vctx)
    assert send(vctx, app["key"], [item(1, 4, days=400), item(2, 5, days=200, replied=True,
                                   replied_at=NOW.isoformat(), reply_state="APPROVED")]).status_code == 200
    data = overview(vctx)
    assert [(x["rating"], x["origin"]) for x in data["reviews"]] == [(4, "app")]
    assert data["review_metrics"]["total"] == 0
    assert approve(vctx, data["reviews"][0]["id"]).status_code == 200
    assert overview(vctx)["reviews"][0]["reply"]["status"] == "queued"

"""ONE-127: a department app sends the new inquiries of the channels it runs (synthetic data)."""
# ruff: noqa: F811
import json
import os
import subprocess
from datetime import UTC, datetime, timedelta

import app_inquiries
import inquiries
import main
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401
from test_inquiries098 import sales_staff

SCOPES = ["inquiries.write", "inquiries.read"]


@pytest.fixture
def apps(mctx):
    for key in [k for k in main._buckets if k and str(k[0]) == "app-inquiries-ip"]:
        main._buckets.pop(key, None)
    yield mctx
    with mctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("app_inquiries", "app_tasks", "connected_apps", "app_outbox", "collection_subjects", "case_events", "cases", "inquiries",
                      "staff_profiles"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), mctx)
        c.execute(text("""DELETE FROM audit_events WHERE organization_id IN (:a, :b)
          AND (action LIKE 'connected_app.%' OR action LIKE 'app_inquiries.%' OR action LIKE 'case.%'
               OR action LIKE 'inquiry.%' OR action LIKE 'inquiry_feed.%')"""), mctx)


def connect(ctx, scopes=SCOPES):
    body = {"name": "App marketing", "department": "marketing", "base_url": "https://marketing.example.invalid",
            "scopes": scopes}
    r = sign_in(ctx).post("/org/apps", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def send(ctx, key, items):
    client = ctx["client"]
    client.cookies.clear()  # an app never uses a signed-in session
    return client.post("/ext/v1/inquiries", json={"items": items}, headers={"Authorization": f"Bearer {key}"})


def ago(minutes):
    return (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat()


def item(n, minutes_ago=3, **values):
    return {"id": f"FB_BL:{n}", "source": "facebook", "detail": "Bình luận Facebook", "received_at": ago(minutes_ago),
            "need": f"Máy in 2900 giá bao nhiêu shop? {n}"} | values


def rows(ctx):
    with ctx["admin"].connect() as c:
        return c.execute(text("""SELECT i.*, k.step_key, k.step_due_at, k.assignee_id, k.status AS case_status
          FROM inquiries i LEFT JOIN cases k ON k.subject_ref = i.id::text AND k.process_key = 'inquiry'
          WHERE i.organization_id = :a ORDER BY i.received_at"""), ctx).mappings().all()


def test_nc_127_01_new_item_opens_inquiry_and_five_minute_case(apps):
    sales_staff(apps)
    key = connect(apps)["key"]
    before = datetime.now(UTC)
    r = send(apps, key, [item(1, minutes_ago=20, campaign_code="td 136x",
                              need="Giá máy in 2900? gọi 0912 345 678 nhé")])
    assert r.status_code == 200, r.text
    assert r.json() == {"created": 1, "replied": 0, "known": 0, "skipped": {}}
    [row] = rows(apps)
    assert row["source"] == "facebook" and row["source_detail"] == "Bình luận Facebook"
    assert row["name"] == "Khách Facebook" and row["phone"] is None and row["tax_code"] is None
    assert row["campaign_code"] == "TD136X" and row["stage"] == "new"
    assert "0912" not in row["need"] and "345 678" not in row["need"]
    assert row["ext_ref"].startswith("app:") and "FB_BL" not in row["ext_ref"]
    assert row["received_at"] < before - timedelta(minutes=19)  # the time the person asked
    assert row["step_key"] == "reply" and row["assignee_id"] == apps["viewer"]
    # The five minutes count from when ONE received it (working hours), not from the comment.
    assert row["step_due_at"] >= inquiries.reply_due(before) - timedelta(seconds=5)


def test_nc_127_02_sent_again_is_one_inquiry(apps):
    key = connect(apps)["key"]
    assert send(apps, key, [item(1), item(2)]).json()["created"] == 2
    assert send(apps, key, [item(1), item(2), item(3)]).json() == {"created": 1, "replied": 0, "known": 2,
                                                                   "skipped": {}}
    assert len(rows(apps)) == 3


def test_nc_127_03_answer_in_app_moves_to_replied(apps):
    key = connect(apps)["key"]
    send(apps, key, [item(1, minutes_ago=10)])
    r = send(apps, key, [item(1, minutes_ago=10, replied_at=ago(4))])
    assert r.json() == {"created": 0, "replied": 1, "known": 1, "skipped": {}}
    [row] = rows(apps)
    assert row["stage"] == "replied" and row["step_key"] == "follow"
    assert row["first_reply_at"] < datetime.now(UTC) - timedelta(minutes=3)
    # Again: nothing moves twice; a stage set by staff is never moved back.
    assert send(apps, key, [item(1, minutes_ago=10, replied_at=ago(1))]).json()["replied"] == 0
    # Already answered when first sent: opens and moves at once.
    assert send(apps, key, [item(2, minutes_ago=10, replied_at=ago(8))]).json() == {
        "created": 1, "replied": 1, "known": 0, "skipped": {}}


def test_nc_127_04_answer_before_question_is_ignored(apps):
    key = connect(apps)["key"]
    send(apps, key, [item(1, minutes_ago=10, replied_at=ago(30))])
    assert rows(apps)[0]["stage"] == "new"


def test_nc_127_05_website_old_future_and_bad_sources_skipped(apps):
    key = connect(apps)["key"]
    r = send(apps, key, [item(1, source="website"), item(2, source="new_business"), item(3, source="nope"),
                         item(4, minutes_ago=49 * 60),
                         item(5, received_at=(datetime.now(UTC) + timedelta(hours=1)).isoformat())])
    assert r.status_code == 200, r.text
    assert r.json() == {"created": 0, "replied": 0, "known": 0, "skipped": {"source": 3, "old": 1, "future": 1},
                        "website": []}
    assert rows(apps) == []


def test_nc_127_06_hourly_cap_per_app(apps, monkeypatch):
    monkeypatch.setattr(app_inquiries, "MAX_PER_HOUR", 2)
    key = connect(apps)["key"]
    assert send(apps, key, [item(n) for n in range(3)]).json() == {
        "created": 2, "replied": 0, "known": 0, "skipped": {"hourly_cap": 1}}
    assert send(apps, key, [item(n) for n in range(3)]).json() == {
        "created": 0, "replied": 0, "known": 2, "skipped": {"hourly_cap": 1}}


def test_nc_127_07_key_needs_scope_and_is_checked_before_body(apps):
    key = connect(apps, scopes=["inquiries.read", "tasks.write"])["key"]
    assert send(apps, key, [item(1)]).status_code == 401
    client = apps["client"]
    client.cookies.clear()
    bad = client.post("/ext/v1/inquiries", content=b"{not json", headers={"Authorization": "Bearer one_app_" + "x" * 43})
    assert bad.status_code == 401
    assert client.post("/ext/v1/inquiries", json={"items": []}).status_code == 401
    # A signed-in owner session is not an app key.
    assert sign_in(apps).post("/ext/v1/inquiries", json={"items": [item(1)]}).status_code == 401
    assert rows(apps) == []


@pytest.mark.parametrize("bad", [{"id": "bad id"}, {"received_at": "2026-12-12T10:00:00"}, {"extra": 1},
                                 {"need": "x" * 2001}, {"replied_at": "hôm qua"}])
def test_nc_127_08_bad_items_refused(apps, bad):
    key = connect(apps)["key"]
    assert send(apps, key, [item(1) | bad]).status_code == 422
    assert send(apps, key, [item(1), item(1)]).status_code == 422  # same id twice
    assert send(apps, key, [item(n) for n in range(101)]).status_code == 422
    assert rows(apps) == []


def test_nc_127_09_revoked_app_refused_and_other_org_isolated(apps):
    made = connect(apps)
    send(apps, made["key"], [item(1)])
    assert sign_in(apps).post(f"/org/apps/{made['id']}/revoke").status_code == 200
    assert send(apps, made["key"], [item(2)]).status_code == 401
    from tenant import TenantContext, tenant_transaction
    with tenant_transaction(main.engine(), TenantContext(apps["b"])) as c:
        assert c.scalar(text("SELECT count(*) FROM app_inquiries")) == 0
    with tenant_transaction(main.engine(), TenantContext(apps["a"])) as c:
        assert c.scalar(text("SELECT count(*) FROM app_inquiries")) == 1
        with pytest.raises(DBAPIError), c.begin_nested():
            c.execute(text("DELETE FROM app_inquiries"))


def test_nc_127_10_feed_returns_them_and_audit_has_no_text(apps):
    key = connect(apps)["key"]
    send(apps, key, [item(1, campaign_code="TD136X", need="Chị Lan hỏi giá máy in")])
    client = apps["client"]
    client.cookies.clear()
    feed = client.get("/feeds/inquiries", headers={"Authorization": f"Bearer {key}"}).json()["inquiries"]
    assert [(f["source"], f["campaign_code"], f["stage"]) for f in feed] == [("facebook", "TD136X", "new")]
    with apps["admin"].connect() as c:
        metas = c.execute(text("""SELECT metadata FROM audit_events WHERE organization_id=:a
          AND action IN ('inquiry.create', 'app_inquiries.sync')"""), apps).scalars().all()
    assert len(metas) == 2 and all("Lan" not in json.dumps(m) and "FB_BL" not in json.dumps(m) for m in metas)


def test_nc_127_11_scope_offered_and_downgrade_refuses_to_drop(apps):
    assert "inquiries.write" in sign_in(apps).get("/org/apps").json()["scopes"]
    key = connect(apps)["key"]
    send(apps, key, [item(1)])
    result = subprocess.run(["alembic", "downgrade", "073_messenger_inquiries"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    raised = [line for line in result.stderr.splitlines() if line.startswith("sqlalchemy.exc.")]
    assert result.returncode != 0
    message = "app inquiries or scopes would be lost"
    assert raised == [f"sqlalchemy.exc.ProgrammingError: (psycopg.errors.RaiseException) {message}"]
    with apps["admin"].connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == "136_more_process_switches"

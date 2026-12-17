"""ONE-114: connected department apps and the work items they report as Việc (synthetic data)."""
# ruff: noqa: F811
import os
import subprocess
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import connected_apps
import main
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401


@pytest.fixture
def apps(mctx):
    for key in [k for k in main._buckets if k and str(k[0]) in ("app-tasks-ip", "inquiry-feed-ip")]:
        main._buckets.pop(key, None)
    yield mctx
    with mctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("app_tasks", "connected_apps", "app_outbox", "collection_subjects", "case_events", "cases", "staff_profiles"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), mctx)
        c.execute(text("""DELETE FROM audit_events WHERE organization_id IN (:a, :b)
          AND (action LIKE 'connected_app.%' OR action LIKE 'app_tasks.%' OR action LIKE 'case.%'
               OR action LIKE 'inquiry_feed.%')"""), mctx)


def connect(ctx, **values):
    body = {"name": "App marketing", "department": "marketing", "base_url": "https://marketing.example.invalid/",
            "scopes": ["tasks.write", "inquiries.read"]} | values
    r = sign_in(ctx).post("/org/apps", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def push(ctx, key, items):
    client = ctx["client"]
    client.cookies.clear()  # an app never uses a signed-in session
    return client.post("/ext/v1/tasks/sync", json={"items": items}, headers={"Authorization": f"Bearer {key}"})


def item(n, **values):
    return {"id": f"BAI:{n}", "kind": "BAI", "title": f"Duyệt bài {n}", "path": f"/khach-hang/1/bai/{n}"} | values


def task_cases(ctx):
    with ctx["admin"].connect() as c:
        return c.execute(text("""SELECT c.title, c.status, c.outcome_code, c.assignee_id, c.department, c.step_due_at,
            t.ext_id, t.status AS task_status FROM app_tasks t JOIN cases c ON c.id = t.case_id
          WHERE t.organization_id = :a ORDER BY t.ext_id, t.first_seen_at"""), ctx).mappings().all()


def test_nc_114_01_owner_connects_key_shown_once_hash_kept(apps):
    made = connect(apps)
    assert connected_apps.KEY_RE.fullmatch(made["key"])
    listed = sign_in(apps).get("/org/apps").json()["apps"]
    assert len(listed) == 1 and "key" not in listed[0] and "key_hash" not in listed[0]
    assert listed[0]["key_hint"] == made["key"][-4:] and listed[0]["base_url"] == "https://marketing.example.invalid"
    with apps["admin"].connect() as c:
        stored = c.scalar(text("SELECT key_hash FROM connected_apps WHERE id=:id"), {"id": made["id"]})
    assert stored == connected_apps.key_hash(made["key"]) and made["key"] not in stored


def test_nc_114_02_only_owner_manages_apps(apps):
    client = sign_in(apps, "viewer")
    assert client.get("/org/apps").status_code == 403
    assert client.post("/org/apps", json={"name": "x", "department": "marketing", "base_url": "https://a.invalid",
                                          "scopes": ["tasks.write"]}).status_code == 403


@pytest.mark.parametrize("bad", [{"base_url": "ftp://a.invalid"}, {"base_url": "https://a.invalid/x"},
                                 {"base_url": "javascript:alert(1)"}, {"scopes": []}, {"scopes": ["admin"]},
                                 {"department": "nope"}, {"name": " "}])
def test_nc_114_03_bad_app_refused(apps, bad):
    body = {"name": "App", "department": "marketing", "base_url": "https://a.invalid", "scopes": ["tasks.write"]}
    assert sign_in(apps).post("/org/apps", json=body | bad).status_code == 422


def test_nc_114_04_sync_opens_assigns_and_closes(apps):
    key = connect(apps)["key"]
    due = (datetime.now(UTC) + timedelta(hours=3)).isoformat()
    r = push(apps, key, [item(1, due_at=due), item(2, owner_needed=True, kind="KE_HOACH", title="Kế hoạch TD136X")])
    assert r.status_code == 200, r.text
    assert r.json() == {"opened": 2, "kept": 0, "closed": 0, "open": 2}
    rows = task_cases(apps)
    assert [(x["ext_id"], x["status"]) for x in rows] == [("BAI:1", "open"), ("BAI:2", "open")]
    assert rows[0]["title"] == "App marketing: Duyệt bài 1" and rows[0]["department"] == "marketing"
    assert abs((rows[0]["step_due_at"] - datetime.fromisoformat(due)).total_seconds()) < 1
    assert rows[1]["assignee_id"] == apps["owner"]  # the owner decides plans and budgets
    # Same list again: nothing new. Item 1 gone: handled in the app, its Việc closes.
    assert push(apps, key, [item(1, due_at=due), item(2, owner_needed=True)]).json()["kept"] == 2
    assert push(apps, key, [item(2, owner_needed=True)]).json() == {"opened": 0, "kept": 1, "closed": 1, "open": 1}
    rows = task_cases(apps)
    assert (rows[0]["status"], rows[0]["outcome_code"], rows[0]["task_status"]) == ("done", "handled_in_app", "closed")
    # Listed again later: a new Việc (the app has new work under the same id).
    assert push(apps, key, [item(1), item(2, owner_needed=True)]).json()["opened"] == 1
    assert [x["status"] for x in task_cases(apps) if x["ext_id"] == "BAI:1"] == ["done", "open"]


def test_nc_114_05_department_staff_gets_the_work(apps):
    with apps["admin"].begin() as c:
        c.execute(text("""INSERT INTO staff_profiles(id, organization_id, user_id, department, capacity, updated_by)
          VALUES (:id, :a, :owner, 'marketing', 10, :owner)"""), apps | {"id": uuid4()})
    key = connect(apps)["key"]
    push(apps, key, [item(1)])
    assert task_cases(apps)[0]["assignee_id"] == apps["owner"]


def test_nc_114_06_key_checks(apps):
    made = connect(apps, scopes=["inquiries.read"])
    assert push(apps, made["key"], [item(1)]).status_code == 401  # no tasks.write scope
    assert push(apps, "one_app_" + "x" * 43, [item(1)]).status_code == 401
    assert push(apps, "short", [item(1)]).status_code == 401
    apps["client"].cookies.clear()
    assert apps["client"].post("/ext/v1/tasks/sync", json={"items": []}).status_code == 401
    # The key is checked before the body: an unknown caller learns nothing from validation errors.
    assert apps["client"].post("/ext/v1/tasks/sync", json={"bad": 1}).status_code == 401


@pytest.mark.parametrize("bad", [{"path": "//evil.invalid/x"}, {"path": "https://evil.invalid"}, {"path": "x"},
                                 {"path": "/a\\b"}, {"path": "/a b"}, {"id": "-x"}, {"id": "a" * 81},
                                 {"kind": "1x"}, {"title": " "}, {"due_at": "2026-12-12T10:00:00"},
                                 {"department": "nope"}, {"extra": 1}])
def test_nc_114_07_bad_items_refused_nothing_written(apps, bad):
    key = connect(apps)["key"]
    assert push(apps, key, [item(1), item(2) | bad]).status_code == 422
    assert task_cases(apps) == []


def test_nc_114_08_duplicates_and_size_refused(apps):
    key = connect(apps)["key"]
    assert push(apps, key, [item(1), item(1)]).status_code == 422
    assert push(apps, key, [item(n) for n in range(connected_apps.MAX_ITEMS + 1)]).status_code == 422
    assert task_cases(apps) == []


def test_nc_114_09_staff_and_admin_cannot_close_in_one(apps):
    key = connect(apps)["key"]
    push(apps, key, [item(2, owner_needed=True)])
    with apps["admin"].connect() as c:
        case_id = c.scalar(text("SELECT case_id FROM app_tasks WHERE organization_id=:a"), apps)
    client = sign_in(apps)
    assert client.post(f"/org/cases/{case_id}/advance", json={"to_step": "done"}).status_code == 409
    assert client.post(f"/org/my/cases/{case_id}/done", json={}).status_code == 409
    got = client.get(f"/org/cases/{case_id}").json()["case"]
    assert got["form"] == "app" and got["app_link"] == "https://marketing.example.invalid/khach-hang/1/bai/2"


def test_nc_114_10_cancelled_case_not_reopened_until_dropped(apps):
    key = connect(apps)["key"]
    push(apps, key, [item(1)])
    with apps["admin"].connect() as c:
        case_id = c.scalar(text("SELECT case_id FROM app_tasks WHERE organization_id=:a"), apps)
    assert sign_in(apps).post(f"/org/cases/{case_id}/cancel", json={"note": "không cần"}).status_code == 200
    assert push(apps, key, [item(1)]).json() == {"opened": 0, "kept": 1, "closed": 0, "open": 1}
    assert push(apps, key, []).json()["closed"] == 1
    assert [x["status"] for x in task_cases(apps)] == ["cancelled"]


def test_nc_114_11_revoke_is_final_and_cancels_open_work(apps):
    made = connect(apps)
    push(apps, made["key"], [item(1), item(2)])
    client = sign_in(apps)
    assert client.post(f"/org/apps/{made['id']}/revoke").status_code == 200
    assert client.post(f"/org/apps/{made['id']}/revoke").status_code == 404
    assert push(apps, made["key"], [item(1)]).status_code == 401
    assert {(x["status"], x["task_status"]) for x in task_cases(apps)} == {("cancelled", "closed")}
    with pytest.raises(DBAPIError), apps["admin"].begin() as c:
        c.execute(text("UPDATE connected_apps SET status='active', revoked_at=NULL, version=version+1 WHERE id=:id"),
                  {"id": made["id"]})


def test_nc_114_12_other_organization_isolated(apps):
    key = connect(apps)["key"]
    push(apps, key, [item(1)])
    with main.engine().begin() as c:
        c.execute(text("SELECT set_config('app.organization_id', :b, true)"), {"b": str(apps["b"])})
        assert c.scalar(text("SELECT count(*) FROM app_tasks")) == 0
        assert c.scalar(text("SELECT count(*) FROM connected_apps")) == 0


def test_nc_114_13_titles_masked_no_customer_text_kept(apps):
    key = connect(apps)["key"]
    push(apps, key, [item(1, title="Gọi lại 0912345678 về mực")])
    title = task_cases(apps)[0]["title"]
    assert "0912345678" not in title
    with apps["admin"].connect() as c:
        cols = set(c.execute(text("SELECT * FROM app_tasks LIMIT 0")).keys())
    assert "title" not in cols


def test_nc_114_14_app_key_reads_inquiry_feed(apps, monkeypatch):
    monkeypatch.delenv("INQUIRY_FEED_ORG_ID", raising=False)
    monkeypatch.delenv("INQUIRY_FEED_KEY", raising=False)
    made = connect(apps, scopes=["inquiries.read"])
    client = apps["client"]
    client.cookies.clear()
    r = client.get("/feeds/inquiries", headers={"Authorization": f"Bearer {made['key']}"})
    assert r.status_code == 200 and r.json()["inquiries"] == []
    only_tasks = connect(apps, scopes=["tasks.write"], name="Khác")
    client.cookies.clear()
    assert client.get("/feeds/inquiries", headers={"Authorization": f"Bearer {only_tasks['key']}"}).status_code == 401
    # Without an app key and without the environment key the feed stays off.
    assert client.get("/feeds/inquiries", headers={"Authorization": "Bearer " + "f" * 40}).status_code == 404


def test_nc_114_15_db_refuses_bad_rows(apps):
    made = connect(apps)
    with pytest.raises(DBAPIError), apps["admin"].begin() as c:
        c.execute(text("""INSERT INTO connected_apps(id, organization_id, name, department, base_url, key_hash, key_hint,
            scopes, created_by) VALUES (:id, :a, 'x', 'marketing', 'https://a.invalid', :h, 'abcd', ARRAY['root'], :owner)"""),
                  {"id": uuid4(), "a": apps["a"], "h": "0" * 64, "owner": apps["owner"]})
    push(apps, made["key"], [item(1)])
    with pytest.raises(DBAPIError), apps["admin"].begin() as c:
        c.execute(text("UPDATE app_tasks SET path='//evil.invalid', version=version+1 WHERE organization_id=:a"), apps)
    push(apps, made["key"], [])
    with pytest.raises(DBAPIError), apps["admin"].begin() as c:
        c.execute(text("UPDATE app_tasks SET status='open', closed_at=NULL, version=version+1 WHERE organization_id=:a"),
                  apps)


def test_nc_114_16_downgrade_refuses_to_drop_apps(apps):
    connect(apps)
    result = subprocess.run(["alembic", "downgrade", "063_inquiry_campaign_code"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    raised = [line for line in result.stderr.splitlines() if line.startswith("sqlalchemy.exc.")]
    assert result.returncode != 0
    assert raised == ["sqlalchemy.exc.ProgrammingError: (psycopg.errors.RaiseException) connected apps would be lost"]
    with apps["admin"].connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == "099_platform_owner_password"


def test_nc_114_17_audit_has_counts_only(apps):
    key = connect(apps)["key"]
    push(apps, key, [item(1, title="Bình luận của chị Lan")])
    with apps["admin"].connect() as c:
        meta = c.execute(text("SELECT metadata FROM audit_events WHERE organization_id=:a AND action='app_tasks.sync'"),
                         apps).scalars().all()
    assert meta == [{"opened": 1, "kept": 0, "closed": 0, "open": 1}]


def test_nc_115_01_one_app_never_closes_another_apps_work(apps):
    first = connect(apps)["key"]
    second = connect(apps, name="App kho", department="operations")["key"]
    push(apps, first, [item(1)])
    push(apps, second, [item(1)])  # same item id in another app: its own Việc
    assert push(apps, second, []).json() == {"opened": 0, "kept": 0, "closed": 1, "open": 0}
    with apps["admin"].connect() as c:
        rows = c.execute(text("""SELECT a.name, c.status FROM app_tasks t JOIN connected_apps a ON a.id = t.app_id
          JOIN cases c ON c.id = t.case_id WHERE t.organization_id = :a ORDER BY a.name"""), apps).all()
    assert [tuple(r) for r in rows] == [("App kho", "done"), ("App marketing", "open")]


def test_nc_115_02_bad_key_with_broken_body_is_401(apps):
    key = connect(apps)["key"]
    client = apps["client"]
    client.cookies.clear()
    bad = {"Authorization": "Bearer " + "one_app_" + "x" * 43, "content-type": "application/json"}
    assert client.post("/ext/v1/tasks/sync", content=b"{not json", headers=bad).status_code == 401
    assert client.post("/ext/v1/tasks/sync", content=b"{not json",
                       headers=bad | {"Authorization": f"Bearer {key}"}).status_code == 422


def test_nc_115_03_incomplete_list_closes_nothing(apps):
    key = connect(apps)["key"]
    push(apps, key, [item(1), item(2)])
    client = apps["client"]
    client.cookies.clear()
    r = client.post("/ext/v1/tasks/sync", json={"items": [item(2)], "complete": False},
                    headers={"Authorization": f"Bearer {key}"})
    assert r.json() == {"opened": 0, "kept": 1, "closed": 0, "open": 2}
    assert [x["status"] for x in task_cases(apps)] == ["open", "open"]
    assert push(apps, key, [item(2)]).json()["closed"] == 1  # a complete list closes it

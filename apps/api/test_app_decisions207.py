"""ONE-207 (ADR-0009 chỗ 7): the owner approves an app's waiting item on ONE; the app takes it and reports back."""
# ruff: noqa: F811
import os
import subprocess

import pytest
from sqlalchemy import text
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401
from test_connected_apps114 import apps, connect, item, push  # noqa: F401


@pytest.fixture
def dctx(apps):
    yield apps
    with apps["admin"].begin() as c:
        c.execute(text("DELETE FROM app_task_decisions WHERE organization_id IN (:a, :b)"), apps)
        c.execute(text("DELETE FROM audit_events WHERE organization_id IN (:a, :b) AND action LIKE 'app_task.%'"), apps)


def case_of(ctx, ext):
    with ctx["admin"].connect() as c:
        return str(c.scalar(text("SELECT case_id FROM app_tasks WHERE organization_id=:a AND ext_id=:x AND status='open'"),
                            {"a": ctx["a"], "x": ext}))


def ext(ctx, key, path, body=None):
    ctx["client"].cookies.clear()
    return ctx["client"].post(path, json=body or {}, headers={"Authorization": f"Bearer {key}"})


def test_nc_207_01_owner_approves_app_takes_and_reports(dctx):
    made = connect(dctx)
    assert push(dctx, made["key"], [item(1, actions=["approve"]), item(2)]).status_code == 200
    one, two = case_of(dctx, "BAI:1"), case_of(dctx, "BAI:2")
    owner = sign_in(dctx)
    detail = owner.get(f"/org/cases/{one}").json()
    assert detail["app_task"] == {"actions": ["approve"], "decision": None}
    assert owner.post(f"/org/cases/{two}/app-decision", json={"action": "approve"}).status_code == 409  # app does not allow
    r = owner.post(f"/org/cases/{one}/app-decision", json={"action": "approve"})
    assert r.status_code == 200 and r.json()["status"] == "pending"
    assert sign_in(dctx).post(f"/org/cases/{one}/app-decision", json={"action": "approve"}).status_code == 409  # one open
    assert sign_in(dctx, "viewer").post(f"/org/cases/{one}/app-decision", json={"action": "approve"}).status_code == 403  # owner only
    taken = ext(dctx, made["key"], "/ext/v1/task-decisions/take").json()["items"]
    assert [(t["item_id"], t["kind"], t["action"]) for t in taken] == [("BAI:1", "BAI", "approve")]
    assert ext(dctx, made["key"], "/ext/v1/task-decisions/take").json()["items"] == []  # taken: not offered again
    path = f"/ext/v1/task-decisions/{taken[0]['id']}/result"
    assert ext(dctx, made["key"], path, {"ok": False}).status_code == 422  # a failure needs a code
    assert ext(dctx, made["key"], path, {"ok": True}).json()["status"] == "done"
    assert ext(dctx, made["key"], path, {"ok": True}).status_code == 409
    detail = sign_in(dctx).get(f"/org/cases/{one}").json()
    assert detail["app_task"]["decision"]["status"] == "done"
    assert any("App đã làm theo duyệt trên ONE" in (e["note"] or "") for e in detail["events"])
    assert any("Chủ duyệt trên ONE" in (e["note"] or "") for e in detail["events"])


def test_nc_207_02_failure_retake_and_item_gone(dctx):
    made = connect(dctx)
    other = connect(dctx, name="App khác")
    assert push(dctx, made["key"], [item(1, actions=["approve"]), item(2, actions=["approve"])]).status_code == 200
    one, two = case_of(dctx, "BAI:1"), case_of(dctx, "BAI:2")
    owner = sign_in(dctx)
    assert owner.post(f"/org/cases/{one}/app-decision", json={"action": "approve"}).status_code == 200
    taken = ext(dctx, made["key"], "/ext/v1/task-decisions/take").json()["items"]
    assert ext(dctx, other["key"], "/ext/v1/task-decisions/take").json()["items"] == []
    assert ext(dctx, other["key"], f"/ext/v1/task-decisions/{taken[0]['id']}/result", {"ok": True}).status_code == 404
    # Not reported for 30 minutes: offered again.
    with dctx["admin"].begin() as c:
        c.execute(text("UPDATE app_task_decisions SET taken_at = taken_at - interval '31 minutes' WHERE id=:i"),
                  {"i": taken[0]["id"]})
    again = ext(dctx, made["key"], "/ext/v1/task-decisions/take").json()["items"]
    assert [t["id"] for t in again] == [taken[0]["id"]]
    r = ext(dctx, made["key"], f"/ext/v1/task-decisions/{taken[0]['id']}/result", {"ok": False, "error": "low_seo"})
    assert r.json()["status"] == "failed"
    detail = sign_in(dctx).get(f"/org/cases/{one}").json()
    assert detail["app_task"]["decision"]["error"] == "low_seo"
    assert any("điểm SEO thấp" in (e["note"] or "") for e in detail["events"])
    assert sign_in(dctx).post(f"/org/cases/{one}/app-decision", json={"action": "approve"}).status_code == 200  # again
    # The second item's decision is moot once the app no longer lists it.
    assert sign_in(dctx).post(f"/org/cases/{two}/app-decision", json={"action": "approve"}).status_code == 200
    assert push(dctx, made["key"], [item(1, actions=["approve"])]).status_code == 200
    with dctx["admin"].connect() as c:
        gone = c.execute(text("""SELECT d.status, d.error FROM app_task_decisions d JOIN app_tasks t ON t.id = d.task_id
          WHERE t.ext_id = 'BAI:2' AND d.organization_id = :a"""), dctx).all()
    assert gone == [("failed", "item_gone")]
    assert sign_in(dctx).post(f"/org/cases/{two}/app-decision", json={"action": "approve"}).status_code == 409  # closed


def test_nc_207_03_bad_actions_refused(dctx):
    made = connect(dctx)
    assert push(dctx, made["key"], [item(1, actions=["delete"])]).status_code == 422
    assert push(dctx, made["key"], [item(1, actions="approve")]).status_code == 422
    assert push(dctx, made["key"], [item(1, actions=["approve"])]).status_code == 200
    assert sign_in(dctx).post(f"/org/cases/{case_of(dctx, 'BAI:1')}/app-decision", json={"action": "x"}).status_code == 422
    # The app stops allowing it: the button goes.
    assert push(dctx, made["key"], [item(1)]).status_code == 200
    assert sign_in(dctx).get(f"/org/cases/{case_of(dctx, 'BAI:1')}").json()["app_task"]["actions"] == []


def test_nc_207_05_expires_after_24h_and_lost_result_counts_done(dctx):
    made = connect(dctx)
    assert push(dctx, made["key"], [item(1, actions=["approve"]), item(2, actions=["approve"])]).status_code == 200
    one, two = case_of(dctx, "BAI:1"), case_of(dctx, "BAI:2")
    assert sign_in(dctx).post(f"/org/cases/{one}/app-decision", json={"action": "approve"}).status_code == 200
    # The app was down for more than a day: the old press is not carried out, the owner sees why.
    with dctx["admin"].begin() as c:
        c.execute(text("UPDATE app_task_decisions SET created_at = created_at - interval '25 hours' WHERE organization_id=:a"),
                  dctx)
    assert ext(dctx, made["key"], "/ext/v1/task-decisions/take").json()["items"] == []
    detail = sign_in(dctx).get(f"/org/cases/{one}").json()
    assert (detail["app_task"]["decision"]["status"], detail["app_task"]["decision"]["error"]) == ("failed", "expired")
    assert any("hết hạn" in (e["note"] or "") for e in detail["events"])
    # A decision the app took whose result never came back: the item leaves the list, so it is counted done.
    assert sign_in(dctx).post(f"/org/cases/{two}/app-decision", json={"action": "approve"}).status_code == 200
    assert len(ext(dctx, made["key"], "/ext/v1/task-decisions/take").json()["items"]) == 1
    assert push(dctx, made["key"], [item(1, actions=["approve"])]).status_code == 200
    with dctx["admin"].connect() as c:
        got = c.execute(text("""SELECT d.status, d.error FROM app_task_decisions d JOIN app_tasks t ON t.id = d.task_id
          WHERE t.ext_id = 'BAI:2' AND d.organization_id = :a"""), dctx).all()
    assert got == [("done", None)]


def test_nc_207_06_app_gone_quiet_owner_can_press_again(dctx):
    made = connect(dctx)
    assert push(dctx, made["key"], [item(1, actions=["approve"])]).status_code == 200
    one = case_of(dctx, "BAI:1")
    assert sign_in(dctx).post(f"/org/cases/{one}/app-decision", json={"action": "approve"}).status_code == 200
    with dctx["admin"].begin() as c:
        c.execute(text("UPDATE app_task_decisions SET created_at = created_at - interval '25 hours' WHERE organization_id=:a"),
                  dctx)
    # The app never called ONE again: the page shows it expired and the owner can press again.
    decision = sign_in(dctx).get(f"/org/cases/{one}").json()["app_task"]["decision"]
    assert (decision["status"], decision["error"]) == ("failed", "expired")
    assert sign_in(dctx).post(f"/org/cases/{one}/app-decision", json={"action": "approve"}).status_code == 200
    with dctx["admin"].connect() as c:
        got = c.execute(text("SELECT status, error FROM app_task_decisions WHERE organization_id=:a ORDER BY created_at"),
                        dctx).all()
    assert got == [("failed", "expired"), ("pending", None)]


def test_nc_207_04_downgrade_refuses_with_decisions(dctx):
    made = connect(dctx)
    assert push(dctx, made["key"], [item(1, actions=["approve"])]).status_code == 200
    assert sign_in(dctx).post(f"/org/cases/{case_of(dctx, 'BAI:1')}/app-decision", json={"action": "approve"}).status_code == 200
    result = subprocess.run(["alembic", "downgrade", "118_app_notes"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    assert result.returncode != 0 and "would be lost" in result.stderr
    with dctx["admin"].connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == "136_more_process_switches"

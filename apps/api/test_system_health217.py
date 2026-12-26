"""ONE-217: system health. The worker's beat and failed steps, refused/failed/late sources and silent apps show on
"Hôm nay", on the health page and in the morning brief."""
# ruff: noqa: F811
import inspect
import logging
import os
import re
from uuid import uuid4

import briefing
import pytest
import system_health
import worker
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError
from test_auth import context, sign_in  # noqa: F401  (fixture)

FRESH, OLD = "now() - interval '1 minute'", "now() - interval '5 hours'"


@pytest.fixture
def hctx(context):
    def wipe():
        with context["admin"].begin() as c:
            c.execute(text("DELETE FROM service_health"))
            c.execute(text("SET LOCAL session_replication_role = replica"))
            for table in ("sync_runs", "data_sources", "connected_apps", "daily_briefs"):
                c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), context)
    wipe()
    context["app_engine"] = create_engine(os.environ["DATABASE_URL"])
    yield context
    context["app_engine"].dispose()
    wipe()


def beat(ctx, step="loop", *, ok=None, failed=None, failures=0):
    with ctx["admin"].begin() as c:
        c.execute(text(f"""INSERT INTO service_health(service, step, last_ok_at, last_failed_at, failures)
          VALUES ('worker', :step, {ok or 'NULL'}, {failed or 'NULL'}, :n)"""), {"step": step, "n": failures})


def source(ctx, org, name, *, status="active", kind="fake", synced=FRESH, last_run=None, minutes=60):
    sid = uuid4()
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text(f"""INSERT INTO data_sources(id, organization_id, kind, entity, name, mapping, schedule_minutes, status,
            verify_code, verified_at, last_synced_at, created_by)
          VALUES (:id, :org, :kind, 'products', :name, '{{}}', :m, :st, :code, now(), {synced}, :owner)"""),
                  {"id": sid, "org": org, "kind": kind, "name": name, "m": minutes, "st": status,
                   "code": "ONE-" + uuid4().hex, "owner": ctx["owner"]})
        if last_run:
            c.execute(text("""INSERT INTO sync_runs(id, organization_id, source_id, trigger, status, error_code, created_at)
              VALUES (:a, :org, :s, 'schedule', 'succeeded', NULL, now() - interval '2 hours'),
                     (:b, :org, :s, 'schedule', 'failed', :err, now() - interval '1 hour')"""),
                      {"a": uuid4(), "b": uuid4(), "org": org, "s": sid, "err": last_run})
    return sid


def app(ctx, org, name, used):
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text(f"""INSERT INTO connected_apps(id, organization_id, name, department, base_url, key_hash, key_hint,
            scopes, created_by, created_at, last_used_at)
          VALUES (:id, :org, :name, 'marketing', 'https://app.example.invalid', :h, 'abcd', ARRAY['tasks.write'], :owner,
            now() - interval '9 hours', {used})"""),
                  {"id": uuid4(), "org": org, "name": name, "h": uuid4().hex + uuid4().hex, "owner": ctx["owner"]})


def health(client):
    r = client.get("/org/health")
    assert r.status_code == 200, r.text
    return r.json()


def keys(body):
    return [p["key"] for p in body["problems"]]


def test_nc_217_01_step_names_are_fixed_texts_without_arguments():
    org = uuid4()
    assert system_health.step_name("schedule pass failed for organization %s") == "schedule pass failed"
    assert system_health.step_name("outbound e-mail disabled: %s") == "outbound e-mail disabled"
    assert system_health.step_name("worker polling failed") == "worker polling failed"
    assert system_health.step_name("loop") == "other" and system_health.step_name("%s") == "other"
    assert system_health.step_name("9 lives") == "other" and len(system_health.step_name("a" * 200)) == 80
    recorder = system_health.Recorder()
    log = logging.getLogger("one.worker.test217")
    log.addHandler(recorder)
    try:
        log.error("schedule pass failed for organization %s", org)
        log.error("schedule pass failed for organization %s", uuid4())
        log.warning("not an error")
    finally:
        log.removeHandler(recorder)
    taken = recorder.take()
    assert sorted(taken.values()) == [1, 1] and taken[("schedule pass failed", org)] == 1 and recorder.take() == {}


def test_nc_217_02_beat_writes_once_a_minute_and_keeps_failures_when_the_write_fails(hctx):
    clock = [100.0]
    recorder = system_health.Recorder()
    beat_ = system_health.Beat(hctx["app_engine"], recorder, every=60, clock=lambda: clock[0])
    recorder.emit(logging.LogRecord("one.worker", logging.ERROR, "", 0, "brief discovery failed", None, None))
    assert beat_.tick() is True and beat_.tick() is False  # the second call is inside the minute
    with hctx["admin"].connect() as c:
        rows = {r[0]: r for r in c.execute(text("""SELECT step, last_ok_at IS NOT NULL, last_failed_at IS NOT NULL, failures
          FROM service_health WHERE service = 'worker'"""))}
    assert rows == {"loop": ("loop", True, False, 0), "brief discovery failed": ("brief discovery failed", False, True, 1)}
    clock[0] += 61
    recorder.emit(logging.LogRecord("one.worker", logging.ERROR, "", 0, "brief discovery failed", None, None))
    assert beat_.tick() is True
    with hctx["admin"].connect() as c:
        assert c.scalar(text("SELECT failures FROM service_health WHERE step = 'brief discovery failed'")) == 2

    class Broken:
        def begin(self):
            raise RuntimeError("database away")

    lost = system_health.Beat(Broken(), recorder, every=60, clock=lambda: clock[0])
    recorder.emit(logging.LogRecord("one.worker", logging.ERROR, "", 0, "worker polling failed", None, None))
    assert lost.tick() is False  # the worker goes on; nothing raised
    assert recorder.take() == {("worker polling failed", None): 1}  # kept for the next beat


def test_nc_217_08_an_organizations_failure_is_read_only_by_that_organization(hctx):
    recorder = system_health.Recorder()
    record = lambda msg, *args: recorder.emit(logging.LogRecord("one.worker", logging.ERROR, "", 0, msg, args, None))
    record("schedule pass failed for organization %s", hctx["b"])
    record("collection pass failed for organization %s", hctx["a"])
    record("case pass failed for organization %s", uuid4())  # purged meanwhile: dropped, the others are kept
    record("brief discovery failed")
    assert system_health.Beat(hctx["app_engine"], recorder).tick() is True and recorder.take() == {}
    with hctx["admin"].connect() as c:
        rows = set(c.execute(text("SELECT step, organization_id FROM service_health WHERE last_failed_at IS NOT NULL")).all())
    assert rows == {("schedule pass failed", hctx["b"]), ("collection pass failed", hctx["a"]), ("brief discovery failed", None)}
    assert {s["step"] for s in health(sign_in(hctx))["steps"]} == {"collection pass failed", "brief discovery failed"}
    with hctx["app_engine"].begin() as c:  # and no organization at all: the service's own rows only
        assert set(c.execute(text("SELECT step FROM service_health")).scalars()) == {"loop", "brief discovery failed"}
        c.execute(text("SELECT set_config('app.organization_id', :a, true)"), {"a": str(hctx["a"])})
        with pytest.raises(ProgrammingError):
            c.execute(text("INSERT INTO service_health(service, step, organization_id) VALUES ('worker', 'x', :b)"), hctx)


def test_nc_217_09_every_loop_error_of_the_worker_has_a_vietnamese_title():
    loop = inspect.getsource(worker.main).split("while True:", 1)[1]
    steps = {system_health.step_name(m) for m in re.findall(r'LOGGER\.error\("([^"]+)"', loop)}
    assert len(steps) > 30 and "other" not in steps
    assert [s for s in sorted(steps) if system_health.step_title(s) == s] == []


def test_nc_221_01_steps_only_one_runs_for_itself_are_not_shown_to_customers():
    loop = inspect.getsource(worker.main)
    for step in ("billing pass failed", "new customer fee pass failed", "lead case pass failed", "platform notice failed"):
        assert f'LOGGER.error("{step} for organization %s", house)' in loop


def test_nc_217_03_worker_loop_records_and_beats():
    source_ = inspect.getsource(worker.main)
    assert "LOGGER.addHandler(recorder)" in source_ and source_.rstrip().endswith("time.sleep(interval)")
    assert "beat.tick()\n        time.sleep(interval)" in source_
    # The health logger is not the worker's: a failed beat must not be counted as a worker step.
    assert system_health.LOGGER.name != worker.LOGGER.name
    assert not system_health.LOGGER.name.startswith(worker.LOGGER.name + ".")


def test_nc_217_04_worker_silent_and_failing_steps(hctx):
    client = sign_in(hctx)
    body = health(client)  # no beat at all: the worker never ran since the upgrade
    assert body["ok"] is False and keys(body) == ["worker_silent"] and body["worker"] == {"alive": False, "last_beat_at": None}
    beat(hctx, ok=FRESH)
    beat(hctx, "schedule pass failed", failed="now() - interval '10 minutes'", failures=7)
    beat(hctx, "brief discovery failed", failed=OLD, failures=3)  # outside the two-hour window
    body = health(client)
    assert body["worker"]["alive"] is True and keys(body) == ["worker_step"]
    assert [(s["step"], s["failures"]) for s in body["steps"]] == [("schedule pass failed", 7)]
    assert body["steps"][0]["title"] == "lịch chạy agent" and "ở phần lịch chạy agent" in body["problems"][0]["text"]
    with hctx["admin"].begin() as c:
        c.execute(text("UPDATE service_health SET last_ok_at = now() - interval '11 minutes' WHERE step = 'loop'"))
        c.execute(text("DELETE FROM service_health WHERE step <> 'loop'"))
    body = health(client)
    assert keys(body) == ["worker_silent"] and "từ " in body["problems"][0]["text"]


def test_nc_217_05_sources_and_apps_of_this_organization_only(hctx):
    a, b = hctx["a"], hctx["b"]
    beat(hctx, ok=FRESH)
    client = sign_in(hctx)
    source(hctx, a, "Đơn hàng tốt")
    source(hctx, a, "File tải tay", kind="xlsx_upload", synced=OLD)  # uploads are never late
    source(hctx, a, "Đang tạm dừng", status="paused", synced=OLD)
    app(hctx, a, "App vừa gọi", FRESH)
    assert health(client) | {"checked_at": None} == {
        "ok": True, "checked_at": None, "timezone": "Asia/Ho_Chi_Minh", "problems": [], "steps": [], "sources": [],
        "source_counts": {"key_rejected": 0, "failed": 0, "late": 0},
        "worker": health(client)["worker"], "apps": health(client)["apps"]}
    source(hctx, a, "Khách bị từ chối khóa", synced=OLD, last_run="provider_auth_failed")
    source(hctx, a, "Kho hỏng", status="failed")
    source(hctx, a, "Công nợ chậm", synced=OLD, last_run="provider_unavailable")
    source(hctx, a, "Chưa đồng bộ lần nào", synced="NULL")
    source(hctx, b, "Của tổ chức khác", synced=OLD, last_run="provider_auth_failed")
    app(hctx, a, "App Marketing", OLD)
    app(hctx, a, "App chưa từng gọi", "NULL")
    app(hctx, b, "App tổ chức khác", OLD)
    app(hctx, a, "App đã ngắt", OLD)
    with hctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE connected_apps SET status = 'revoked', revoked_at = now() WHERE name = 'App đã ngắt'"))
    body = health(client)
    assert body["source_counts"] == {"key_rejected": 1, "failed": 1, "late": 2}
    assert {(s["name"], s["state"]) for s in body["sources"]} == {
        ("Khách bị từ chối khóa", "key_rejected"), ("Kho hỏng", "failed"), ("Công nợ chậm", "late"),
        ("Chưa đồng bộ lần nào", "late")}
    assert keys(body) == ["sources_key_rejected", "sources_failed", "sources_late", "app_silent", "app_silent"]
    texts = " | ".join(p["text"] for p in body["problems"])
    assert "«App Marketing»" in texts and "«App chưa từng gọi» chưa gọi về ONE lần nào" in texts
    assert "tổ chức khác" not in str(body) and "Khách bị từ chối khóa" not in texts  # names only in the page list
    assert {(x["name"], x["silent"]) for x in body["apps"]} == {
        ("App vừa gọi", False), ("App Marketing", True), ("App chưa từng gọi", True)}
    assert sign_in(hctx, "viewer").get("/org/health").status_code == 403


def test_nc_217_06_home_page_and_morning_brief_carry_the_first_lines(hctx):
    a = hctx["a"]
    client = sign_in(hctx)
    beat(hctx, ok=FRESH)
    assert client.get("/org/command-center").json()["health"] == {"total": 0, "lines": []}
    for name in ("s1", "s2"):
        source(hctx, a, name, synced=OLD, last_run="provider_auth_failed")
    source(hctx, a, "s3", status="failed")
    source(hctx, a, "s4", synced=OLD)
    app(hctx, a, "App Marketing", OLD)
    summary = client.get("/org/command-center").json()["health"]
    assert summary["total"] == 4 and len(summary["lines"]) == 3 and summary["lines"][0].startswith("Khóa kết nối bị từ chối ở 2 nguồn")
    r = client.get("/org/briefs/live/morning")
    assert r.status_code == 200, r.text
    document = r.json()["brief"]
    assert document["health"] == summary
    lines = briefing.zalo_text(document | {"day": "2026-12-26"}).split("\n")
    assert lines[1].startswith("⚠️ Khóa kết nối bị từ chối ở 2 nguồn") and lines[4] == "⚠️ +1 vấn đề hệ thống nữa"
    # A brief stored before this change, or a healthy one, adds nothing.
    assert system_health.zalo_lines(None) == [] and system_health.zalo_lines({"total": 0, "lines": []}) == []
    assert "⚠️" not in briefing.zalo_text({k: v for k, v in document.items() if k != "health"} | {"day": "2026-12-26"})


def test_nc_217_07_app_role_cannot_delete_or_rename_health_rows(hctx):
    beat(hctx, ok=FRESH)
    for statement in ("DELETE FROM service_health", "UPDATE service_health SET step = 'x'",
                      "INSERT INTO service_health(service, step) VALUES ('sync', 'loop')",
                      "INSERT INTO service_health(service, step) VALUES ('worker', 'Tên Khách')"):
        with pytest.raises(Exception) as caught, hctx["app_engine"].begin() as c:
            c.execute(text(statement))
        assert isinstance(caught.value, ProgrammingError) or "violates check constraint" in str(caught.value)

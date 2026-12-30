"""ONE-244: a worker step that failed says what kind of error it was and where in ONE's code, never the error's text."""
# ruff: noqa: F811
import logging
import os
import subprocess

import pytest
import system_health
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_system_health217 import hctx, health  # noqa: F401  (fixture)

SECRET = "Khách Nguyễn Văn A 0900000001 password=hunter2"


def failing_step(log, message, *args, error=TypeError):
    try:
        raise error(SECRET)
    except Exception:  # noqa: BLE001
        log.error(message, *args)


def causes(ctx):
    with ctx["admin"].connect() as c:
        return {(r.step, r.organization_id): r.last_cause for r in c.execute(text(
            "SELECT step, organization_id, last_cause FROM service_health WHERE step <> 'loop'"))}


def test_nc_244_01_cause_is_kind_and_place_never_the_text(hctx):
    try:
        raise ValueError(SECRET)
    except ValueError as error:
        why = system_health.cause(error)
    assert why.startswith("ValueError test_health_cause244.py:") and why.endswith(" test_nc_244_01_cause_is_kind_and_place_never_the_text")
    assert "0900000001" not in why and "hunter2" not in why and "Nguy" not in why and len(why) <= system_health.MAX_CAUSE
    # A database error: its SQLSTATE and ONE's frame, not the library's and not the statement or its parameters.
    with pytest.raises(IntegrityError) as caught, hctx["admin"].begin() as c:
        c.execute(text("INSERT INTO service_health(service, step, failures) VALUES ('worker', :s, -1)"), {"s": "secret step"})
    why = system_health.cause(caught.value)
    assert why.startswith("IntegrityError 23514 test_health_cause244.py:") and "secret" not in why and "INSERT" not in why
    assert system_health.cause(RuntimeError("no traceback")) == "RuntimeError"
    odd = type("Lỗi lạ; DROP", (Exception,), {})
    assert system_health.cause(odd()) == "L?i l? DROP"


def test_nc_244_02_a_failed_step_keeps_its_cause_through_the_beat_and_the_page_reads_it(hctx, caplog):
    recorder, log = system_health.Recorder(), logging.getLogger("one.worker.test244")
    log.addHandler(recorder)
    try:
        with caplog.at_level(logging.WARNING, logger="one.health"):
            failing_step(log, "zns follow-up failed for organization %s", hctx["a"])
            failing_step(log, "brief discovery failed", error=KeyError)
            log.error("schedule discovery failed")  # logged outside an except: counted, no cause
    finally:
        log.removeHandler(recorder)
    said = [r.getMessage() for r in caplog.records if r.name == "one.health"]
    assert len(said) == 2 and said[0].startswith(  # review #504 L2: the line names the organization the pass failed for
        f"cause of 'zns follow-up failed' for organization {hctx['a']}: TypeError test_health_cause244.py:")
    assert said[1].startswith("cause of 'brief discovery failed': KeyError ")
    assert all("hunter2" not in line and "0900000001" not in line for line in said)
    assert system_health.Beat(hctx["app_engine"], recorder).tick() is True
    assert recorder.take() == {} and recorder.take_causes() == {}
    got = causes(hctx)
    assert got[("zns follow-up failed", hctx["a"])].startswith("TypeError test_health_cause244.py:")
    assert got[("zns follow-up failed", hctx["a"])].endswith(" failing_step")
    assert got[("brief discovery failed", None)].startswith("KeyError ") and got[("schedule discovery failed", None)] is None
    steps = {s["step"]: s["cause"] for s in health(sign_in(hctx))["steps"]}
    assert steps == {"zns follow-up failed": got[("zns follow-up failed", hctx["a"])],
                     "brief discovery failed": got[("brief discovery failed", None)], "schedule discovery failed": None}


def test_nc_244_03_a_failure_without_a_cause_keeps_the_last_known_one_and_a_lost_beat_keeps_both(hctx):
    recorder, log = system_health.Recorder(), logging.getLogger("one.worker.test244")
    log.addHandler(recorder)
    try:
        failing_step(log, "brief discovery failed")
        assert system_health.Beat(hctx["app_engine"], recorder).tick() is True
        first = causes(hctx)[("brief discovery failed", None)]
        log.error("brief discovery failed")
        assert system_health.Beat(hctx["app_engine"], recorder).tick() is True
        with hctx["admin"].connect() as c:
            assert c.execute(text("SELECT failures, last_cause FROM service_health WHERE step = 'brief discovery failed'"
                                  )).one() == (2, first)

        class Broken:
            def begin(self):
                raise RuntimeError("database away")

        failing_step(log, "brief discovery failed", error=KeyError)
        assert system_health.Beat(Broken(), recorder).tick() is False
        failing_step(log, "brief discovery failed", error=OSError)  # newer than what the lost beat gives back
        assert system_health.Beat(hctx["app_engine"], recorder).tick() is True
        assert causes(hctx)[("brief discovery failed", None)].startswith("OSError ")
    finally:
        log.removeHandler(recorder)


def test_nc_244_04_the_app_role_writes_a_cause_only_in_its_shape(hctx):
    with hctx["app_engine"].begin() as c:
        c.execute(text("INSERT INTO service_health(service, step, failures, last_cause) VALUES ('worker', 'x', 1, 'A b.py:1 f')"))
        c.execute(text("UPDATE service_health SET last_cause = 'B c.py:2 <lambda>' WHERE step = 'x'"))
    for bad in ("", "x" * 121, "Khách A", "a\nb", "a;b"):
        with pytest.raises(DBAPIError), hctx["app_engine"].begin() as c:
            c.execute(text("UPDATE service_health SET last_cause = :v WHERE step = 'x'"), {"v": bad})


def test_nc_244_05_downgrade_drops_only_the_column_and_upgrade_brings_it_back(hctx):
    with hctx["admin"].begin() as c:
        c.execute(text("INSERT INTO service_health(service, step, failures, last_cause) VALUES ('worker', 'x', 3, 'A b.py:1 f')"))
    for command, target in (("downgrade", "136_more_process_switches"), ("upgrade", "head")):
        done = subprocess.run(["alembic", command, target], cwd=os.path.dirname(__file__), capture_output=True, text=True,
                              check=False)
        assert done.returncode == 0, done.stderr[-400:]
    with hctx["admin"].connect() as c:
        assert c.execute(text("SELECT failures, last_cause FROM service_health WHERE step = 'x'")).one() == (3, None)
        assert c.scalar(text("SELECT has_column_privilege('one_app', 'service_health', 'last_cause', 'UPDATE')"))


def a_function_whose_name_is_far_too_long_to_fit_into_the_cause_column_of_the_health_table_together_with_the_file_and_line():
    raise LookupError(SECRET)


def test_nc_244_06_a_long_cause_is_cut_and_a_lost_beat_keeps_the_cause_it_had(hctx):
    """Review #504 L1: without the cut the beat's write fails on the column's length; a beat that could not be written
    gives the cause back, and only a newer cause replaces it."""
    recorder, log = system_health.Recorder(), logging.getLogger("one.worker.test244")
    log.addHandler(recorder)
    try:
        try:
            a_function_whose_name_is_far_too_long_to_fit_into_the_cause_column_of_the_health_table_together_with_the_file_and_line()
        except LookupError as error:
            long = system_health.cause(error)
            log.error("brief discovery failed")
        assert len(long) == system_health.MAX_CAUSE and long.startswith("LookupError test_health_cause244.py:")

        class Broken:
            def begin(self):
                raise RuntimeError("database away")

        assert system_health.Beat(Broken(), recorder).tick() is False
        assert system_health.Beat(hctx["app_engine"], recorder).tick() is True  # no new failure: the kept cause is written
        assert causes(hctx)[("brief discovery failed", None)] == long
    finally:
        log.removeHandler(recorder)
    key = ("brief discovery failed", None)
    recorder.give_back({key: 1}, {key: "Old a.py:1 f"})
    recorder.give_back({key: 1}, {key: "Older b.py:2 g"})  # what is already there is newer than what comes back
    assert recorder.take() == {key: 2} and recorder.take_causes() == {key: "Old a.py:1 f"}

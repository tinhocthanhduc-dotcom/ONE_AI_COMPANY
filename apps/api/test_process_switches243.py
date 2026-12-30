"""ONE-243 (DATA-CONTRACT §164): every pass that opens cases by itself asks the organization's own switch."""
import os
import re
import subprocess
from pathlib import Path

import process_switches
import pytest
import repair_p4
import restock_p7
import sales_push
import worker
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_ledger import as_role
from test_start231 import scalar, sctx  # noqa: F401  (fixture)
from test_sync import sync_engine, yctx  # noqa: F401  (fixtures)

NEW = ("sales_push", "restock", "repair", "auto_plan", "day_plan")
SWITCHES = "SELECT count(*) FROM audit_events WHERE organization_id=:a AND action='process.switch'"


def test_nc_243_01_every_new_switch_is_off_for_a_business_without_a_row(sctx):  # noqa: F811
    assert set(process_switches.KEYS) == {"collect", "repurchase", "review_ask", *NEW}
    assert (process_switches.SALES_PUSH, process_switches.REPAIR, restock_p7.PROCESS_KEY) == ("sales_push", "repair", "restock")
    with tenant_transaction(engine(), TenantContext(sctx["a"])) as c:
        assert not any(process_switches.on(c, key) for key in process_switches.KEYS)
    assert not any(process_switches.on_for(engine(), sctx["a"], key) for key in NEW)


def test_nc_243_02_the_worker_asks_each_switch_before_it_opens_or_plans():
    source = Path(worker.__file__).read_text(encoding="utf-8")
    for key, call in (("restock_p7.PROCESS_KEY", "restock_p7.open_due"), ("process_switches.REPAIR", "repair_p4.open_due"),
                      ("process_switches.SALES_PUSH", "sales_push.open_due")):
        assert len(re.findall(rf"if process_switches\.on\(conn, {re.escape(key)}\):\n\s+{re.escape(call)}\(conn, org\)", source)) == 1
        assert source.count(f"{call}(") == 1  # no second, unasked call
    for key, calls in (("AUTO_PLAN", ("month_plan.run", "month_plan.run_week", "month_plan.run_topup")),
                       ("DAY_PLAN", ("daily_plan.run_evening", "daily_plan.apply"))):
        for call in calls:
            asked = rf"if process_switches\.on_for\(engine, org, process_switches\.{key}\):\n\s+{re.escape(call)}\(engine, org\)"
            assert len(re.findall(asked, source)) == 1 and source.count(f"{call}(engine") == 1
    # Off stops new work only (review #502 M1, L1): what is already open still closes by itself.
    assert re.search(r"sales_push\.open_due\(conn, org\)\n\s+else:\n\s+sales_push\.close_idle\(conn, org\)", source)
    assert re.search(r"daily_plan\.run_evening\(engine, org\)\n\s+else:\n\s+daily_plan\.close_finished\(engine, org\)", source)
    # What only tidies up stays on for everybody: plans nobody answered run out, late posts still get their case.
    assert "action_plans.expire(engine, org)" in source and "plan_daily.run_late(engine, org)" in source


def test_nc_243_03_the_owner_turns_each_one_on_and_off_and_it_is_audited(sctx):  # noqa: F811
    before = scalar(sctx, SWITCHES)
    for role in ("admin", "operator", "viewer"):
        assert as_role(sctx, role).post("/org/start/processes", json={"key": "day_plan", "enabled": True}).status_code == 403
    owner = sign_in(sctx)
    for key in NEW:
        assert owner.post("/org/start/processes", json={"key": key, "enabled": True}).json() == {"key": key, "enabled": True}
        assert process_switches.on_for(engine(), sctx["a"], key) and not process_switches.on_for(engine(), sctx["b"], key)
    assert owner.post("/org/start/processes", json={"key": "day_plan", "enabled": False}).status_code == 200
    assert owner.post("/org/start/processes", json={"key": "week_plan", "enabled": True}).status_code == 422
    assert not process_switches.on_for(engine(), sctx["a"], "day_plan") and scalar(sctx, SWITCHES) == before + len(NEW) + 1


def test_nc_243_04_the_page_counts_what_can_be_tried_and_says_none_for_plans(sctx):  # noqa: F811
    body = {p["key"]: p for p in sctx["client"].get("/org/start").json()["processes"]}
    assert list(body) == list(process_switches.KEYS)
    assert all(body[k] == {"key": k, "enabled": False, "would_open": 0} for k in ("sales_push", "restock", "repair"))
    assert all(body[k] == {"key": k, "enabled": False, "would_open": None} for k in ("auto_plan", "day_plan"))
    assert sctx["client"].post("/org/start/processes", json={"key": "restock", "enabled": True}).status_code == 200
    assert sctx["client"].get("/org/start").json()["processes"][4] == {"key": "restock", "enabled": True, "would_open": None}


def test_nc_243_05_a_trial_adds_up_both_kinds_of_case_and_leaves_nothing(sctx, monkeypatch):  # noqa: F811
    def both(conn, org):
        conn.execute(text("""INSERT INTO process_switches(organization_id, process_key, enabled)
          VALUES (:org, 'repair', true)"""), {"org": org})
        return {"winback": 2, "upsell": 1}

    monkeypatch.setitem(process_switches.OPEN, "sales_push", both)
    with tenant_transaction(engine(), TenantContext(sctx["a"])) as c:
        assert process_switches.would_open(c, sctx["a"], "sales_push") == 3
        assert process_switches.would_open(c, sctx["a"], "day_plan") is None
        assert not process_switches.on(c, "repair")
    assert sales_push.open_due is not both and repair_p4.open_due.__module__ == "repair_p4"


@pytest.mark.parametrize("key", ["sales_push", "day_plan"])
def test_nc_243_06_downgrade_refuses_while_a_new_switch_is_off(sctx, key):  # noqa: F811
    assert sctx["client"].post("/org/start/processes", json={"key": key, "enabled": True}).status_code == 200
    assert sctx["client"].post("/org/start/processes", json={"key": key, "enabled": False}).status_code == 200
    result = subprocess.run(["alembic", "downgrade", "135_app_two_way"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    assert result.returncode != 0 and "processes switched off would start again" in result.stderr
    assert scalar(sctx, "SELECT count(*) FROM process_switches WHERE organization_id=:a AND process_key=:k", k=key) == 1


def test_nc_243_09_the_migration_switches_every_business_it_finds_on(sctx):  # noqa: F811
    """Review #502 L2: a business that was running before 136 keeps everything it had."""
    pairs = "SELECT organization_id::text || ':' || process_key FROM process_switches"
    with sctx["admin"].connect() as c:
        before = set(c.execute(text(pairs)).scalars())
    try:
        for target in ("135_app_two_way", "head"):
            done = subprocess.run(["alembic", "downgrade" if target != "head" else "upgrade", target],
                                  cwd=os.path.dirname(__file__), capture_output=True, text=True, check=False)
            assert done.returncode == 0, done.stderr[-400:]
        for org in (sctx["a"], sctx["b"]):
            assert scalar(sctx, "SELECT array_agg(process_key ORDER BY process_key) FROM process_switches "
                                "WHERE organization_id=:o AND enabled", o=org) == sorted(NEW)
            assert all(process_switches.on_for(engine(), org, key) for key in NEW)
        assert not process_switches.on_for(engine(), sctx["a"], "collect")  # the three older ones are not touched
    finally:
        with sctx["admin"].begin() as c:
            c.execute(text("DELETE FROM process_switches WHERE NOT (organization_id::text || ':' || process_key = ANY(:keep))"),
                      {"keep": sorted(before)})


def test_nc_243_10_the_plans_page_is_told_when_one_no_longer_plans(sctx):  # noqa: F811
    """Review #502 L3: the page must not promise a month plan that is switched off."""
    assert sctx["client"].get("/org/action-plans").json()["auto_plan"] is False
    assert sctx["client"].post("/org/start/processes", json={"key": "auto_plan", "enabled": True}).status_code == 200
    body = sctx["client"].get("/org/action-plans").json()
    assert body["auto_plan"] is True and body["pending"] == []


def test_nc_245_01_the_start_page_is_told_which_viec_nobody_has(sctx):  # noqa: F811
    """ONE-245: a business of one person opens Việc that nobody takes; step 3 of the page must say so."""
    assert sctx["client"].get("/org/start").json()["unassigned"] == []
    with sctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for org, department, status, who in ((sctx["a"], "sales", "open", None), (sctx["a"], "sales", "open", None),
                                             (sctx["a"], "finance", "open", None), (sctx["a"], "finance", "done", None),
                                             (sctx["a"], "sales", "open", sctx["owner"]), (sctx["b"], "sales", "open", None),
                                             (sctx["a"], "service", "open", None)):
            c.execute(text("""INSERT INTO cases(id, organization_id, process_key, process_version, title, step_key,
                step_started_at, department, status, closed_at, created_by, assignee_type, assignee_id)
              VALUES (gen_random_uuid(), :org, 'manual', 1, 'Việc thử', 'do', now(), :d, :st,
                CASE WHEN :st = 'done' THEN now() END, :o,
                CASE WHEN CAST(:who AS uuid) IS NULL THEN NULL ELSE 'user' END, CAST(:who AS uuid))"""),
                      {"org": org, "d": department, "st": status, "o": sctx["owner"], "who": who and str(who)})
    try:
        assert sctx["client"].get("/org/start").json()["unassigned"] == [
            {"department": "finance", "department_name": "Tài chính", "count": 1, "ai": "off"},
            {"department": "sales", "department_name": "Bán hàng", "count": 2, "ai": "off"},
            {"department": "service", "department_name": "Dịch vụ kỹ thuật", "count": 1, "ai": "none"}]
        # ONE-247 (review #506 L1): a department already handed to AI is not advised to switch it on again.
        with sctx["admin"].begin() as c:
            c.execute(text("SET LOCAL session_replication_role = replica"))
            c.execute(text("INSERT INTO agent_departments(organization_id, department, enabled_by) VALUES (:a, 'sales', :owner), "
                           "(:b, 'finance', :owner)"), sctx)  # the other business's switch does not count here
        assert [u["ai"] for u in sctx["client"].get("/org/start").json()["unassigned"]] == ["off", "on", "none"]
    finally:
        with sctx["admin"].begin() as c:
            c.execute(text("SET LOCAL session_replication_role = replica"))
            c.execute(text("DELETE FROM cases WHERE organization_id IN (:a, :b) AND title = 'Việc thử'"), sctx)
            c.execute(text("DELETE FROM agent_departments WHERE organization_id IN (:a, :b)"), sctx)

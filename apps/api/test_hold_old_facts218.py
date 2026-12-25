"""ONE-218: a reminder does not go on figures that are known to have stopped or changed, at the send, when the app
takes the message, and in a self-running rule."""
# ruff: noqa: F811
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import agent_staff
import pytest
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_agent_staff139 import actx, enable, open_due, seed  # noqa: F401  (fixture)
from test_app_outbox153 import app_get, connect, octx, ready, zalo  # noqa: F401  (fixture)
from test_app_outbox195 import many
from test_auth import context  # noqa: F401  (fixture)
from test_autonomy149 import active_rule, auto, autonomy_pass, sends  # noqa: F401  (fixture)
from test_biz_metrics import mctx  # noqa: F401  (fixture)
from test_money_cards210 import collect, sql

SOURCE = "(SELECT source_id FROM biz_receivables WHERE id=:d)"


@pytest.fixture
def runs_wiped(context):
    yield
    with context["admin"].begin() as c:
        c.execute(text("DELETE FROM sync_runs WHERE organization_id IN (:a, :b)"), context)


def finished(ctx, debt, status, error=None, minutes_ago=5):
    sql(ctx, f"""INSERT INTO sync_runs(id, organization_id, source_id, trigger, status, error_code, created_at)
      VALUES (:id, :a, {SOURCE}, 'schedule', :st, :err, now() - make_interval(mins => :m))""",
        id=uuid4(), a=ctx["a"], d=debt, st=status, err=error, m=minutes_ago)


def outbox(ctx):
    with ctx["admin"].connect() as c:
        return [tuple(r) for r in c.execute(text("SELECT status FROM app_outbox WHERE organization_id=:a ORDER BY queued_at"), ctx)]


def notes(ctx, case_id):
    with ctx["admin"].connect() as c:
        return list(c.scalars(text("SELECT note FROM case_events WHERE case_id=:c AND kind='note' AND actor_type='system'"),
                              {"c": case_id}))


def test_nc_218_01_a_refused_key_or_failed_source_holds_at_once(octx, runs_wiped):
    connect(octx)
    debt, _row, d = ready(octx)
    sql(octx, f"UPDATE data_sources SET last_synced_at=:t WHERE id={SOURCE}", t=datetime.now(UTC) - timedelta(hours=1), d=debt)
    finished(octx, debt, "failed", "provider_unavailable", 50)  # the app was away once: the hour-old figures still count
    assert collect(octx)["stale"] is False
    finished(octx, debt, "failed", "provider_auth_failed", 40)
    finished(octx, debt, "queued", None, 1)  # the next try waits: the refusal still stands
    assert collect(octx)["stale"] is True
    assert many(octx, [d["id"]]).json() == {"queued": 0, "skipped": {"old_data": 1}}
    assert zalo(octx, d["id"]).status_code == 409
    finished(octx, debt, "succeeded", None, 0)  # the key was changed
    assert collect(octx)["stale"] is False
    sql(octx, f"UPDATE data_sources SET status='failed' WHERE id={SOURCE}", d=debt)
    assert collect(octx)["stale"] is True
    assert many(octx, [d["id"]]).json() == {"queued": 0, "skipped": {"old_data": 1}}
    sql(octx, f"UPDATE data_sources SET status='active' WHERE id={SOURCE}", d=debt)
    assert many(octx, [d["id"]]).json() == {"queued": 1, "skipped": {}}


def test_nc_218_02_paid_while_waiting_for_the_app_goes_back_to_the_owner(octx):
    app = connect(octx)
    debt, row, d = ready(octx)
    assert many(octx, [d["id"]]).json()["queued"] == 1
    sql(octx, "UPDATE biz_receivables SET paid_minor=700000 WHERE id=:d", d=debt)
    assert app_get(octx, app["key"]).json()["items"] == []
    assert outbox(octx) == [("cancelled",)]
    [note] = [n for n in notes(octx, row["id"]) if n.startswith("Tin chưa gửi")]
    assert "số nợ đã đổi" in note
    c = collect(octx)  # with the owner again, shown as changed
    assert (c["ready"], c["changed"], c["with_app"]) == (0, 1, 0)
    assert app_get(octx, app["key"]).json()["items"] == []
    assert len([n for n in notes(octx, row["id"]) if n.startswith("Tin chưa gửi")]) == 1  # said once


def test_nc_218_03_source_stopped_while_waiting_and_a_message_already_taken(octx, runs_wiped):
    app = connect(octx)
    debt, row, d = ready(octx)
    assert many(octx, [d["id"]]).json()["queued"] == 1
    finished(octx, debt, "failed", "provider_auth_failed", 1)
    assert app_get(octx, app["key"]).json()["items"] == []
    assert outbox(octx) == [("cancelled",)] and any("số liệu nguồn đã dừng" in n for n in notes(octx, row["id"]))
    finished(octx, debt, "succeeded", None, 0)
    assert many(octx, [d["id"]]).json()["queued"] == 1
    assert len(app_get(octx, app["key"]).json()["items"]) == 1
    # Handed out already: it may be with the customer, so it is not taken back whatever the figures say now.
    sql(octx, "UPDATE app_outbox SET claimed_at = now() - interval '20 minutes' WHERE status='claimed' AND organization_id=:a", a=octx["a"])
    sql(octx, "UPDATE biz_receivables SET paid_minor=700000 WHERE id=:d", d=debt)
    assert len(app_get(octx, app["key"]).json()["items"]) == 1
    assert outbox(octx) == [("cancelled",), ("claimed",)]


def test_nc_218_04_a_self_running_rule_skips_old_figures(auto):
    seed(auto)
    open_due(auto)
    enable(auto["client"])
    active_rule(auto)
    with tenant_transaction(engine(), TenantContext(auto["a"])) as c:
        agent_staff.run(c, auto["a"])  # writes the draft
    age = "UPDATE data_sources SET last_synced_at=:t WHERE organization_id=:a"
    sql(auto, age, t=datetime.now(UTC) - timedelta(hours=25), a=auto["a"])
    sql(auto, "SET LOCAL session_replication_role = replica; DELETE FROM autonomy_sends")
    assert autonomy_pass(auto) == 0 and sends(auto) == []
    sql(auto, age, t=datetime.now(UTC), a=auto["a"])
    assert autonomy_pass(auto) == 1 and len(sends(auto)) == 1

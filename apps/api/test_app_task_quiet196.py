"""ONE-196 (A2): an overdue Việc of a department app does not escalate to the owner; only the app closes it."""
# ruff: noqa: F811
from datetime import UTC, datetime, timedelta

import cases
import command_center
import processes
from main import engine
from sqlalchemy import text
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401
from test_connected_apps114 import apps, connect, item, push  # noqa: F401


def overdue(ctx, other=None):
    """Push one app item and one manual Việc, then put both deadlines two days back."""
    key = connect(ctx)["key"]
    assert push(ctx, key, [item(1, owner_needed=True)]).status_code == 200
    past = datetime.now(UTC) - timedelta(days=2)
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE cases SET step_due_at=:p, version=version+1 WHERE organization_id=:a AND process_key='app_task'"),
                  {"p": past, "a": ctx["a"]})
        app_case = c.scalar(text("SELECT id FROM cases WHERE organization_id=:a AND process_key='app_task'"), ctx)
    return key, app_case


def case(ctx, case_id):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM cases WHERE id=:id"), {"id": case_id}).mappings().one()


def test_nc_196_01_app_step_is_quiet_others_still_escalate(apps):
    # ONE-226: a restock proposal is already with the owner, so there is nobody to escalate to.
    quiet = {"app_task.do", "restock.decide"}
    assert set(processes.quiet_steps()) == quiet
    assert all(s.escalate for p in processes.REGISTRY.values() for s in p.steps if f"{p.key}.{s.key}" not in quiet)


def test_nc_196_02_overdue_app_item_never_reaches_the_owner(apps):
    _key, app_case = overdue(apps)
    for _ in range(4):
        cases.run_due(engine(), apps["a"])
    row = case(apps, app_case)
    assert row["escalation"] == 0 and row["status"] == "open"
    assert command_center.state_of(row["process_key"], row["step_key"], unassigned=False,
                                   escalation=row["escalation"]) != "exception"


def test_nc_196_03_sync_heals_items_escalated_before(apps):
    key, app_case = overdue(apps)
    with apps["admin"].begin() as c:
        c.execute(text("UPDATE cases SET escalation=3, version=version+1 WHERE id=:id"), {"id": app_case})
    assert push(apps, key, [item(1, owner_needed=True)]).json()["kept"] == 1
    assert case(apps, app_case)["escalation"] == 0
    with apps["admin"].connect() as c:
        notes = c.scalars(text("SELECT note FROM case_events WHERE case_id=:id AND kind='note'"), {"id": app_case}).all()
    assert any("không báo lên chủ" in n for n in notes)
    # Once healed, the next sync writes nothing more.
    push(apps, key, [item(1, owner_needed=True)])
    with apps["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM case_events WHERE case_id=:id AND kind='note' AND note LIKE '%không báo%'"),
                        {"id": app_case}) == 1


def test_nc_196_04_quiet_rows_do_not_starve_the_tick(apps, monkeypatch):
    """Many quiet overdue rows must not be picked again and again while another case waits for its reminder."""
    _key, _app_case = overdue(apps)
    monkeypatch.setattr(cases, "MAX_PER_PASS", 2)
    with apps["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        other = c.scalar(text("""INSERT INTO cases(id, organization_id, process_key, process_version, title, step_key,
            step_started_at, step_due_at, department, status, created_by)
          VALUES (gen_random_uuid(), :a, 'manual', 1, 'Việc tay', 'do', now(), now() - interval '1 day', 'sales',
            'open', :o) RETURNING id"""), {"a": apps["a"], "o": apps["owner"]})
    assert "reminder" in cases.run_due(engine(), apps["a"])
    assert case(apps, other)["escalation"] == 1
    assert sign_in(apps).get("/org/apps").status_code == 200

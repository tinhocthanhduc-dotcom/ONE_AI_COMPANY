"""ONE-225 (DATA-CONTRACT §149): a rule the owner approved sends debt reminders by Zalo through the sales app."""
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import app_outbox
import autonomy
import main
import pytest
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_agent_staff139 import actx, case_for, drafts, enable, open_due, run, seed  # noqa: F401  (fixture)
from test_app_outbox153 import app_get, app_report, connect, customer_source, tie
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_autonomy149 import RULE, active_rule, auto, decide, rule_row, sends  # noqa: F401  (fixture)
from test_biz_metrics import VN, Seed, mctx  # noqa: F401  (fixture)

REAL = {"channel": "app_zalo"}


@pytest.fixture
def z(auto):  # noqa: F811
    main._buckets.clear()
    yield auto
    main._buckets.clear()
    with auto["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("outbox_reactions", "support_tickets", "agent_reports", "app_outbox", "connected_apps", "send_switches"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), auto)


def owner(ctx):
    main._buckets.clear()  # test only: many sign-ins
    ctx["client"] = sign_in(ctx)
    return ctx["client"]


def customers(ctx, n, amount=1_000_000):
    """n customers of the sales software, one overdue debt each, drafted by the finance agent."""
    today = datetime.now(VN).date()
    with ctx["admin"].begin() as c:
        s = Seed(c, ctx["a"], ctx["owner"], entity="receivables", synced=datetime.now(UTC))
        out = []
        for i in range(n):
            cust = s.row("biz_customers", display_name=f"Khách nợ {i}")
            c.execute(text("UPDATE biz_customers SET external_id=:x WHERE id=:id"), {"x": f"KTD{i:03}", "id": cust})
            out.append(s.row("biz_receivables", customer_id=cust, amount_minor=amount, due_date=today - timedelta(days=6)))
    return out


def beat(ctx, app, items=()):
    client = ctx["client"]
    client.cookies.clear()
    return client.post("/ext/v1/outbox/reactions", json={"items": list(items)},
                       headers={"Authorization": f"Bearer {app['key']}"})


def ready(ctx, n=1, **rule):
    """The app is connected, tied and reporting; the owner approved a sending rule; n debts are drafted."""
    app = connect(ctx)
    debts = customers(ctx, n)
    tie(ctx, app["id"], customer_source(ctx, debts[0]))
    assert beat(ctx, app).json() == {"recorded": 0}
    open_due(ctx)
    enable(owner(ctx))
    return app, debts, active_rule(ctx, **(REAL | rule))


def take(ctx, app):
    r = app_get(ctx, app["key"])
    assert r.status_code == 200, r.text
    return r.json()["items"]


def outbox(ctx):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM app_outbox WHERE organization_id=:a ORDER BY queued_at, id"), ctx).mappings().all()


def sql(ctx, statement, **values):
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text(statement), values)


def test_nc_225_01_the_rule_sends_and_the_case_moves_on(z):
    app, [debt], rule = ready(z)
    assert run(z)["auto"] == 1
    case = case_for(z, debt)
    [d] = drafts(z, case["id"])
    [s], [o] = sends(z), outbox(z)
    assert (s["mode"], s["content_hash"], s["draft_id"]) == ("app_zalo", o["body_hash"], d["id"])
    assert str(o["rule_id"]) == rule and o["queued_by"] == z["owner"] and o["status"] == "queued"
    [item] = take(z, app)
    assert (item["customer_code"], item["text"]) == ("KTD000", d["body"])
    assert run(z)["auto"] == 0  # once
    assert app_report(z, app["key"], item["id"], "sent").json() == {"status": "sent"}
    assert case_for(z, debt)["step_key"] == "wait1"
    [d] = drafts(z, case["id"])
    assert d["status"] == "sent" and d["decided_by"] == z["owner"]
    with z["admin"].connect() as c:
        notes = c.execute(text("""SELECT actor_type, actor_id, note FROM case_events WHERE case_id=:c
          AND note LIKE 'Quy tắc tự quyền đã gửi%'"""), {"c": case["id"]}).all()
        who = c.scalars(text("""SELECT actor_type FROM audit_events WHERE organization_id=:a AND action='agent_staff.sent'
          AND target_id=:c"""), {"a": z["a"], "c": str(case["id"])}).all()
    assert [(n.actor_type, n.actor_id) for n in notes] == [("system", None)]  # the history never says the owner pressed it
    assert who == ["system"]
    [t] = owner(z).get("/org/autonomy").json()["today"]
    assert (t["mode"], t["zalo"]) == ("app_zalo", "sent")


def test_nc_225_02_off_until_chosen_and_dry_run_stays_dry(z):
    app = connect(z)
    [debt] = customers(z, 1)
    client = owner(z)
    r = client.post("/org/autonomy/rules", json=RULE | REAL)
    assert (r.status_code, r.json()["detail"]) == (409, "no_source")
    tie(z, app["id"], customer_source(z, debt))
    client = owner(z)
    r = client.post("/org/autonomy/rules", json=RULE | REAL)
    assert (r.status_code, r.json()["detail"]) == (409, "app_old")  # the app does not report customers' answers
    assert client.get("/org/autonomy").json()["zalo_problem"] == "app_old"
    beat(z, app)
    client = owner(z)
    pending = client.post("/org/autonomy/rules", json=RULE | REAL).json()
    # The app went silent before the owner approved.
    sql(z, "UPDATE connected_apps SET reactions_at = now() - interval '2 hours' WHERE id=:id", id=app["id"])
    assert decide(client, pending["approval_id"]).status_code == 409
    open_due(z)
    enable(client)
    dry = active_rule(z)  # the default
    assert rule_row(z, dry)["channel"] == "dry_run"
    assert run(z)["auto"] == 1 and outbox(z) == [] and take(z, app) == []


@pytest.mark.parametrize("kind", ["complaint", "opt_out"])
def test_nc_225_03_a_customers_answer_stops_the_rule_and_takes_messages_back(z, kind):
    app, debts, rule = ready(z, 2)
    assert run(z)["auto"] == 2
    first = take(z, app)[0]
    app_report(z, app["key"], first["id"], "sent")
    # The second one is still with the app; put a third debt in the queue.
    sql(z, "UPDATE app_outbox SET status='queued', claimed_at=NULL WHERE status='claimed' AND organization_id=:a", a=z["a"])
    assert beat(z, app, [{"id": first["id"], "kind": kind}]).json() == {"recorded": 1}
    assert beat(z, app, [{"id": first["id"], "kind": kind}]).json() == {"recorded": 0}  # told twice
    row = rule_row(z, rule)
    assert (row["status"], row["stopped_reason"]) == ("paused", kind)
    assert sorted(o["status"] for o in outbox(z)) == ["cancelled", "sent"]
    assert take(z, app) == [] and run(z)["auto"] == 0
    # A new rule the owner approves starts clean, but never writes to that customer by itself.
    again = active_rule({**z, "client": owner(z)}, **REAL)
    assert rule_row(z, again)["status"] == "active"
    run(z)
    assert rule_row(z, again)["status"] == "active"
    with tenant_transaction(engine(), TenantContext(z["a"])) as c:
        code = next(o["customer_code"] for o in outbox(z) if str(o["id"]) == first["id"])
        debt = debts[int(code[3:])]
        draft = c.execute(text("SELECT * FROM cases WHERE subject_ref=:r"), {"r": str(debt)}).mappings().one()
        sql(z, "UPDATE app_outbox SET done_at = now() - interval '10 days' WHERE id=:id", id=first["id"])
        assert autonomy._customer(c, app_outbox.sending_app(c), draft) is None


def ticket(ctx):
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        cols = {r.column_name: r.data_type for r in c.execute(text("""SELECT column_name, data_type FROM information_schema.columns
          WHERE table_name='support_tickets' AND is_nullable='NO' AND column_default IS NULL"""))}
        given = {"id": uuid4(), "organization_id": ctx["a"], "category": "complaint"}
        for k, t in cols.items():
            given.setdefault(k, uuid4() if t == "uuid" else 1 if "int" in t else datetime.now(UTC) if "time" in t else "x")
        checks = {"status": "open", "priority": "normal", "source": "manual", "channel": "phone"}
        given |= {k: v for k, v in checks.items() if k in given}
        c.execute(text(f"INSERT INTO support_tickets({', '.join(given)}) VALUES ({', '.join(':' + k for k in given)})"), given)


def test_nc_225_04_a_complaint_ticket_stops_the_rule(z):
    app, _debts, rule = ready(z)
    run(z)
    ticket(z)
    assert take(z, app) == []
    assert rule_row(z, rule)["stopped_reason"] == "complaint"
    assert [o["status"] for o in outbox(z)] == ["cancelled"]


def test_nc_225_05_three_failed_messages_stop_the_rule(z):
    app, _debts, rule = ready(z, 4)
    assert run(z)["auto"] == 4
    items = take(z, app)
    for i, item in enumerate(items[:3]):
        assert rule_row(z, rule)["status"] == "active", i
        app_report(z, app["key"], item["id"], "failed")
        beat(z, app)
    assert rule_row(z, rule)["stopped_reason"] == "failed"


def test_nc_225_06_an_auditor_flag_stops_the_rule(z):
    app, _debts, rule = ready(z)
    run(z)
    report = """INSERT INTO agent_reports(id, organization_id, task_run_id, task_id, agent_id, actual_minor, kind, report)
      VALUES (:id, :a, :r, :t, :r, 0, 'audit', jsonb_build_object('flags', CAST(:f AS jsonb)))"""
    sql(z, report, id=uuid4(), a=z["a"], r=uuid4(), t=uuid4(), f="{}")
    with tenant_transaction(engine(), TenantContext(z["a"])) as c:
        assert [str(i) for i in autonomy.gate(c)] == [rule]  # a clean report changes nothing
    sql(z, report, id=uuid4(), a=z["a"], r=uuid4(), t=uuid4(), f='{"spend": "x"}')
    assert take(z, app) == []
    assert rule_row(z, rule)["stopped_reason"] == "auditor"


def test_nc_225_07_checked_again_when_the_app_takes_it(z):
    app, [debt], rule = ready(z)
    run(z)
    z["hour"] = 20  # out of hours: waits
    assert take(z, app) == [] and outbox(z)[0]["status"] == "queued"
    z["hour"] = 10
    sql(z, "UPDATE connected_apps SET reactions_at = now() - interval '61 minutes' WHERE id=:id", id=app["id"])
    assert take(z, app) == [] and outbox(z)[0]["status"] == "queued"  # nobody watches customers' answers
    beat(z, app)
    # The words are no longer what the template writes: the due date moved, the open amount is the same.
    sql(z, "UPDATE biz_receivables SET due_date = due_date - 1 WHERE id=:id", id=debt)
    assert take(z, app) == []
    assert outbox(z)[0]["status"] == "cancelled" and rule_row(z, rule)["status"] == "active"


def test_nc_225_17_a_message_left_from_yesterday_goes_back_to_the_owner(z):
    app, _debts, rule = ready(z)
    run(z)
    sql(z, "UPDATE app_outbox SET queued_at = now() - interval '25 hours' WHERE organization_id=:a", a=z["a"])
    assert take(z, app) == []
    assert outbox(z)[0]["status"] == "cancelled" and rule_row(z, rule)["status"] == "active"
    with z["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM case_events WHERE organization_id=:a AND note=:n"),
                        {"a": z["a"], "n": autonomy.BACK["day"]}) == 1


@pytest.mark.parametrize("op", ["pause", "stop_all", "expire"])
def test_nc_225_08_stopping_takes_queued_messages_back(z, op):
    app, _debts, rule = ready(z)
    run(z)
    client = owner(z)
    if op == "pause":
        assert client.post(f"/org/autonomy/rules/{rule}/pause").status_code == 200
    elif op == "stop_all":
        assert client.post("/org/autonomy/stop-all").json() == {"paused": 1}
    else:
        sql(z, """UPDATE autonomy_rules SET approved_at = now() - interval '31 days', valid_until = now() - interval '1 day'
          WHERE id=:id""", id=rule)
    assert take(z, app) == []
    assert [o["status"] for o in outbox(z)] == ["cancelled"]
    [d] = owner(z).get("/org/agent-staff").json()["drafts"]
    assert d["zalo"] is None or d["zalo"] == "cancelled"  # back with the owner


def test_nc_225_09_claimed_message_of_a_stopped_rule_is_not_handed_again(z):
    app, _debts, rule = ready(z)
    run(z)
    [item] = take(z, app)
    sql(z, "UPDATE app_outbox SET claimed_at = now() - interval '20 minutes' WHERE id=:id", id=item["id"])
    owner(z).post(f"/org/autonomy/rules/{rule}/pause")
    assert take(z, app) == []
    assert app_report(z, app["key"], item["id"], "sent").json() == {"status": "sent"}  # what happened is still recorded


def test_nc_225_10_daily_limit_sends_what_fits_then_stops(z):
    app, _debts, rule = ready(z, 3, daily_limit=2)
    assert run(z)["auto"] == 2
    assert rule_row(z, rule)["status"] == "active"  # the two inside the limit still go
    assert len(take(z, app)) == 2
    run(z)
    row = rule_row(z, rule)
    assert (row["status"], row["stopped_reason"]) == ("paused", "limit")


def test_nc_225_11_one_message_per_customer_and_the_organizations_own_limit(z, monkeypatch):
    app, debts, _rule = ready(z, 2)
    # Both debts are of one customer.
    sql(z, """UPDATE biz_receivables SET customer_id = (SELECT customer_id FROM biz_receivables WHERE id=:a) WHERE id=:b""",
        a=debts[0], b=debts[1])
    run(z)
    for d in owner(z).get("/org/agent-staff").json()["drafts"]:
        if d["zalo"] is None:
            z["client"].post(f"/org/agent-staff/drafts/{d['id']}/redraft")
    run(z)
    assert len(outbox(z)) == 1
    sql(z, "DELETE FROM app_outbox WHERE organization_id=:a", a=z["a"])
    sql(z, "DELETE FROM autonomy_sends WHERE organization_id=:a", a=z["a"])
    monkeypatch.setattr(app_outbox, "PER_DAY", 0)
    assert run(z)["auto"] == 0
    assert take(z, app) == []


def test_nc_225_12_debts_over_the_cap_do_not_fill_the_pass(z, monkeypatch):
    monkeypatch.setattr(autonomy, "PER_PASS", 1)
    app, debts, _rule = ready(z, 2)
    order = {d: drafts(z, case_for(z, d)["id"])[0] for d in debts}
    first = min(debts, key=lambda d: (order[d]["created_at"], order[d]["id"]))
    sql(z, "UPDATE biz_receivables SET amount_minor = 9000000 WHERE id=:id", id=first)
    assert run(z)["auto"] == 1
    assert len(take(z, app)) == 1


def test_nc_225_13_switch_off_keeps_messages_with_the_owner(z):
    app, _debts, _rule = ready(z)
    sql(z, "INSERT INTO send_switches(organization_id, kind, enabled, changed_by) VALUES (:a, 'debt_reminder', false, :u)",
        a=z["a"], u=z["owner"])
    assert run(z)["auto"] == 0 and outbox(z) == [] and take(z, app) == []


def test_nc_225_14_the_database_refuses_a_rule_message_without_its_record(z):
    _app, [debt], rule = ready(z)
    case = case_for(z, debt)
    [d] = drafts(z, case["id"])
    with tenant_transaction(engine(), TenantContext(z["a"])) as c:
        tied = app_outbox.sending_app(c)
        row = {**case, "draft_id": d["id"], "template_key": d["template_key"], "body": d["body"]}
        with pytest.raises(DBAPIError, match="needs a running rule"), c.begin_nested():
            autonomy._queue(c, z["a"], rule_row(z, rule), tied, row, "KTD000")
    run(z)
    [o] = outbox(z)
    with z["admin"].begin() as c, pytest.raises(DBAPIError, match="fixed"):
        c.execute(text("UPDATE app_outbox SET rule_id=NULL WHERE id=:id"), {"id": o["id"]})
    with z["admin"].begin() as c:
        c.execute(text("UPDATE autonomy_rules SET status='paused', stopped_reason='x', stopped_at=now() WHERE id=:id"), {"id": rule})
    with z["admin"].begin() as c, pytest.raises(DBAPIError, match="not running"):
        c.execute(text("UPDATE app_outbox SET status='claimed', claimed_at=now() WHERE id=:id"), {"id": o["id"]})


def test_nc_225_15_reactions_endpoint_belongs_to_the_sending_app(z):
    app, _debts, rule = ready(z)
    run(z)
    [item] = take(z, app)
    other = connect(z, scopes=("tasks.write",), name="App marketing")
    assert beat(z, other).status_code == 401
    assert beat(z, app, [{"id": item["id"], "kind": "angry"}]).status_code == 422
    assert beat(z, app, [{"id": item["id"], "kind": "complaint", "text": "x"}]).status_code == 422
    assert beat(z, app, [{"id": str(uuid4()), "kind": "complaint"}]).json() == {"recorded": 0}
    assert rule_row(z, rule)["status"] == "active"
    with tenant_transaction(engine(), TenantContext(z["b"])) as c:
        assert app_outbox.record_reactions(c, z["b"], app["id"], [{"id": item["id"], "kind": "complaint"}]) == 0
    with z["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM outbox_reactions")) == 0


def test_nc_225_16_downgrade_refuses_while_rules_or_answers_exist(z):
    from alembic import command
    from alembic.config import Config
    _app, _debts, _rule = ready(z)
    cfg = Config(str(Path(__file__).with_name("alembic.ini")))
    cfg.set_main_option("script_location", str(Path(__file__).with_name("migrations")))
    with pytest.raises(DBAPIError, match="would be lost"):
        command.downgrade(cfg, "124_more_agent_work")

"""ONE-139: AI does the staff work of a department; the owner sends what it prepared (DATA-CONTRACT §98)."""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import agent_staff
import cases
import collections_p6
import pytest
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import VN, Seed, mctx  # noqa: F401  (fixture)
from test_ledger import as_role

NAME = "Công ty Mực Thử"


@pytest.fixture
def actx(mctx):  # noqa: F811
    mctx["finance_agent"], mctx["sales_agent"], mctx["b_agent"] = uuid4(), uuid4(), uuid4()
    with mctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO agents(id, organization_id, role_key, status) VALUES
          (:finance_agent, :a, 'finance', 'active'), (:sales_agent, :a, 'sales', 'active'),
          (:b_agent, :b, 'finance', 'active')"""), mctx)
    yield mctx
    with mctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("case_drafts", "agent_departments", "app_outbox", "collection_subjects", "case_events", "cases", "staff_profiles"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), mctx)


def seed(ctx, org="a"):
    today = datetime.now(VN).date()
    with ctx["admin"].begin() as c:
        s = Seed(c, ctx[org], ctx["owner"], entity="receivables", synced=datetime.now(UTC))
        cust = s.row("biz_customers", display_name=NAME + " 0912345678")
        debt = s.row("biz_receivables", customer_id=cust, amount_minor=1_500_000, paid_minor=500_000,
                     due_date=today - timedelta(days=6))
    return debt


def open_due(ctx, org="a"):
    with tenant_transaction(engine(), TenantContext(ctx[org])) as c:
        return collections_p6.open_due(c, ctx[org])


def run(ctx, org="a"):
    with tenant_transaction(engine(), TenantContext(ctx[org])) as c:
        return agent_staff.run(c, ctx[org])


def case_for(ctx, receivable):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM cases WHERE subject_type='receivable' AND subject_ref=:r"),
                         {"r": str(receivable)}).mappings().first()


def drafts(ctx, case_id):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM case_drafts WHERE case_id=:c ORDER BY created_at"),
                         {"c": case_id}).mappings().all()


def shift(ctx, case_id, **values):
    sets = ", ".join(f"{k}=:{k}" for k in values)
    with ctx["admin"].begin() as c:
        c.execute(text(f"UPDATE cases SET {sets}, version=version+1 WHERE id=:id"), values | {"id": case_id})


def age(ctx, draft_id, hours):
    """Move a decided draft's decision back in time (the trigger forbids it otherwise)."""
    with ctx["admin"].begin() as c:
        c.execute(text("ALTER TABLE case_drafts DISABLE TRIGGER case_drafts_once"))
        c.execute(text("UPDATE case_drafts SET decided_at = now() - make_interval(hours => :h) WHERE id=:id"),
                  {"h": hours, "id": draft_id})
        c.execute(text("ALTER TABLE case_drafts ENABLE TRIGGER case_drafts_once"))


def enable(client, department="finance", on=True):
    return client.post("/org/agent-staff/departments", json={"department": department, "enabled": on})


def test_nc_139_01_nothing_changes_until_the_owner_turns_it_on(actx):
    debt = seed(actx)
    open_due(actx)
    assert run(actx)["to_agent"] == 0
    row = case_for(actx, debt)
    assert row["assignee_type"] is None and drafts(actx, row["id"]) == []
    assert actx["a"] not in agent_staff.due_organizations(engine())


def test_nc_139_02_agent_takes_the_reminder_and_writes_it_from_data(actx):
    debt = seed(actx)
    open_due(actx)
    owner = actx["client"]
    r = enable(owner)
    assert r.status_code == 200, r.text
    assert (r.json()["to_agent"], r.json()["drafted"]) == (1, 1)
    row = case_for(actx, debt)
    assert (row["assignee_type"], row["assignee_id"]) == ("agent", actx["finance_agent"])
    [d] = drafts(actx, row["id"])
    assert d["template_key"] == "collect.remind1" and d["status"] == "pending"
    assert NAME in d["body"] and "1.000.000 đ" in d["body"] and "0912345678" not in d["body"]
    assert run(actx)["drafted"] == 0  # one draft per step entry
    body = owner.get("/org/agent-staff").json()
    assert [x["id"] for x in body["drafts"]] == [str(d["id"])]
    finance = next(x for x in body["departments"] if x["department"] == "finance")
    assert finance["enabled"] and finance["agent_cases"] == 1 and finance["unassigned"] == 0
    assert actx["a"] in agent_staff.due_organizations(engine())


def test_nc_139_03_sent_moves_the_case_like_done(actx):
    debt = seed(actx)
    open_due(actx)
    owner = actx["client"]
    enable(owner)
    row = case_for(actx, debt)
    [d] = drafts(actx, row["id"])
    r = owner.post("/org/agent-staff/drafts/decide", json={"ids": [str(d["id"])], "decision": "sent"})
    assert r.status_code == 200, r.text
    assert r.json()["sent"] == 1
    moved = case_for(actx, debt)
    assert moved["step_key"] == "wait1" and moved["assignee_type"] == "agent"
    assert drafts(actx, row["id"])[0]["status"] == "sent"
    # Deciding twice does nothing.
    r = owner.post("/org/agent-staff/drafts/decide", json={"ids": [str(d["id"])], "decision": "sent"})
    assert r.json()["failed"] == 1 and case_for(actx, debt)["step_key"] == "wait1"
    # The waiting step moves on time; the agent writes the second reminder.
    past = datetime.now(UTC) - timedelta(days=4)
    shift(actx, row["id"], step_started_at=past, next_check_at=past)
    cases.run_due(engine(), actx["a"])
    assert case_for(actx, debt)["step_key"] == "remind2"
    age(actx, d["id"], 72)  # in real life the wait took 3 days (ONE-140: no two messages within 48 hours)
    run(actx)
    second = drafts(actx, row["id"])[-1]
    assert second["template_key"] == "collect.remind2" and "quá hạn 6 ngày" in second["body"]


def test_nc_139_04_steps_needing_a_person_go_to_the_owner(actx):
    debt = seed(actx)
    open_due(actx)
    owner = actx["client"]
    enable(owner)
    row = case_for(actx, debt)
    # The case reaches the call step: the agent cannot call, the owner gets it and the old draft goes stale.
    shift(actx, row["id"], step_key="call", step_started_at=datetime.now(UTC))
    counts = run(actx)
    assert counts["calls"] == 1 and counts["stale"] == 1
    moved = case_for(actx, debt)
    assert (moved["assignee_type"], moved["assignee_id"]) == ("user", actx["owner"])
    assert owner.get("/org/agent-staff").json()["drafts"] == []


def test_nc_139_05_skip_gives_the_step_to_the_owner(actx):
    debt = seed(actx)
    open_due(actx)
    owner = actx["client"]
    enable(owner)
    row = case_for(actx, debt)
    [d] = drafts(actx, row["id"])
    r = owner.post("/org/agent-staff/drafts/decide", json={"ids": [str(d["id"])], "decision": "skip"})
    assert r.json()["skip"] == 1
    moved = case_for(actx, debt)
    assert moved["step_key"] == "remind1" and (moved["assignee_type"], moved["assignee_id"]) == ("user", actx["owner"])
    assert drafts(actx, row["id"])[0]["status"] == "skipped"


def test_nc_139_06_stale_draft_does_not_move_a_moved_case(actx):
    debt = seed(actx)
    open_due(actx)
    owner = actx["client"]
    enable(owner)
    row = case_for(actx, debt)
    [d] = drafts(actx, row["id"])
    shift(actx, row["id"], step_key="remind2", step_started_at=datetime.now(UTC))
    r = owner.post("/org/agent-staff/drafts/decide", json={"ids": [str(d["id"])], "decision": "sent"})
    assert r.json()["stale"] == 1
    assert case_for(actx, debt)["step_key"] == "remind2" and drafts(actx, row["id"])[0]["status"] == "stale"


def test_nc_139_07_owner_only_and_tenant_isolated(actx):
    debt = seed(actx)
    open_due(actx)
    enable(actx["client"])
    row = case_for(actx, debt)
    [d] = drafts(actx, row["id"])
    for role in ("admin", "operator", "viewer"):
        other = as_role(actx, role)
        assert other.get("/org/agent-staff").status_code == 403, role
        assert other.post("/org/agent-staff/drafts/decide",
                          json={"ids": [str(d["id"])], "decision": "sent"}).status_code == 403, role
        assert enable(other).status_code == 403, role
    assert drafts(actx, row["id"])[0]["status"] == "pending"
    with tenant_transaction(engine(), TenantContext(actx["b"])) as c:
        assert c.execute(text("SELECT count(*) FROM case_drafts")).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM agent_departments")).scalar() == 0
        with pytest.raises(agent_staff.DraftError):
            agent_staff.decide(c, actx["b"], d["id"], "sent", user_id=actx["owner"])


def test_nc_139_08_input_checks(actx):
    owner = actx["client"]
    assert enable(owner, "owner").status_code == 422
    assert enable(owner, "service").status_code == 422
    one = str(uuid4())
    assert owner.post("/org/agent-staff/drafts/decide", json={"ids": [], "decision": "sent"}).status_code == 422
    assert owner.post("/org/agent-staff/drafts/decide", json={"ids": [one, one], "decision": "sent"}).status_code == 422
    assert owner.post("/org/agent-staff/drafts/decide", json={"ids": [one], "decision": "send"}).status_code == 422
    assert owner.post("/org/agent-staff/drafts/decide",
                      json={"ids": [str(uuid4()) for _ in range(51)], "decision": "sent"}).status_code == 422
    assert owner.post("/org/agent-staff/drafts/decide", json={"ids": [one], "decision": "sent"}).json()["failed"] == 1


def test_nc_139_09_turning_off_stops_new_handovers(actx):
    debt = seed(actx)
    owner = actx["client"]
    enable(owner)
    assert enable(owner, on=False).status_code == 200
    open_due(actx)
    assert run(actx)["to_agent"] == 0
    assert case_for(actx, debt)["assignee_type"] is None


def test_nc_139_10_drafts_are_decided_once_and_kept_90_days(actx):
    debt = seed(actx)
    open_due(actx)
    enable(actx["client"])
    row = case_for(actx, debt)
    [d] = drafts(actx, row["id"])
    with tenant_transaction(engine(), TenantContext(actx["a"])) as c:
        with pytest.raises(Exception, match="pending case draft"), c.begin_nested():
            c.execute(text("DELETE FROM case_drafts WHERE id=:id"), {"id": d["id"]})
        with pytest.raises(Exception, match="permission denied"), c.begin_nested():
            c.execute(text("UPDATE case_drafts SET case_id=gen_random_uuid() WHERE id=:id"), {"id": d["id"]})
    actx["client"].post("/org/agent-staff/drafts/decide", json={"ids": [str(d["id"])], "decision": "sent"})
    with tenant_transaction(engine(), TenantContext(actx["a"])) as c, \
            pytest.raises(Exception, match="already decided"), c.begin_nested():
        c.execute(text("UPDATE case_drafts SET status='skipped' WHERE id=:id"), {"id": d["id"]})
    age(actx, d["id"], 91 * 24)
    assert run(actx)["purged"] == 1


def manual_case(ctx, department, atype=None, aid=None):
    import processes
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        case_id, _ = cases.open_case(c, ctx["a"], processes.get("manual"), title="Việc tay", department=department,
                                     assignee_type=atype, assignee_id=aid, created_by=ctx["owner"])
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM cases WHERE id=:id"), {"id": case_id}).mappings().one()


def test_nc_139_11_cases_given_to_an_agent_by_hand_are_left_alone(actx):
    # Review #296 M1: nothing turned on, a case an admin gave the sales agent by hand stays with it.
    row = manual_case(actx, "sales")
    with tenant_transaction(engine(), TenantContext(actx["a"])) as c:
        locked = cases.lock(c, row["id"])
        cases.assign(c, actx["a"], locked, "agent", actx["sales_agent"], actor_id=actx["owner"])
    assert actx["a"] not in agent_staff.due_organizations(engine())
    assert run(actx)["to_owner"] == 0
    enable(actx["client"], "sales")  # even with the department on, a hand-given case is not the pass's
    with actx["admin"].connect() as c:
        now = c.execute(text("SELECT assignee_type, assignee_id FROM cases WHERE id=:id"), {"id": row["id"]}).one()
    assert (now.assignee_type, now.assignee_id) == ("agent", actx["sales_agent"])


def test_nc_139_12_only_enabled_departments_are_taken(actx):
    # Review #296 L1: turning on Finance does not touch an unassigned Sales case.
    row = manual_case(actx, "sales")
    enable(actx["client"], "finance")
    with actx["admin"].connect() as c:
        assert c.scalar(text("SELECT assignee_type FROM cases WHERE id=:id"), {"id": row["id"]}) is None
    enable(actx["client"], "sales")  # a manual step needs a person: the owner gets it
    with actx["admin"].connect() as c:
        now = c.execute(text("SELECT assignee_type, assignee_id FROM cases WHERE id=:id"), {"id": row["id"]}).one()
    assert (now.assignee_type, now.assignee_id) == ("user", actx["owner"])


def test_nc_139_13_recent_decisions_are_kept(actx):
    # Review #296 L2: only drafts decided more than 90 days ago are deleted.
    debt = seed(actx)
    open_due(actx)
    enable(actx["client"])
    [d] = drafts(actx, case_for(actx, debt)["id"])
    actx["client"].post("/org/agent-staff/drafts/decide", json={"ids": [str(d["id"])], "decision": "sent"})
    age(actx, d["id"], 89 * 24)
    assert run(actx)["purged"] == 0


def test_nc_139_14_suspended_agent_hands_over_second_agent_keeps(actx):
    # Review #296 L3: a case on a suspended agent goes to the owner; a second active agent of the role keeps its case.
    debt = seed(actx)
    open_due(actx)
    enable(actx["client"])
    row = case_for(actx, debt)
    second = uuid4()
    with actx["admin"].begin() as c:
        c.execute(text("INSERT INTO agents(id, organization_id, role_key, status) VALUES (:id, :a, 'finance', 'active')"),
                  {"id": second, "a": actx["a"]})
        c.execute(text("UPDATE cases SET assignee_id=:s, version=version+1 WHERE id=:id"), {"s": second, "id": row["id"]})
    assert run(actx)["to_owner"] == 0
    with actx["admin"].begin() as c:
        c.execute(text("UPDATE agents SET status='suspended' WHERE id=:s"), {"s": second})
    assert run(actx)["to_owner"] == 1
    moved = case_for(actx, debt)
    assert (moved["assignee_type"], moved["assignee_id"]) == ("user", actx["owner"])


def test_nc_139_15_a_draft_goes_stale_when_the_step_is_entered_again_or_the_case_changes_hands(actx):
    # Review #296 I1/I2.
    debt = seed(actx)
    open_due(actx)
    enable(actx["client"])
    row = case_for(actx, debt)
    [d] = drafts(actx, row["id"])
    shift(actx, row["id"], step_started_at=datetime.now(UTC))  # same step, entered again
    run(actx)
    assert drafts(actx, row["id"])[0]["status"] == "stale"
    newest = drafts(actx, row["id"])[-1]
    assert newest["status"] == "pending" and newest["id"] != d["id"]
    shift(actx, row["id"], assignee_type="user", assignee_id=actx["owner"])
    with tenant_transaction(engine(), TenantContext(actx["a"])) as c:
        assert agent_staff.mark_stale(c) == 1

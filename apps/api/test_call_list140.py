"""ONE-140 (DATA-CONTRACT §99): "Anh gọi hôm nay" (at most 5 calls a day, biggest first); a debt call beyond that becomes a message."""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import agent_staff
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_agent_staff139 import actx, age, drafts, enable, open_due, run  # noqa: F401  (fixture)
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import VN, Seed, mctx  # noqa: F401  (fixture)


def seed_many(ctx, n=7):
    today = datetime.now(VN).date()
    with ctx["admin"].begin() as c:
        s = Seed(c, ctx["a"], ctx["owner"], entity="receivables", synced=datetime.now(UTC))
        ids = []
        for i in range(n):
            cust = s.row("biz_customers", display_name=f"Khách {i}")
            ids.append(s.row("biz_receivables", customer_id=cust, amount_minor=(i + 1) * 1_000_000,
                             due_date=today - timedelta(days=10)))
    return ids


def to_call(ctx):
    with ctx["admin"].begin() as c:
        c.execute(text("""UPDATE cases SET step_key='call', step_started_at=now(), department='sales',
          version=version+1 WHERE organization_id=:a AND process_key='collect'"""), ctx)


def held(ctx):
    with ctx["admin"].connect() as c:
        return {r.subject_ref: (r.assignee_type, r.step_key) for r in c.execute(text(
            "SELECT subject_ref, assignee_type, step_key FROM cases WHERE organization_id=:a"), ctx)}


def test_nc_140_01_five_biggest_calls_go_to_the_owner_the_rest_become_messages(actx):  # noqa: F811
    ids = seed_many(actx)
    open_due(actx)
    owner = actx["client"]
    enable(owner)
    to_call(actx)
    counts = run(actx)
    assert counts["calls"] == 5 and counts["drafted"] == 2
    now = held(actx)
    for big in ids[2:]:
        assert now[str(big)] == ("user", "call"), big
    for small in ids[:2]:
        assert now[str(small)] == ("agent", "call"), small
    body = owner.get("/org/agent-staff").json()
    assert len(body["calls"]) == 5 and body["calls_today"] == 5 and body["calls_per_day"] == 5
    assert {d["template"] for d in body["drafts"]} == {"collect.call_msg"}
    # The daily cap holds across passes.
    assert run(actx)["calls"] == 0


def test_nc_140_02_no_second_message_within_48_hours(actx):  # noqa: F811
    ids = seed_many(actx, 6)
    open_due(actx)
    owner = actx["client"]
    enable(owner)
    to_call(actx)
    run(actx)
    with actx["admin"].connect() as c:
        case_id = c.scalar(text("SELECT id FROM cases WHERE subject_ref=:r"), {"r": str(ids[0])})
    [d] = [x for x in drafts(actx, case_id) if x["status"] == "pending"]
    r = owner.post("/org/agent-staff/drafts/decide", json={"ids": [str(d["id"])], "decision": "sent"})
    assert r.json()["sent"] == 1
    assert held(actx)[str(ids[0])] == ("agent", "remind3")
    assert run(actx)["drafted"] == 0  # the third reminder waits 48 hours after the last message
    age(actx, d["id"], 49)
    assert run(actx)["drafted"] == 1
    assert drafts(actx, case_id)[-1]["template_key"] == "collect.remind3"


def test_nc_140_03_calls_today_counts_only_this_organization(actx):  # noqa: F811
    seed_many(actx, 3)
    open_due(actx)
    enable(actx["client"])
    to_call(actx)
    run(actx)
    with tenant_transaction(engine(), TenantContext(actx["b"])) as c:
        assert agent_staff.calls_today(c) == 0
        assert agent_staff.call_list(c, actx["owner"]) == []


def test_nc_142_01_no_running_agent_still_five_calls_a_day(actx):  # noqa: F811
    ids = seed_many(actx)
    open_due(actx)
    with actx["admin"].begin() as c:
        c.execute(text("UPDATE agents SET status='suspended' WHERE organization_id=:a"), actx)
    enable(actx["client"], "sales")
    to_call(actx)
    counts = run(actx)
    assert counts["calls"] == 5 and counts["to_owner"] == 0
    now = held(actx)
    assert list(now.values()).count(("user", "call")) == 5
    for small in ids[:2]:
        assert now[str(small)] == (None, "call")  # waits for tomorrow's slots
    with tenant_transaction(engine(), TenantContext(actx["a"])) as c:
        assert agent_staff.calls_today(c) == 5
    assert run(actx)["calls"] == 0


def test_nc_142_02_calls_today_starts_at_midnight(actx):  # noqa: F811
    seed_many(actx, 3)
    open_due(actx)
    enable(actx["client"])
    to_call(actx)
    run(actx)
    with actx["admin"].begin() as c:
        c.execute(text("""UPDATE case_events SET created_at = now() - interval '1 day'
          WHERE organization_id=:a AND note LIKE :n"""), {**actx, "n": agent_staff.CALL_NOTE + "%"})
    with tenant_transaction(engine(), TenantContext(actx["a"])) as c:
        assert agent_staff.calls_today(c) == 0


def test_nc_142_03_call_list_shows_only_my_calls(actx):  # noqa: F811
    seed_many(actx, 3)
    open_due(actx)
    enable(actx["client"])
    to_call(actx)
    run(actx)
    with tenant_transaction(engine(), TenantContext(actx["a"])) as c:
        assert len(agent_staff.call_list(c, actx["owner"])) == 3
        assert agent_staff.call_list(c, uuid4()) == []


def test_nc_143_01_calls_held_by_a_stopped_agent_stay_within_the_cap(actx):  # noqa: F811
    ids = seed_many(actx)
    open_due(actx)
    enable(actx["client"])
    to_call(actx)
    assert run(actx)["calls"] == 5
    with actx["admin"].begin() as c:
        c.execute(text("UPDATE agents SET status='suspended' WHERE organization_id=:a"), actx)
    counts = run(actx)
    assert counts["calls"] == 0 and counts["to_owner"] == 0 and counts["drafted"] == 0
    for small in ids[:2]:
        assert held(actx)[str(small)] == ("agent", "call")
    with actx["admin"].begin() as c:  # a new day: the two waiting calls get slots
        c.execute(text("""UPDATE case_events SET created_at = now() - interval '1 day'
          WHERE organization_id=:a AND note LIKE :n"""), {**actx, "n": agent_staff.CALL_NOTE + "%"})
    assert run(actx)["calls"] == 2
    for small in ids[:2]:
        assert held(actx)[str(small)] == ("user", "call")

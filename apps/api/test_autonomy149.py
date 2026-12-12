"""ONE-149 (DATA-CONTRACT §101): rules the owner approves before (A+), run as a dry run."""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import autonomy
import pytest
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_agent_staff139 import (
    actx,  # noqa: F401  (fixture)
    case_for,
    drafts,
    enable,
    open_due,
    run,
    seed,
    shift,
)
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import VN, Seed, mctx  # noqa: F401  (fixture)
from test_ledger import as_role

RULE = {"kind": "collect_remind", "daily_limit": 10, "max_amount_minor": 5_000_000}


@pytest.fixture
def auto(actx, monkeypatch):  # noqa: F811
    with actx["admin"].begin() as c:
        c.execute(text("""INSERT INTO policy_versions(id,organization_id,version,document,created_by)
          VALUES (:id,:a,1,'{}',:owner)"""), {"id": uuid4(), **actx})
    actx["hour"] = 10
    monkeypatch.setattr(autonomy, "_now_hour", lambda conn: actx["hour"])
    yield actx
    with actx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("autonomy_sends", "autonomy_rules", "approvals", "tasks"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), actx)


def propose(client, **over):
    return client.post("/org/autonomy/rules", json=RULE | over)


def decide(client, approval_id, decision="approved"):
    return client.post(f"/org/approvals/{approval_id}/decide", json={"decision": decision})


def active_rule(ctx, **over):
    r = propose(ctx["client"], **over)
    assert r.status_code == 201, r.text
    d = decide(ctx["client"], r.json()["approval_id"])
    assert d.status_code == 200, d.text
    return r.json()["id"]


def rule_row(ctx, rule_id):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM autonomy_rules WHERE id=:id"), {"id": rule_id}).mappings().one()


def sends(ctx):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM autonomy_sends WHERE organization_id=:a ORDER BY created_at"),
                         ctx).mappings().all()


def debts(ctx, amounts):
    today = datetime.now(VN).date()
    with ctx["admin"].begin() as c:
        s = Seed(c, ctx["a"], ctx["owner"], entity="receivables", synced=datetime.now(UTC))
        for i, amount in enumerate(amounts):
            cust = s.row("biz_customers", display_name=f"Khách nợ {i}")
            s.row("biz_receivables", customer_id=cust, amount_minor=amount, due_date=today - timedelta(days=6))


def test_nc_149_01_owner_approves_then_the_rule_takes_drafts_as_a_dry_run(auto):
    debt = seed(auto)
    open_due(auto)
    owner = auto["client"]
    enable(owner)
    r = propose(owner)
    assert r.status_code == 201 and r.json()["status"] == "pending"
    [a] = [x for x in owner.get("/org/approvals").json() if x["action_type"] == "autonomy.rule"]
    assert a["action_payload"]["kind"] == "collect_remind" and a["action_payload"]["channel"] == "dry_run"
    assert len(a["action_payload"]["templates"]) == 4
    assert run(auto)["auto"] == 0  # not approved yet
    assert decide(owner, a["id"]).status_code == 200
    row = rule_row(auto, r.json()["id"])
    assert row["status"] == "active" and row["approved_by"] == auto["owner"]
    assert timedelta(days=29, hours=23) < row["valid_until"] - row["approved_at"] <= timedelta(days=30)
    assert run(auto)["auto"] == 1
    assert run(auto)["auto"] == 0  # once per draft
    case = case_for(auto, debt)
    [d] = drafts(auto, case["id"])
    [s] = sends(auto)
    assert s["mode"] == "dry_run" and s["draft_id"] == d["id"] and s["amount_minor"] == 1_000_000
    assert d["status"] == "pending"  # dry run: the owner still sends it himself
    body = owner.get("/org/autonomy").json()
    assert body["rules"][0]["status"] == "active" and body["rules"][0]["today"] == 1
    assert body["today"][0]["case_id"] == str(case["id"]) and body["today"][0]["body"] == d["body"]


def test_nc_149_02_amount_cap_and_hours(auto):
    seed(auto)  # 1,000,000 đ open
    open_due(auto)
    enable(auto["client"])
    capped = active_rule(auto, max_amount_minor=999_999)
    assert run(auto)["auto"] == 0  # above the cap: stays with the owner
    assert auto["client"].post(f"/org/autonomy/rules/{capped}/pause").status_code == 200
    active_rule(auto, send_from_hour=9, send_to_hour=17)
    auto["hour"] = 17
    assert run(auto)["auto"] == 0
    auto["hour"] = 8
    assert run(auto)["auto"] == 0
    auto["hour"] = 9
    assert run(auto)["auto"] == 1


def test_nc_149_03_a_message_beyond_the_daily_limit_pauses_the_rule(auto):
    debts(auto, [1_000_000, 2_000_000, 3_000_000])
    open_due(auto)
    enable(auto["client"])
    rule = active_rule(auto, daily_limit=2)
    assert run(auto)["auto"] == 2
    row = rule_row(auto, rule)
    assert row["status"] == "paused" and row["stopped_reason"] == "limit"
    assert run(auto)["auto"] == 0


def test_nc_149_04_template_change_stops_and_blocks_approval(auto, monkeypatch):
    seed(auto)
    open_due(auto)
    owner = auto["client"]
    enable(owner)
    pending = propose(owner).json()
    rule = active_rule(auto)
    real = autonomy.current_hashes
    monkeypatch.setattr(autonomy, "current_hashes", lambda kind: real(kind) | {"collect.remind1": "0" * 64})
    assert run(auto)["auto"] == 0
    row = rule_row(auto, rule)
    assert row["status"] == "paused" and row["stopped_reason"] == "template_changed"
    assert decide(owner, pending["approval_id"]).status_code == 409
    assert rule_row(auto, pending["id"])["status"] == "pending"


def test_nc_149_05_expiry_pause_stop_all_reject(auto):
    seed(auto)
    open_due(auto)
    owner = auto["client"]
    enable(owner)
    first = active_rule(auto)
    with auto["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("""UPDATE autonomy_rules SET approved_at = now() - interval '31 days',
          valid_until = now() - interval '1 day' WHERE id=:id"""), {"id": first})
    run(auto)
    assert rule_row(auto, first)["status"] == "expired"
    second = active_rule(auto)
    assert owner.post(f"/org/autonomy/rules/{second}/pause").status_code == 200
    assert owner.post(f"/org/autonomy/rules/{second}/pause").status_code == 409
    assert owner.post(f"/org/autonomy/rules/{uuid4()}/pause").status_code == 404
    third = active_rule(auto)
    assert owner.post("/org/autonomy/stop-all").json() == {"paused": 1}
    assert rule_row(auto, third)["stopped_reason"] == "stop_all"
    assert run(auto)["auto"] == 0
    rejected = propose(owner).json()
    assert decide(owner, rejected["approval_id"], "rejected").status_code == 200
    assert rule_row(auto, rejected["id"])["status"] == "rejected"


def test_nc_149_06_owner_only_and_inputs(auto):
    owner = auto["client"]
    for bad in ({"channel": "zns"}, {"max_amount_minor": 5_000_001}, {"send_from_hour": 7}, {"send_to_hour": 21},
                {"send_from_hour": 12, "send_to_hour": 12}, {"valid_days": 31}, {"daily_limit": 0},
                {"kind": "repurchase"}, {"extra": 1}):
        assert propose(owner, **bad).status_code == 422, bad
    r = owner.post("/org/approvals", json={"task_id": str(uuid4()), "action_type": "autonomy.rule",
                                           "action_payload": {}})
    assert r.status_code in (403, 422)
    pending = propose(owner).json()
    for role in ("admin", "operator", "viewer"):
        other = as_role(auto, role)
        assert other.get("/org/autonomy").status_code == 403, role
        assert propose(other).status_code == 403, role
        assert other.post("/org/autonomy/stop-all").status_code == 403, role
        if role == "admin":
            assert decide(other, pending["approval_id"]).status_code == 403
    assert rule_row(auto, pending["id"])["status"] == "pending"
    with tenant_transaction(engine(), TenantContext(auto["b"])) as c:
        assert c.execute(text("SELECT count(*) FROM autonomy_rules")).scalar() == 0


def test_nc_149_07_no_agent_no_rule(auto):
    with auto["admin"].begin() as c:
        c.execute(text("UPDATE agents SET status='suspended' WHERE organization_id=:a"), auto)
    assert propose(auto["client"]).status_code == 409


def test_nc_149_08_database_keeps_rules_and_sends(auto):
    seed(auto)
    open_due(auto)
    enable(auto["client"])
    rule = active_rule(auto)
    run(auto)
    with auto["admin"].begin() as c, pytest.raises(DBAPIError, match="cannot change"):
        c.execute(text("UPDATE autonomy_rules SET valid_until = valid_until + interval '1 day' WHERE id=:id"),
                  {"id": rule})
    with auto["admin"].begin() as c:
        c.execute(text("UPDATE autonomy_rules SET status='paused', stopped_reason='x', stopped_at=now() WHERE id=:id"),
                  {"id": rule})
    with auto["admin"].begin() as c, pytest.raises(DBAPIError, match="cannot go from"):
        c.execute(text("""UPDATE autonomy_rules SET status='active', stopped_reason=NULL, stopped_at=NULL
          WHERE id=:id"""), {"id": rule})
    with auto["admin"].begin() as c, pytest.raises(DBAPIError, match="kept"):
        c.execute(text("DELETE FROM autonomy_rules WHERE id=:id"), {"id": rule})
    with tenant_transaction(engine(), TenantContext(auto["a"])) as c:
        with pytest.raises(DBAPIError, match="permission denied"), c.begin_nested():
            c.execute(text("UPDATE autonomy_rules SET daily_limit = 200 WHERE id=:id"), {"id": rule})
        with pytest.raises(DBAPIError, match="permission denied"), c.begin_nested():
            c.execute(text("UPDATE autonomy_sends SET mode='dry_run'"))


def autonomy_pass(ctx):
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        return autonomy.run(c, ctx["a"])["taken"]


def test_nc_149_09_edited_or_outdated_text_is_never_taken(auto):
    """Review #316 M1: only what the approved template writes now, word for word (GOVERNANCE A+ điều 1)."""
    edited, outdated, fine = seed(auto), seed(auto), seed(auto)
    open_due(auto)
    owner = auto["client"]
    enable(owner)
    run(auto)
    [e] = drafts(auto, case_for(auto, edited)["id"])
    assert owner.post(f"/org/agent-staff/drafts/{e['id']}/edit", json={"body": "Chữ tự do anh gõ"}).status_code == 200
    with auto["admin"].begin() as c:
        c.execute(text("UPDATE biz_receivables SET paid_minor = 700000 WHERE id=:id"), {"id": outdated})
    active_rule(auto)
    assert autonomy_pass(auto) == 1
    [s] = sends(auto)
    assert s["case_id"] == case_for(auto, fine)["id"]
    # Edited back to the exact template text: still the owner's text (original_body kept), not taken.
    assert owner.post(f"/org/agent-staff/drafts/{e['id']}/redraft").status_code == 200
    assert autonomy_pass(auto) == 0


def test_nc_149_10_only_cases_the_agent_holds(auto):
    """Review #316 L2: a case given to a person is the person's, even with a pending draft."""
    debt = seed(auto)
    open_due(auto)
    enable(auto["client"])
    run(auto)
    case = case_for(auto, debt)
    assert drafts(auto, case["id"])[0]["status"] == "pending"
    shift(auto, case["id"], assignee_type="user", assignee_id=auto["owner"])
    active_rule(auto)
    assert autonomy_pass(auto) == 0
    shift(auto, case["id"], assignee_type="agent", assignee_id=case["assignee_id"])
    assert autonomy_pass(auto) == 1


def test_nc_149_11_helpers_are_part_of_the_template_hash(monkeypatch):
    """Review #316 L3: changing _vnd / _business / _customer changes the hash, so a running rule stops."""
    import agent_staff
    before = autonomy.current_hashes("collect_remind")
    for name in ("_vnd", "_business", "_customer", "_clean"):
        monkeypatch.setattr(agent_staff, name, lambda *a, **k: "khác")
        after = autonomy.current_hashes("collect_remind")
        assert all(after[k] != before[k] for k in before), name
        monkeypatch.undo()
        assert autonomy.current_hashes("collect_remind") == before


def test_nc_149_12_one_running_rule_per_kind_and_only_through_the_owner(auto):
    """Review #316 I3 (limits never add up) and I2 (one_app cannot switch a rule on by itself)."""
    owner = auto["client"]
    second = propose(owner).json()
    active_rule(auto)
    assert propose(owner).status_code == 409
    assert decide(owner, second["approval_id"]).status_code == 409
    assert rule_row(auto, second["id"])["status"] == "pending"
    with tenant_transaction(engine(), TenantContext(auto["a"])) as c, \
            pytest.raises(DBAPIError, match="needs the owner approval"):
        c.execute(text("""UPDATE autonomy_rules SET status='active', approved_by=:u, approved_at=now(),
          valid_until=now() + interval '1 day' WHERE id=:id"""), {"u": auto["owner"], "id": second["id"]})


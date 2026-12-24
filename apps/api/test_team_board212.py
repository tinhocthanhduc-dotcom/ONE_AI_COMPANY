"""ONE-212: the AI team page counts who does what, what came out, what is stuck, and what waits for the owner."""
# ruff: noqa: F811
from uuid import uuid4

import agent_work
import biz_metrics
import pytest
import team_board
import work_check
from main import engine
from sqlalchemy import text
from tenant import TenantContext
from test_agent_work211 import PASS, PERSON, do_and_check, make, step, wctx  # noqa: F401
from test_auth import sign_in
from test_budget import budget_context, context  # noqa: F401  (fixtures)
from test_ceo_agent import cctx, run_worker  # noqa: F401
from test_ledger import as_role
from test_request_plan189 import pctx as rctx  # noqa: F401
from test_worker_model import model_ctx  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def quiet(wctx):
    """The budget fixture leaves a task running; end it so only the test's own work shows."""
    with wctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE tasks SET state='cancelled' WHERE id=:task"), wctx)
        c.execute(text("UPDATE task_runs SET status='cancelled' WHERE id=:run"), wctx)


def team(ctx):
    r = sign_in(ctx).get("/org/team")
    assert r.status_code == 200, r.text
    return r.json()


def agent(body, role):
    return next(a for a in body["agents"] if a["role"] == role)


def test_nc_212_01_a_viec_moves_from_doing_to_done(wctx, monkeypatch):
    ctx = wctx
    case_id = make(ctx)
    before = team(ctx)
    assert before["doing"]["total"] == 0 and before["done"]["total"] == 0 and before["feed"] == []
    step(ctx)
    body = team(ctx)
    [doing] = body["doing"]["items"]
    assert doing["case_id"] == case_id and doing["role"] == "marketing" and doing["note"] == "queued"
    assert agent(body, "marketing")["state"] == "queued" and agent(body, "marketing")["now"] == "Soạn bài mực in"
    assert agent(body, "ceo")["state"] == "idle"
    do_and_check(ctx, monkeypatch, PASS)
    step(ctx)
    body = team(ctx)
    [done] = body["done"]["items"]  # one Việc, not its two tasks
    assert body["done"]["total"] == 1 and done["case_id"] == case_id and done["note"] == PASS["summary"]
    assert body["doing"]["total"] == 0 and body["stuck"]["total"] == 0
    assert agent(body, "marketing")["runs_today"] == 1 and agent(body, "marketing")["last_at"]
    assert [f["role"] for f in body["feed"]] == ["ceo", "marketing"]  # newest first, results only
    assert body["feed"][0]["note"] == f"Kiểm đạt: {PASS['summary']}" and "Đã soạn một bài" in body["feed"][1]["note"]


def test_nc_212_02_stuck_until_the_owner_closes_it(wctx, monkeypatch):
    ctx = wctx
    case_id = make(ctx)
    step(ctx)
    do_and_check(ctx, monkeypatch, PERSON)
    step(ctx)
    body = team(ctx)
    [stuck] = body["stuck"]["items"]
    assert stuck["case_id"] == case_id and stuck["note"] == agent_work.REASONS["person"]
    assert body["feed"][0]["note"] == f"Giao lại cho chủ: {agent_work.REASONS['person']}"
    assert sign_in(ctx).post(f"/org/cases/{case_id}/cancel", json={"note": ""}).status_code == 200
    assert team(ctx)["stuck"]["total"] == 0


def test_nc_212_03_other_tasks_failures_budget_and_paused_agents(wctx):
    ctx = wctx
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for title, state in (("Lịch chạy xong", "done"), ("Lịch chạy lỗi", "failed")):
            c.execute(text("""INSERT INTO tasks(id, organization_id, title, input, state, assignee_type, agent_id, created_by,
                idempotency_key, request_hash) VALUES (:id, :a, :t, '{}', :s, 'agent', :agent2, :owner, :key, :hash)"""),
                      ctx | {"id": uuid4(), "t": title, "s": state, "key": str(uuid4()), "hash": "0" * 64})
        c.execute(text("DELETE FROM budget_accounts WHERE id=:id"), {"id": ctx["accounts"]["agent2"]})
        c.execute(text("UPDATE agents SET status='suspended' WHERE id=:agent"), ctx)
    body = team(ctx)
    assert [i["title"] for i in body["done"]["items"]] == ["Lịch chạy xong"]
    assert [(i["title"], i["note"]) for i in body["stuck"]["items"]] == [("Lịch chạy lỗi", "Agent chạy bị lỗi")]
    assert body["stuck"]["no_budget"] == ["marketing"]
    assert agent(body, "marketing")["state"] == "no_budget" and agent(body, "ceo")["state"] == "paused"


def test_nc_212_04_what_waits_for_the_owner(wctx):
    ctx = wctx
    assert team(ctx)["decide"] == []
    case_id = make(ctx, ai=False)
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE cases SET escalation=3, version=version+1 WHERE id=:id"), {"id": case_id})
    assert team(ctx)["decide"] == [{"key": "exceptions", "count": 1}]
    with ctx["admin"].begin() as c:  # its request now waits for the owner's decision
        c.execute(text("UPDATE cases SET status='done', closed_at=now(), step_due_at=NULL, escalation=0, version=version+1 WHERE id=:id"), {"id": case_id})
    assert team(ctx)["decide"] == [{"key": "requests", "count": 1}]


def test_nc_212_05_roles_and_tenant(wctx):
    ctx = wctx
    make(ctx)
    step(ctx)
    for role, code in (("viewer", 403), ("operator", 403), ("admin", 200)):
        assert as_role(ctx, role).get("/org/team").status_code == code, role
    with biz_metrics.snapshot_transaction(engine(), TenantContext(ctx["b"])) as c:
        other = team_board.build(c, ctx["b"], owner=True)
    assert other["doing"]["total"] == 0 and other["feed"] == []
    assert not {a["id"] for a in other["agents"]} & {str(ctx["agent"]), str(ctx["agent2"])}


def test_nc_212_06_drafts_count_only_for_the_owner(wctx):
    ctx = wctx
    case_id = make(ctx)  # held by the marketing agent
    with ctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO case_drafts(id, organization_id, case_id, step_key, step_started_at, template_key, body, agent_id)
          SELECT :id, organization_id, id, step_key, step_started_at, 'x', 'x', :agent2 FROM cases WHERE id=:case"""),
                  ctx | {"id": uuid4(), "case": case_id})
    try:
        assert team(ctx)["decide"] == [{"key": "drafts", "count": 1}]
        assert as_role(ctx, "admin").get("/org/team").json()["decide"] == []
    finally:
        with ctx["admin"].begin() as c:
            c.execute(text("SET LOCAL session_replication_role = replica"))
            c.execute(text("DELETE FROM case_drafts WHERE organization_id=:a"), ctx)


def test_nc_212_07_long_text_is_cut_and_the_key_prefix_matches():
    out = team_board._short("a " * 400)
    assert len(out) <= team_board.SUMMARY_CHARS and out.endswith("…")
    assert f"'{work_check.KEY_PREFIX}%'" in team_board._OF_WORK


def test_nc_212_08_expired_approvals_do_not_wait_for_the_owner(wctx):  # review #445 L1
    ctx = wctx
    ids = [uuid4(), uuid4()]
    try:
        with ctx["admin"].begin() as c:
            c.execute(text("SET LOCAL session_replication_role = replica"))
            for approval, days in zip(ids, (1, -1), strict=True):
                c.execute(text("""INSERT INTO approvals(id, organization_id, task_id, action_type, action_payload,
                    action_hash, policy_version_id, requested_by_type, requested_by, created_at, expires_at)
                  VALUES (:id, :a, :id, 'outbound.facebook', '{}', repeat('0', 64), :id, 'user', :owner,
                    now() - interval '2 days', now() + make_interval(days => :days))"""),
                          ctx | {"id": approval, "days": days})
        assert team(ctx)["decide"] == [{"key": "approvals", "count": 1}]
    finally:
        with ctx["admin"].begin() as c:
            c.execute(text("SET LOCAL session_replication_role = replica"))
            c.execute(text("DELETE FROM approvals WHERE id = ANY(:ids)"), {"ids": ids})

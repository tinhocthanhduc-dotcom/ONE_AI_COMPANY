"""ONE-200: tests the A2–A5 reviews asked for (#409 I1, #412 L1/L2, #416 L1)."""
# ruff: noqa: F811
from datetime import UTC, datetime, timedelta

import app_outbox
import cases
import pytest
import review_asks
import sales_push
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_agent_staff139 import actx, enable  # noqa: F401
from test_app_task_quiet196 import case, overdue
from test_auth import context  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401
from test_connected_apps114 import apps  # noqa: F401
from test_repurchase085 import rctx  # noqa: F401
from test_review_ask_agent197 import drafts_of, qctx, run, set_url  # noqa: F401
from test_review_asks101 import asks, case_of, open_due, shop


def test_nc_200_01_tick_guard_keeps_quiet_step_quiet(apps):
    """#409 I1: even when a quiet row reaches tick (DUE filter bypassed), it does not escalate."""
    _key, app_case = overdue(apps)
    with tenant_transaction(engine(), TenantContext(apps["a"])) as conn:
        row = conn.execute(text("SELECT * FROM cases WHERE id=:id FOR UPDATE"), {"id": app_case}).mappings().one()
        assert cases.tick(conn, apps["a"], row, datetime.now(UTC)) == "nothing"
    row = case(apps, app_case)
    assert row["escalation"] == 0 and row["status"] == "open"
    with apps["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM case_events WHERE case_id=:id AND kind IN ('reminder','escalate','exception')"),
                        {"id": app_case}) == 0


# --- #412 L1/L2: review asks with a message in the app stay open; drafts go stale; the app gets the customer code ---


@pytest.fixture
def octx(qctx):
    yield qctx
    with qctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("app_outbox", "connected_apps"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), qctx)


def queue_in_app(ctx, draft, source):
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        app = c.scalar(text("""INSERT INTO connected_apps(id, organization_id, name, department, base_url, key_hash, key_hint,
            scopes, created_by) VALUES (gen_random_uuid(), :o, 'App', 'sales', 'https://app.invalid',
            md5(random()::text) || md5(random()::text), 'abcd', ARRAY['messages.send'], :u) RETURNING id"""),
                        {"o": ctx["a"], "u": ctx["owner"]})
        c.execute(text("""INSERT INTO app_outbox(id, organization_id, draft_id, case_id, app_id, customer_code, template_key,
            body, body_hash, source_id, queued_by) VALUES (gen_random_uuid(), :o, :d, :c, :app, 'x2', :t, :b,
            repeat('b', 64), :s, :u)"""),
                  {"o": ctx["a"], "d": draft["id"], "c": draft["case_id"], "app": app, "t": draft["template_key"],
                   "b": draft["body"], "s": source, "u": ctx["owner"]})


def test_nc_200_02_stale_ask_in_app_stays_open_others_drafts_go_stale(octx):
    qctx = octx
    set_url(qctx)
    assert enable(qctx["client"], "sales").status_code == 200
    src = shop(qctx)["source"]
    open_due(qctx)
    run(qctx)
    held = case_of(qctx, asks(qctx)["KH02"]["id"])
    [d] = drafts_of(qctx, held["id"])
    queue_in_app(qctx, d, src)
    other = case_of(qctx, asks(qctx)["KH01"]["id"])
    open_due(qctx, datetime.now(UTC) + timedelta(days=review_asks.STALE_DAYS, hours=1))
    assert case_of(qctx, asks(qctx)["KH02"]["id"])["status"] == "open"
    assert asks(qctx)["KH02"]["result"] == "pending"
    assert [x["status"] for x in drafts_of(qctx, held["id"])] == ["pending"]
    assert asks(qctx)["KH01"]["result"] == "not_needed"
    assert all(x["status"] == "stale" for x in drafts_of(qctx, other["id"]))


def test_nc_200_03_app_gets_customer_code_of_review_ask(qctx):
    src = shop(qctx)["source"]
    open_due(qctx)
    row = case_of(qctx, asks(qctx)["KH02"]["id"])
    with tenant_transaction(engine(), TenantContext(qctx["a"])) as c:
        code = c.scalar(text("SELECT external_id FROM biz_customers WHERE id=:id"), {"id": asks(qctx)["KH02"]["customer_id"]})
        assert code and app_outbox._customer_code(c, row, src) == code
        assert app_outbox._customer_code(c, row, "00000000-0000-0000-0000-000000000000") is None


# --- #416 L1: sales_push wiring, the outbox exclusion and stale drafts of expire_owner_idle ---


@pytest.fixture
def sctx(rctx):
    yield rctx
    with rctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("DELETE FROM case_drafts WHERE organization_id IN (:a, :b)"), rctx)


def owner_case(ctx, process_key="repurchase", idle_days=10, step="contact"):
    """An open case waiting for the owner (escalation 3) whose only event is idle_days old, with one pending draft."""
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        cid = c.scalar(text("""INSERT INTO cases(id, organization_id, process_key, process_version, title, step_key,
            step_started_at, step_due_at, department, status, escalation, created_by, subject_type, subject_ref)
          VALUES (gen_random_uuid(), :a, :p, 1, 'Khách cũ', :st, now(), now() - interval '12 day',
            'sales', 'open', 3, :o, 'customer', gen_random_uuid()::text) RETURNING id"""),
                       {"a": ctx["a"], "o": ctx["owner"], "p": process_key, "st": step})
        c.execute(text("""INSERT INTO case_events(id, organization_id, case_id, kind, actor_type, created_at)
          VALUES (gen_random_uuid(), :a, :c, 'exception', 'system', now() - make_interval(days => :d))"""),
                  {"a": ctx["a"], "c": cid, "d": idle_days})
        draft = c.scalar(text("""INSERT INTO case_drafts(id, organization_id, case_id, step_key, step_started_at,
            template_key, body, agent_id) VALUES (gen_random_uuid(), :a, :c, :st, now(), 'repurchase.contact',
            'Chào anh', COALESCE((SELECT id FROM agents WHERE organization_id=:a LIMIT 1), gen_random_uuid()))
          RETURNING id"""), {"a": ctx["a"], "c": cid, "st": step})
    return cid, draft


def state(ctx, cid, draft):
    with ctx["admin"].connect() as c:
        return (c.scalar(text("SELECT status FROM cases WHERE id=:id"), {"id": cid}),
                c.scalar(text("SELECT status FROM case_drafts WHERE id=:id"), {"id": draft}))


def test_nc_200_04_idle_case_closes_and_its_draft_goes_stale(sctx):
    rctx = sctx
    cid, draft = owner_case(rctx)
    with tenant_transaction(engine(), TenantContext(rctx["a"])) as c:
        assert cases.expire_owner_idle(c, rctx["a"], "repurchase", datetime.now(UTC)) == 1
    assert state(rctx, cid, draft) == ("done", "stale")


def test_nc_200_05_case_with_message_in_app_stays_open(sctx):
    rctx = sctx
    cid, draft = owner_case(rctx)
    with rctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        app = c.scalar(text("""INSERT INTO connected_apps(id, organization_id, name, department, base_url, key_hash, key_hint,
            scopes, created_by) VALUES (gen_random_uuid(), :o, 'App', 'sales', 'https://app.invalid',
            md5(random()::text) || md5(random()::text), 'abcd', ARRAY['messages.send'], :u) RETURNING id"""),
                        {"o": rctx["a"], "u": rctx["owner"]})
        c.execute(text("""INSERT INTO app_outbox(id, organization_id, draft_id, case_id, app_id, customer_code, template_key,
            body, body_hash, source_id, queued_by) VALUES (gen_random_uuid(), :o, :d, :c, :app, 'x1',
            'repurchase.contact', 'Chào anh', repeat('b', 64), gen_random_uuid(), :u)"""),
                  {"o": rctx["a"], "d": draft, "c": cid, "app": app, "u": rctx["owner"]})
    try:
        with tenant_transaction(engine(), TenantContext(rctx["a"])) as c:
            assert cases.expire_owner_idle(c, rctx["a"], "repurchase", datetime.now(UTC)) == 0
        assert state(rctx, cid, draft) == ("open", "pending")
    finally:
        with rctx["admin"].begin() as c:
            c.execute(text("SET LOCAL session_replication_role = replica"))
            c.execute(text("DELETE FROM app_outbox WHERE organization_id=:a"), rctx)
            c.execute(text("DELETE FROM connected_apps WHERE id=:id"), {"id": app})


def test_nc_200_06_sales_push_expires_both_processes_and_stops_at_backlog(sctx, monkeypatch):
    rctx = sctx
    called = []
    real = cases.expire_owner_idle
    monkeypatch.setattr(cases, "expire_owner_idle", lambda conn, org, key, now, **kw: called.append(key) or real(conn, org, key, now, **kw))
    old, old_draft = owner_case(rctx, sales_push.WINBACK, step="call")
    with tenant_transaction(engine(), TenantContext(rctx["a"])) as c:
        sales_push.open_due(c, rctx["a"])
    assert sorted(called) == [sales_push.UPSELL, sales_push.WINBACK]
    assert state(rctx, old, old_draft) == ("done", "stale")
    monkeypatch.setattr(cases, "OWNER_BACKLOG", 1)
    owner_case(rctx, sales_push.WINBACK, idle_days=0, step="call")  # fresh: stays, and fills the backlog
    with tenant_transaction(engine(), TenantContext(rctx["a"])) as c:
        now = datetime.now(UTC)
        assert sales_push._room(c, sales_push.WINBACK, 10, 30, now) == 0
        assert sales_push._room(c, sales_push.UPSELL, 10, 30, now) > 0


def test_nc_243_07_switched_off_sales_push_still_closes_idle_owner_cases(sctx):
    """Review #502 M1: the pass of a business that switched sales_push off opens nothing, but idle cases still close."""
    rctx = sctx
    old, old_draft = owner_case(rctx, sales_push.WINBACK, step="call")
    fresh, fresh_draft = owner_case(rctx, sales_push.UPSELL, idle_days=0, step="call")
    with tenant_transaction(engine(), TenantContext(rctx["a"])) as c:
        before = c.scalar(text("SELECT count(*) FROM cases"))
        sales_push.close_idle(c, rctx["a"])
        assert c.scalar(text("SELECT count(*) FROM cases")) == before
    assert state(rctx, old, old_draft) == ("done", "stale") and state(rctx, fresh, fresh_draft) == ("open", "pending")

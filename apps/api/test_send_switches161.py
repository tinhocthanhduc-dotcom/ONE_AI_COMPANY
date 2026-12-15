"""ONE-161: the owner's switches per kind of outgoing message, and the apps' send log (synthetic data only)."""
# ruff: noqa: F811
from datetime import UTC, datetime, timedelta

import main
import pytest
import send_switches
from sqlalchemy import text
from test_agent_staff139 import actx, seed  # noqa: F401  (fixture)
from test_app_outbox153 import app_get, connect, ready, zalo
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import mctx  # noqa: F401  (fixture)


@pytest.fixture
def sctx(actx):
    for key in [k for k in main._buckets if k and str(k[0]) in ("app-outbox-ip", "app-sends-ip")]:
        main._buckets.pop(key, None)
    yield actx
    with actx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("sent_messages", "send_switches", "app_outbox", "connected_apps"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), actx)
        c.execute(text("""DELETE FROM audit_events WHERE organization_id IN (:a, :b)
          AND (action LIKE 'app_outbox.%' OR action = 'send_switch.set')"""), actx)


def switch(ctx, kind, enabled, who=None):
    main._buckets.clear()  # test only: many sign-ins
    return (who or sign_in(ctx)).post("/org/send-switches", json={"kind": kind, "enabled": enabled})


def ext(ctx, key, method="get", path="/ext/v1/send-switches", **kw):
    client = ctx["client"]
    client.cookies.clear()
    return getattr(client, method)(path, headers={"Authorization": f"Bearer {key}"}, **kw)


def now_iso(delta=timedelta()):
    return (datetime.now(UTC) + delta).isoformat()


def test_nc_161_01_default_on_owner_switches_master_spares_internal(sctx):
    app = connect(sctx, scopes=("sends.log",))
    body = ext(sctx, app["key"]).json()["switches"]
    assert set(body) == set(send_switches.KINDS) and all(body.values())  # nothing switched yet: all on, as before
    assert switch(sctx, "repurchase", False).status_code == 200
    body = ext(sctx, app["key"]).json()["switches"]
    assert body["repurchase"] is False and body["debt_reminder"] is True
    r = switch(sctx, "customer_all", False)
    assert r.status_code == 200 and r.json()["customer_all"]["enabled"] is False
    body = ext(sctx, app["key"]).json()["switches"]
    assert not any(v for k, v in body.items() if send_switches.KINDS[k][1] == "customer")
    assert body["morning_brief"] is True and body["morning_brief_backup"] is True  # the owner's own brief goes on
    view = sign_in(sctx).get("/org/send-switches").json()
    debt = next(k for k in view["kinds"] if k["kind"] == "debt_reminder")
    assert debt["enabled"] is True and debt["effective"] is False  # own switch kept, master holds it
    assert switch(sctx, "customer_all", True).status_code == 200
    assert ext(sctx, app["key"]).json()["switches"]["debt_reminder"] is True
    with sctx["admin"].connect() as c:
        n = c.scalar(text("""SELECT count(*) FROM audit_events WHERE organization_id=:a AND action='send_switch.set'"""),
                     sctx)
    assert n == 3


def test_nc_161_02_only_owner_switches_unknown_kind_refused(sctx):
    assert switch(sctx, "nope", False).status_code == 422
    with sctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='admin' WHERE organization_id=:a"), sctx)
    try:
        main._buckets.clear()
        admin = sign_in(sctx)
        assert admin.get("/org/send-switches").status_code == 200
        assert admin.get("/org/sent-today").status_code == 200
        assert switch(sctx, "debt_reminder", False, who=admin).status_code == 403
    finally:
        with sctx["admin"].begin() as c:
            c.execute(text("UPDATE memberships SET role='owner' WHERE organization_id=:a"), sctx)


def test_nc_161_03_ext_needs_sends_log_scope_and_org_is_isolated(sctx):
    other = connect(sctx, scopes=("messages.send",))
    assert ext(sctx, other["key"]).status_code == 401
    assert sctx["client"].get("/ext/v1/send-switches").status_code == 401
    with sctx["admin"].begin() as c:  # organization B paused everything: A's app still sees its own (all on)
        c.execute(text("SET LOCAL session_replication_role = replica"))  # B has no member here: skip the FK
        c.execute(text("""INSERT INTO send_switches(organization_id, kind, enabled, changed_by)
          VALUES (:b, 'customer_all', false, gen_random_uuid())"""), sctx)
    app = connect(sctx, scopes=("sends.log",))
    assert all(ext(sctx, app["key"]).json()["switches"].values())


def test_nc_161_04_paused_kind_is_held_not_handed_out_then_released(sctx):
    app = connect(sctx)
    _debt, _row, d = ready(sctx)
    assert zalo(sctx, d["id"]).status_code == 200
    assert switch(sctx, "debt_reminder", False).status_code == 200
    assert app_get(sctx, app["key"]).json()["items"] == []  # held while paused
    today = sign_in(sctx).get("/org/sent-today").json()
    assert [(r["kind"], r["status"], r["reason"]) for r in today["rows"]] == [("debt_reminder", "held", "switch_off")]
    assert today["counts"]["queued"] == 1
    assert switch(sctx, "debt_reminder", True).status_code == 200
    assert len(app_get(sctx, app["key"]).json()["items"]) == 1  # sent on after switching back on


def test_nc_161_05_held_over_24h_goes_back_to_owner_and_new_queue_refused(sctx):
    app = connect(sctx)
    _debt, row, d = ready(sctx)
    assert zalo(sctx, d["id"]).status_code == 200
    assert switch(sctx, "customer_all", False).status_code == 200
    with sctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))  # the guard keeps queued_at fixed
        c.execute(text("UPDATE app_outbox SET queued_at = now() - interval '25 hours' WHERE draft_id=:d"),
                  {"d": d["id"]})
    assert app_get(sctx, app["key"]).json()["items"] == []
    with sctx["admin"].connect() as c:
        assert c.scalar(text("SELECT status FROM app_outbox WHERE draft_id=:d"), {"d": d["id"]}) == "cancelled"
        assert c.scalar(text("SELECT status FROM case_drafts WHERE id=:d"), {"d": d["id"]}) == "pending"
        note = c.scalar(text("""SELECT note FROM case_events WHERE case_id=:c AND note LIKE 'Tin bị giữ%'"""),
                        {"c": row["id"]})
    assert note and "quay về chủ" in note
    r = zalo(sctx, d["id"])
    assert r.status_code == 409 and r.json()["detail"] == "paused"  # no new message while paused
    assert switch(sctx, "customer_all", True).status_code == 200
    assert zalo(sctx, d["id"]).status_code == 200


def test_nc_161_06_sent_log_stored_once_named_from_app_source_and_counted(sctx):
    app = connect(sctx, scopes=("sends.log", "messages.send"))
    debt, _row, _d = ready(sctx)  # ties the app to the customer source; customer KTD042
    items = [
        {"id": "zns-1", "kind": "zns_followup", "channel": "zns", "status": "sent", "customer_code": "KTD042",
         "at": now_iso()},
        {"id": "zns-2", "kind": "zns_followup", "channel": "zns", "status": "blocked", "reason": "rule_7d",
         "customer_code": "KTD999", "at": now_iso()},
        {"id": "brief-1", "kind": "morning_brief", "channel": "zalo", "status": "sent", "at": now_iso()},
        {"id": "oa-1", "kind": "oa_broadcast", "channel": "zalo_oa", "status": "failed", "recipients": 312,
         "reason": "zalo_error", "at": now_iso()},
    ]
    r = ext(sctx, app["key"], "post", "/ext/v1/sent-log", json={"items": items})
    assert r.status_code == 200 and r.json() == {"stored": 4, "repeated": 0}
    r = ext(sctx, app["key"], "post", "/ext/v1/sent-log", json={"items": items[:1]})
    assert r.json() == {"stored": 0, "repeated": 1}
    today = sign_in(sctx).get("/org/sent-today").json()
    by_id = {r["kind"] + r["status"]: r for r in today["rows"]}
    from test_agent_staff139 import NAME
    assert by_id["zns_followupsent"]["to"].startswith(NAME) and "0912345678" not in by_id["zns_followupsent"]["to"]
    assert by_id["zns_followupblocked"]["to"] == "Khách (chưa đồng bộ tên)"
    assert by_id["morning_briefsent"]["to"] == "Giám đốc (nội bộ)"
    assert by_id["oa_broadcastfailed"]["recipients"] == 312
    assert today["counts"] | {"approve": 0} == {"sent": 2, "queued": 0, "failed": 1, "blocked": 1, "approve": 0}
    assert debt


@pytest.mark.parametrize("bad", [
    {"kind": "customer_all"}, {"kind": "x"}, {"channel": "sms"}, {"status": "ok"}, {"reason": "Bad Reason"},
    {"id": "../x"}, {"recipients": -1}, {"recipients": "3"}, {"at": "2026-12-15T08:00:00"}, {"text": "Dạ chào anh"},
])
def test_nc_161_07_sent_log_refuses_bad_items(sctx, bad):
    app = connect(sctx, scopes=("sends.log",))
    item = {"id": "a-1", "kind": "zns_debt", "channel": "zns", "status": "sent", "at": now_iso()} | bad
    r = ext(sctx, app["key"], "post", "/ext/v1/sent-log", json={"items": [item]})
    assert r.status_code == 422, (bad, r.text)


def test_nc_161_08_sent_log_time_window_and_retention(sctx):
    app = connect(sctx, scopes=("sends.log",))
    item = {"id": "a-1", "kind": "zns_debt", "channel": "zns", "status": "sent"}
    for delta in (timedelta(hours=1), timedelta(days=-8)):
        r = ext(sctx, app["key"], "post", "/ext/v1/sent-log", json={"items": [item | {"at": now_iso(delta)}]})
        assert r.status_code == 422
    with sctx["admin"].begin() as c:
        app_id = c.scalar(text("SELECT id FROM connected_apps WHERE organization_id=:a"), sctx)
        c.execute(text("""INSERT INTO sent_messages(id, organization_id, app_id, app_ref, kind, channel, status, sent_at)
          VALUES (gen_random_uuid(), :a, :app, 'old-1', 'zns_debt', 'zns', 'sent', now() - interval '91 days')"""),
                  sctx | {"app": app_id})
    r = ext(sctx, app["key"], "post", "/ext/v1/sent-log", json={"items": [item | {"at": now_iso()}]})
    assert r.json() == {"stored": 1, "repeated": 0}
    with sctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM sent_messages WHERE app_ref='old-1'")) == 0


def test_nc_161_09_outbox_kind_mapping():
    assert send_switches.outbox_kind("collect.remind2") == "debt_reminder"
    assert send_switches.outbox_kind("collect.call_msg") == "debt_reminder"
    assert send_switches.outbox_kind("repurchase.contact") == "repurchase"
    assert send_switches.outbox_kind("quote.follow_up") == "other_message"


def test_nc_161_10_claimed_message_not_handed_again_while_paused(sctx):
    """Review #340 L1: a message the app took but did not report is not handed out again while its kind is paused."""
    app = connect(sctx)
    _debt, _row, d = ready(sctx)
    assert zalo(sctx, d["id"]).status_code == 200
    assert len(app_get(sctx, app["key"]).json()["items"]) == 1  # claimed, the app stops before reporting
    assert switch(sctx, "customer_all", False).status_code == 200
    with sctx["admin"].begin() as c:
        c.execute(text("UPDATE app_outbox SET claimed_at = now() - interval '20 minutes' WHERE draft_id=:d"),
                  {"d": d["id"]})
    assert app_get(sctx, app["key"]).json()["items"] == []
    assert switch(sctx, "customer_all", True).status_code == 200
    assert len(app_get(sctx, app["key"]).json()["items"]) == 1  # handed again (same id) once switched back on

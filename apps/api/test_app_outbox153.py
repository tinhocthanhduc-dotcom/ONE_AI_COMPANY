"""ONE-153: the owner approves an AI-written message in ONE; the connected sales app sends it by Zalo and reports."""
import app_outbox
import main
import pytest
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from tenant import TenantContext, tenant_transaction
from test_agent_staff139 import NAME, actx, case_for, drafts, enable, open_due, seed  # noqa: F401  (fixture)
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import mctx  # noqa: F401  (fixture)


@pytest.fixture
def octx(actx):  # noqa: F811
    for key in [k for k in main._buckets if k and str(k[0]) == "app-outbox-ip"]:
        main._buckets.pop(key, None)
    yield actx
    with actx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("app_outbox", "connected_apps"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), actx)
        c.execute(text("DELETE FROM audit_events WHERE organization_id IN (:a, :b) AND action LIKE 'app_outbox.%'"), actx)


def connect(ctx, scopes=("messages.send",), name="App bán hàng"):
    r = sign_in(ctx).post("/org/apps", json={"name": name, "department": "sales",
                                            "base_url": "https://app.example.invalid/", "scopes": list(scopes)})
    assert r.status_code == 201, r.text
    return r.json()


def ready(ctx):
    """A debt reminder drafted by the finance agent, and the customer's code in the sales software."""
    debt = seed(ctx)
    with ctx["admin"].begin() as c:
        c.execute(text("""UPDATE biz_customers SET external_id='KTD042' WHERE id =
          (SELECT customer_id FROM biz_receivables WHERE id=:d)"""), {"d": debt})
    open_due(ctx)
    enable(sign_in(ctx))
    row = case_for(ctx, debt)
    [d] = drafts(ctx, row["id"])
    for app_id in sending_apps(ctx):
        tie(ctx, app_id, customer_source(ctx, debt))
    return debt, row, d


def customer_source(ctx, debt):
    with ctx["admin"].connect() as c:
        return str(c.scalar(text("""SELECT c.source_id FROM biz_customers c JOIN biz_receivables r ON r.customer_id = c.id
          WHERE r.id = :d"""), {"d": debt}))


def sending_apps(ctx):
    with ctx["admin"].connect() as c:
        return [str(i) for i in c.scalars(text("""SELECT id FROM connected_apps WHERE organization_id = :a
          AND status = 'active' AND 'messages.send' = ANY(scopes)"""), ctx)]


def tie(ctx, app_id, source_id):
    main._buckets.clear()  # test only: the many owner sign-ins here would hit the sign-in limit
    r = sign_in(ctx).post(f"/org/apps/{app_id}/customer-source", json={"source_id": source_id})
    assert r.status_code == 200, r.text
    return r


def app_get(ctx, key):
    client = ctx["client"]
    client.cookies.clear()
    return client.post("/ext/v1/outbox/take", headers={"Authorization": f"Bearer {key}"})


def app_report(ctx, key, outbox_id, result, ref=None):
    client = ctx["client"]
    client.cookies.clear()
    body = {"result": result} | ({"app_ref": ref} if ref else {})
    return client.post(f"/ext/v1/outbox/{outbox_id}/result", json=body, headers={"Authorization": f"Bearer {key}"})


def zalo(ctx, draft_id, op="zalo", body=None):
    return sign_in(ctx).post(f"/org/agent-staff/drafts/{draft_id}/{op}", json=body)


def test_nc_153_01_owner_queues_app_takes_exact_text_sent_moves_case(octx):
    app = connect(octx)
    debt, row, d = ready(octx)
    assert sign_in(octx).get("/org/agent-staff").json()["zalo_app"] == "App bán hàng"
    r = zalo(octx, d["id"])
    assert r.status_code == 200, r.text
    assert sign_in(octx).get("/org/agent-staff").json()["drafts"][0]["zalo"] == "queued"
    items = app_get(octx, app["key"]).json()["items"]
    assert [(i["customer_code"], i["kind"], i["text"]) for i in items] == [("KTD042", "collect.remind1", d["body"])]
    assert NAME in items[0]["text"]
    assert app_get(octx, app["key"]).json()["items"] == []  # taken once
    r = app_report(octx, app["key"], items[0]["id"], "sent", "TG-0001")
    assert r.status_code == 200 and r.json() == {"status": "sent"}
    assert case_for(octx, debt)["step_key"] == "wait1"
    assert drafts(octx, row["id"])[0]["status"] == "sent"
    assert app_report(octx, app["key"], items[0]["id"], "sent").json() == {"status": "sent"}  # same report again
    assert app_report(octx, app["key"], items[0]["id"], "failed").status_code == 409


@pytest.mark.parametrize("result", ["no_chat", "failed"])
def test_nc_153_02_unsent_comes_back_to_the_owner(octx, result):
    app = connect(octx)
    debt, _row, d = ready(octx)
    zalo(octx, d["id"])
    [item] = app_get(octx, app["key"]).json()["items"]
    assert app_report(octx, app["key"], item["id"], result).json() == {"status": result}
    assert case_for(octx, debt)["step_key"] == "remind1"
    page = sign_in(octx).get("/org/agent-staff").json()
    assert page["drafts"][0]["zalo"] == result
    # The owner may send it by hand now, or queue it again.
    assert zalo(octx, d["id"]).status_code == 200


def test_nc_153_03_while_queued_the_draft_is_locked_cancel_frees_it(octx):
    connect(octx)
    _debt, _row, d = ready(octx)
    assert zalo(octx, d["id"]).status_code == 200
    assert zalo(octx, d["id"]).status_code == 409  # already queued
    owner = sign_in(octx)
    assert owner.post(f"/org/agent-staff/drafts/{d['id']}/edit", json={"body": "khác"}).status_code == 409
    assert owner.post("/org/agent-staff/drafts/decide", json={"ids": [str(d["id"])], "decision": "sent"}).json()["failed"] == 1
    assert zalo(octx, d["id"], "zalo-cancel").json() == {"result": "cancelled"}
    assert zalo(octx, d["id"], "zalo-cancel").status_code == 409
    assert owner.post(f"/org/agent-staff/drafts/{d['id']}/edit", json={"body": "khác"}).status_code == 200


def test_nc_153_04_claimed_cannot_be_cancelled_and_is_handed_again_after_a_while(octx):
    app = connect(octx)
    _debt, _row, d = ready(octx)
    zalo(octx, d["id"])
    [item] = app_get(octx, app["key"]).json()["items"]
    assert zalo(octx, d["id"], "zalo-cancel").status_code == 409
    with octx["admin"].begin() as c:
        c.execute(text("UPDATE app_outbox SET claimed_at = now() - interval '20 minutes' WHERE id=:id"), {"id": item["id"]})
    assert [i["id"] for i in app_get(octx, app["key"]).json()["items"]] == [item["id"]]  # same id: the app dedups
    # The app stops reporting: after an hour the owner takes it back (recorded as failed).
    with octx["admin"].begin() as c:
        c.execute(text("UPDATE app_outbox SET claimed_at = now() - interval '61 minutes' WHERE id=:id"), {"id": item["id"]})
    assert zalo(octx, d["id"], "zalo-cancel").json() == {"result": "taken_back"}
    assert sign_in(octx).get("/org/agent-staff").json()["drafts"][0]["zalo"] == "failed"
    assert app_report(octx, app["key"], item["id"], "sent").status_code == 409


def test_nc_153_05_moved_case_cancels_queued_and_sent_late_only_notes(octx):
    app = connect(octx)
    _debt, _row, d = ready(octx)
    zalo(octx, d["id"])
    with octx["admin"].begin() as c:  # the customer paid: the worker marked the draft stale
        c.execute(text("UPDATE case_drafts SET status='stale', decided_at=now() WHERE id=:id"), {"id": d["id"]})
    assert app_get(octx, app["key"]).json()["items"] == []
    with octx["admin"].connect() as c:
        assert c.scalar(text("SELECT status FROM app_outbox WHERE draft_id=:d"), {"d": d["id"]}) == "cancelled"


def test_nc_153_06_needs_one_sending_app_and_a_customer_code(octx):
    _debt, row, d = ready(octx)
    assert zalo(octx, d["id"]).json()["detail"] == "no_app"
    connect(octx, scopes=("tasks.write",), name="App marketing")
    assert zalo(octx, d["id"]).json()["detail"] == "no_app"  # no messages.send scope
    app = connect(octx)
    assert zalo(octx, d["id"]).json()["detail"] == "no_source"  # not tied to the data source of its customer codes
    second = connect(octx, name="App thứ hai")
    assert zalo(octx, d["id"]).json()["detail"] == "many_apps"
    owner = sign_in(octx)
    assert owner.post(f"/org/apps/{second['id']}/customer-source",
                      json={"source_id": "00000000-0000-0000-0000-000000000000"}).status_code == 422
    tie(octx, app["id"], customer_source(octx, row["subject_ref"]))
    with octx["admin"].begin() as c:
        c.execute(text("UPDATE connected_apps SET status='revoked', revoked_at=now(), version=version+1 WHERE name='App thứ hai'"))
        c.execute(text("""UPDATE biz_receivables SET customer_id=NULL WHERE id=:r"""), {"r": row["subject_ref"]})
    assert zalo(octx, d["id"]).json()["detail"] == "no_customer"


def test_nc_153_07_keys_scopes_and_tenants(octx):
    app = connect(octx)
    other = connect(octx, scopes=("tasks.write",), name="App marketing")
    _debt, _row, d = ready(octx)
    zalo(octx, d["id"])
    assert app_get(octx, other["key"]).status_code == 401
    assert app_get(octx, "one_app_" + "x" * 43).status_code == 401
    client = octx["client"]
    client.cookies.clear()
    assert client.post("/ext/v1/outbox/take").status_code == 401
    assert client.get("/ext/v1/outbox/take").status_code in (403, 405)  # taking is POST only
    [item] = app_get(octx, app["key"]).json()["items"]
    assert app_report(octx, other["key"], item["id"], "sent").status_code == 401
    # Org B's app never sees org A's messages, nor reports them.
    with tenant_transaction(engine(), TenantContext(octx["b"])) as c:
        assert c.scalar(text("SELECT count(*) FROM app_outbox")) == 0
    assert app_report(octx, app["key"], "00000000-0000-0000-0000-000000000000", "sent").status_code == 404


def test_nc_153_08_only_owner(octx):
    connect(octx)
    _debt, _row, d = ready(octx)
    from test_ledger import as_role
    for role in ("admin", "operator", "viewer"):
        assert as_role(octx, role).post(f"/org/agent-staff/drafts/{d['id']}/zalo").status_code == 403, role


def test_nc_153_09_db_keeps_the_message_and_one_way_status(octx):
    app = connect(octx)
    _debt, _row, d = ready(octx)
    zalo(octx, d["id"])
    [item] = app_get(octx, app["key"]).json()["items"]
    with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(octx["a"])) as c:
        c.execute(text("UPDATE app_outbox SET status='queued', claimed_at=NULL WHERE id=:id"), {"id": item["id"]})
    for sql in ("UPDATE app_outbox SET body='khác' WHERE id=:id", "UPDATE app_outbox SET customer_code='X' WHERE id=:id"):
        with pytest.raises((DBAPIError, ProgrammingError)), tenant_transaction(engine(), TenantContext(octx["a"])) as c:
            c.execute(text(sql), {"id": item["id"]})
    app_report(octx, app["key"], item["id"], "failed")
    with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(octx["a"])) as c:
        c.execute(text("UPDATE app_outbox SET status='sent' WHERE id=:id"), {"id": item["id"]})


def test_nc_153_10_daily_limit(octx, monkeypatch):
    connect(octx)
    _debt, _row, d = ready(octx)
    monkeypatch.setattr(app_outbox, "PER_DAY", 0)
    assert zalo(octx, d["id"]).status_code == 429


def test_nc_153_11_only_customers_of_the_apps_own_source(octx, mctx):  # noqa: F811
    """Review #324 M1: a customer from another source may carry the same code as someone else in the app."""
    app = connect(octx)
    debt, _row, d = ready(octx)
    own = customer_source(octx, debt)
    with octx["admin"].begin() as c:  # the app is tied to another (customers) source of the same organization
        other = c.scalar(text("""INSERT INTO data_sources(id, organization_id, kind, entity, name, mapping, schedule_minutes, status, verify_code, created_by, verified_at)
          SELECT gen_random_uuid(), organization_id, kind, entity, 'Excel khách khác', '{}'::jsonb, 60, 'active',
            'ONE-' || md5(random()::text), created_by, now()
          FROM data_sources WHERE id = :s RETURNING id"""), {"s": own})
    tie(octx, app["id"], str(other))
    assert zalo(octx, d["id"]).json()["detail"] == "no_customer"
    tie(octx, app["id"], own)
    assert zalo(octx, d["id"]).status_code == 200
    with octx["admin"].connect() as c:
        assert str(c.scalar(text("SELECT source_id FROM app_outbox WHERE draft_id=:d"), {"d": d["id"]})) == own
    assert sign_in(octx).get("/org/apps").json()["apps"][0]["customer_source_id"] == own


def test_nc_153_12_sends_the_text_in_the_box(octx):
    """Review #324 L1: an edit not yet saved is saved first, so the customer gets exactly what the owner saw."""
    app = connect(octx)
    _debt, _row, d = ready(octx)
    assert zalo(octx, d["id"], body={"body": "  Tin chủ vừa sửa  "}).status_code == 200
    [item] = app_get(octx, app["key"]).json()["items"]
    assert item["text"] == "Tin chủ vừa sửa"
    with octx["admin"].connect() as c:
        assert c.scalar(text("SELECT body FROM case_drafts WHERE id=:d"), {"d": d["id"]}) == "Tin chủ vừa sửa"


def test_nc_153_13_a_live_message_is_never_deleted(octx):
    app = connect(octx)
    _debt, _row, d = ready(octx)
    zalo(octx, d["id"])
    with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(octx["a"])) as c:
        c.execute(text("DELETE FROM app_outbox"))
    [item] = app_get(octx, app["key"]).json()["items"]
    app_report(octx, app["key"], item["id"], "no_chat")
    with tenant_transaction(engine(), TenantContext(octx["a"])) as c:
        assert c.execute(text("DELETE FROM app_outbox WHERE id=:id"), {"id": item["id"]}).rowcount == 1


def test_nc_153_14_purge_never_stops_on_a_message_left_queued(octx):
    """Review #324 @407dbec M1: a queued message whose draft went stale long ago (no app took it) must not make the
    draft purge fail, which would stop the organization's AI staff run for good."""
    from test_agent_staff139 import run
    connect(octx)
    _debt, _row, d = ready(octx)
    zalo(octx, d["id"])
    with octx["admin"].begin() as c:
        c.execute(text("""UPDATE case_drafts SET status='stale', decided_at=now() - interval '100 days'
          WHERE id=:id"""), {"id": d["id"]})
    out = run(octx)
    assert out["outbox_closed"] == 1 and out["purged"] >= 1
    with octx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM case_drafts WHERE id=:id"), {"id": d["id"]}) == 0


def test_nc_153_15_claimed_by_a_stale_draft_waits_then_fails_and_purge_keeps_it(octx):
    from test_agent_staff139 import run
    app = connect(octx)
    _debt, _row, d = ready(octx)
    zalo(octx, d["id"])
    [item] = app_get(octx, app["key"]).json()["items"]
    with octx["admin"].begin() as c:
        c.execute(text("""UPDATE case_drafts SET status='stale', decided_at=now() - interval '100 days'
          WHERE id=:id"""), {"id": d["id"]})
    assert run(octx)["outbox_closed"] == 0  # the app may be sending it right now: kept, and so is the draft
    with octx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM case_drafts WHERE id=:id"), {"id": d["id"]}) == 1
    with octx["admin"].begin() as c:
        c.execute(text("UPDATE app_outbox SET claimed_at = now() - interval '61 minutes' WHERE id=:id"), {"id": item["id"]})
    assert run(octx)["outbox_closed"] == 1
    with octx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM case_drafts WHERE id=:id"), {"id": d["id"]}) == 0


def test_nc_153_16_revoking_the_app_takes_its_messages_back(octx):
    app = connect(octx)
    _debt, _row, d = ready(octx)
    zalo(octx, d["id"])
    assert sign_in(octx).post(f"/org/apps/{app['id']}/revoke").status_code == 200
    with octx["admin"].connect() as c:
        assert c.scalar(text("SELECT status FROM app_outbox WHERE draft_id=:d"), {"d": d["id"]}) == "cancelled"
    assert sign_in(octx).get("/org/agent-staff").json()["drafts"][0]["zalo"] is None  # the owner may send by hand


def test_nc_153_17_only_a_running_source(octx):
    """Review #324 @407dbec L1: a paused/failed source no longer vouches for its customer codes."""
    connect(octx)
    debt, _row, d = ready(octx)
    with octx["admin"].begin() as c:
        c.execute(text("UPDATE data_sources SET status='paused' WHERE id=:s"), {"s": customer_source(octx, debt)})
    assert zalo(octx, d["id"]).json()["detail"] == "no_customer"

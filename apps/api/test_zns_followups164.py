"""ONE-164: review asks after a repair, sent by the sales app as one ZNS (synthetic data only)."""
# ruff: noqa: F811
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import main
import pytest
import review_asks
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_app_outbox153 import connect, tie
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import Seed, mctx  # noqa: F401  (fixture)
from test_send_switches161 import switch


@pytest.fixture
def zctx(mctx):
    for key in [k for k in main._buckets if k and str(k[0]) == "app-outbox-ip"]:
        main._buckets.pop(key, None)
    yield mctx
    with mctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("review_asks", "send_switches", "connected_apps"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), mctx)
        c.execute(text("""DELETE FROM audit_events WHERE organization_id IN (:a, :b)
          AND (action LIKE 'review_ask.%' OR action = 'send_switch.set')"""), mctx)


def now():
    return datetime.now(UTC)


def shop(ctx, org="a"):
    """Customers in one source, repairs in another: a fresh repair (3 days), an ink delivery, a too recent and a too
    old repair, a failed one, and a customer with two repairs in the window (latest counts)."""
    with ctx["admin"].begin() as c:
        s = Seed(c, ctx[org], ctx["owner"], entity="customers", synced=now())
        tickets = s.add_source(ctx["owner"], entity="service_tickets", synced=now())
        k1 = s.row("biz_customers", external_id="KTD001", code="KTD001", display_name="Anh Tâm 0912345678")
        k2 = s.row("biz_customers", external_id="KTD002", code="KTD002", display_name="Công ty Phú Mỹ")
        k3 = s.row("biz_customers", external_id="KTD003", code="KTD003", display_name="Chị Lan")
        k4 = s.row("biz_customers", external_id="KTD004", code="KTD004", display_name="Mực định kỳ")

        def ticket(cust, days, ext, kind="SUA_TAI_CHO", status="completed"):
            s.row("biz_service_tickets", source_id=tickets, external_id=ext, customer_id=cust, kind=kind,
                  status=status, opened_at=now() - timedelta(days=days + 1), completed_at=now() - timedelta(days=days),
                  total_minor=350_000)
        ticket(k1, 3, "101")
        ticket(k2, 6, "201")
        ticket(k2, 4, "202")  # latest of KTD002
        ticket(k3, 0.5, "301")  # too recent
        ticket(k3, 12, "302")  # too old
        ticket(k3, 3, "303", status="failed")
        ticket(k4, 3, "401", kind="MUC_DINH_KY")
    return {"source": str(s.source), "k1": k1, "k2": k2}


def ready(ctx):
    ids = shop(ctx)
    app = connect(ctx)
    tie(ctx, app["id"], ids["source"])
    return ids, app


def open_followups(ctx, org="a", at=None):
    with tenant_transaction(engine(), TenantContext(ctx[org])) as c:
        return review_asks.open_followups(c, ctx[org], now=at)


def asks(ctx):
    with ctx["admin"].connect() as c:
        return {r["customer_code"]: r for r in c.execute(text(
            "SELECT * FROM review_asks WHERE organization_id=:a ORDER BY created_at"), ctx).mappings()}


def take(ctx, key):
    client = ctx["client"]
    client.cookies.clear()
    return client.post("/ext/v1/followups/take", headers={"Authorization": f"Bearer {key}"})


def result(ctx, key, ask_id, value):
    client = ctx["client"]
    client.cookies.clear()
    return client.post(f"/ext/v1/followups/{ask_id}/result", json={"result": value},
                       headers={"Authorization": f"Bearer {key}"})


def test_nc_164_01_picks_latest_repair_per_customer_skips_ink_and_window(zctx):
    ready(zctx)
    assert open_followups(zctx) == 2
    got = asks(zctx)
    assert set(got) == {"KTD001", "KTD002"}
    assert got["KTD002"]["ticket_external_id"] == "202"
    a = got["KTD001"]
    assert a["channel"] == "zns" and a["order_id"] is None and a["result"] == "pending" and a["handed_at"] is None
    assert "0912345678" not in a["customer_name"]
    with zctx["admin"].connect() as c:  # no Việc for staff: the app sends
        assert c.scalar(text("SELECT count(*) FROM cases WHERE organization_id=:a AND process_key='review_ask'"),
                        zctx) == 0
    assert open_followups(zctx) == 0  # each ticket / customer once


def test_nc_164_02_nothing_without_a_sending_app_tied_to_the_customer_source(zctx):
    shop(zctx)
    assert open_followups(zctx) == 0
    connect(zctx)  # app not tied to a customer source yet
    assert open_followups(zctx) == 0


def test_nc_164_03_cool_down_and_daily_quota(zctx, monkeypatch):
    ready(zctx)
    monkeypatch.setattr(review_asks, "ZNS_PER_DAY", 1)
    assert open_followups(zctx) == 1
    assert list(asks(zctx)) == ["KTD002"]  # the older repair first
    assert open_followups(zctx) == 0
    with zctx["admin"].begin() as c:  # a recent person ask for KTD001 (after an order) blocks the ZNS one
        c.execute(text("""INSERT INTO review_asks(id, organization_id, customer_id, customer_code, order_id, order_at,
            order_minor, first_order) VALUES (:id, :a, :c, 'KTD001', :o, now(), 0, false)"""),
                  {"id": uuid4(), "a": zctx["a"], "c": customer_id(zctx, "KTD001"), "o": uuid4()})
    monkeypatch.setattr(review_asks, "ZNS_PER_DAY", 10)
    assert open_followups(zctx) == 0


def customer_id(ctx, code):
    with ctx["admin"].connect() as c:
        return c.scalar(text("SELECT id FROM biz_customers WHERE organization_id=:a AND code=:k"),
                        {"a": ctx["a"], "k": code})


def test_nc_164_04_take_once_report_once_and_scope(zctx):
    _ids, app = ready(zctx)
    open_followups(zctx)
    r = take(zctx, app["key"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["paused"] is False and {i["customer_code"] for i in body["items"]} == {"KTD001", "KTD002"}
    item = next(i for i in body["items"] if i["customer_code"] == "KTD001")
    assert item["ticket_external_id"] == "101" and set(item) == {"id", "customer_code", "ticket_external_id",
                                                                  "completed_at"}
    assert take(zctx, app["key"]).json()["items"] == []  # handed out once
    assert result(zctx, app["key"], item["id"], "sent").json() == {"status": "asked"}
    assert result(zctx, app["key"], item["id"], "sent").status_code == 200  # same report again
    assert result(zctx, app["key"], item["id"], "failed").status_code == 409  # final
    assert result(zctx, app["key"], uuid4(), "sent").status_code == 404
    got = asks(zctx)
    assert got["KTD001"]["result"] == "asked" and got["KTD001"]["result_note"].startswith("Đã gửi ZNS")
    other = next(i for i in body["items"] if i["customer_code"] == "KTD002")
    assert result(zctx, app["key"], other["id"], "dropped").json() == {"status": "not_needed"}
    assert result(zctx, app["key"], other["id"], "bogus").status_code == 422
    no_scope = connect(zctx, scopes=("sends.log",), name="App khác")
    assert take(zctx, no_scope["key"]).status_code in (401, 403)


def test_nc_164_05_owner_pause_holds_hand_out(zctx):
    _ids, app = ready(zctx)
    open_followups(zctx)
    assert switch(zctx, "zns_followup", False).status_code == 200
    assert take(zctx, app["key"]).json() == {"paused": True, "items": []}
    assert switch(zctx, "zns_followup", True).status_code == 200
    assert switch(zctx, "customer_all", False).status_code == 200
    assert take(zctx, app["key"]).json()["paused"] is True
    assert switch(zctx, "customer_all", True).status_code == 200
    assert len(take(zctx, app["key"]).json()["items"]) == 2


def test_nc_164_06_org_isolated(zctx):
    _ids, app = ready(zctx)
    open_followups(zctx)
    assert open_followups(zctx, org="b") == 0
    with tenant_transaction(engine(), TenantContext(zctx["b"])) as c:
        assert c.scalar(text("SELECT count(*) FROM review_asks")) == 0
    item = take(zctx, app["key"]).json()["items"][0]
    assert result(zctx, app["key"], item["id"], "sent").status_code == 200


def test_nc_164_07_expire_not_taken_and_not_reported(zctx):
    _ids, app = ready(zctx)
    open_followups(zctx)
    item = take(zctx, app["key"]).json()["items"][0]
    with zctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("""UPDATE review_asks SET handed_at = now() - interval '8 days' WHERE id=:id"""),
                  {"id": item["id"]})
    open_followups(zctx)
    got = {str(a["id"]): a for a in asks(zctx).values()}
    assert got[item["id"]]["result"] == "not_needed" and got[item["id"]]["result_note"] == "App không báo kết quả gửi"
    assert result(zctx, app["key"], item["id"], "sent").status_code == 409


def test_nc_164_08_db_rules(zctx):
    ids, _app = ready(zctx)
    with tenant_transaction(engine(), TenantContext(zctx["a"])) as c:
        with pytest.raises(DBAPIError), c.begin_nested():  # a ticket ask must go by ZNS
            c.execute(text("""INSERT INTO review_asks(id, organization_id, customer_id, order_at, order_minor,
                first_order, service_ticket_id, ticket_external_id, channel)
              VALUES (:id, :a, :c, now(), 0, false, :t, 'x', 'person')"""),
                      {"id": uuid4(), "a": zctx["a"], "c": ids["k1"], "t": uuid4()})
        with pytest.raises(DBAPIError), c.begin_nested():  # neither an order nor a ticket
            c.execute(text("""INSERT INTO review_asks(id, organization_id, customer_id, order_at, order_minor,
                first_order) VALUES (:id, :a, :c, now(), 0, false)"""), {"id": uuid4(), "a": zctx["a"], "c": ids["k1"]})
        with pytest.raises(DBAPIError), c.begin_nested():  # no delete
            c.execute(text("DELETE FROM review_asks"))

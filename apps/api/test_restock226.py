"""ONE-226 (PROCESSES.md P7): stock running out -> a purchase proposal per supplier -> the owner -> order -> goods in."""
# ruff: noqa: F811
from datetime import UTC, datetime, timedelta

import cases
import httpx
import pytest
import restock_p7
import thanhduc_api
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import Seed, mctx  # noqa: F401
from test_staff081 import as_role
from test_sync import sync_engine, yctx  # noqa: F401
from test_thanhduc_api123 import FakeApp, actx, add, body, keys, run  # noqa: F401

NOW = datetime.now(UTC)
TODAY = datetime.now(cases.VN).date()
TABLES = ("restock_lists", "case_events", "cases", "staff_profiles", "biz_purchase_lines", "biz_purchase_orders", "biz_payables",
          "biz_service_lines")


def clean(ctx, tables=TABLES):
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in tables:
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), ctx)


@pytest.fixture
def rctx(mctx):
    yield mctx
    clean(mctx)


@pytest.fixture
def sctx(actx):
    yield actx
    clean(actx)


def read(conn, ctx, **hours):
    """The parts read along with the stock source, this many hours ago."""
    conn.execute(text("SET LOCAL session_replication_role = replica"))
    for part, ago in hours.items():
        conn.execute(text("""UPDATE data_sources SET parts_synced_at = parts_synced_at
          || jsonb_build_object(CAST(:part AS text), now() - make_interval(hours => :ago)) WHERE organization_id=:a AND entity='inventory'"""),
                     {"a": ctx["a"], "part": part, "ago": ago})


class Shop:
    """One organization with a stock source; every product starts with nothing on the shelf."""

    def __init__(self, ctx, conn, synced=NOW, org="a", user="owner"):
        self.s = Seed(conn, ctx[org], ctx[user], entity="inventory", synced=synced)

    def product(self, code, on_hand, *, reserved=0, min_level=0, sold=(), supplier=None, cost=100_000, **values):
        """sold: (days ago, quantity) per order; supplier: (ref, name) of the last finished purchase, 5 days to arrive."""
        s = self.s
        pid = s.row("biz_products", code=code, name=f"Hàng {code}", cost_minor=cost, **values)
        s.row("biz_inventory", product_id=pid, warehouse="K1", quantity=on_hand, reserved=reserved, min_level=min_level,
              snapshot_at=NOW)
        for days, quantity in sold:
            order = s.row("biz_orders", ordered_at=NOW - timedelta(days=days), total_minor=0)
            s.row("biz_order_lines", order_id=order, product_id=pid, quantity=quantity, unit_price_minor=0, line_total_minor=0)
        if supplier:
            self.purchase(pid, supplier, quantity=5, received=5, status="received", ago=60, cost=cost)
        return pid

    def purchase(self, pid, supplier, *, quantity, received=0, status="ordered", ago=0, cost=100_000, expected=None, number="PO1",
                 created=None):
        day = TODAY - timedelta(days=ago)
        po = self.s.row("biz_purchase_orders", number=number, supplier_ref=supplier[0], supplier_name=supplier[1], status=status,
                        ordered_on=day, expected_on=expected, first_receipt_on=day + timedelta(days=5) if received else None,
                        source_created_at=created or NOW - timedelta(days=ago), total_minor=quantity * cost)
        self.s.row("biz_purchase_lines", purchase_id=po, product_id=pid, quantity=quantity, received=received, unit_cost_minor=cost)
        return po


A, B = ("NCC1", "Mực Việt"), ("NCC2", "Anh Bình 0912345678")
STEADY = tuple((d, 1) for d in range(1, 30))  # about one a day


def tx(ctx):
    return tenant_transaction(engine(), TenantContext(ctx["a"]))


def plan(ctx):
    with tx(ctx) as c:
        return restock_p7.plan(c)


def open_due(ctx):
    with tx(ctx) as c:
        return restock_p7.open_due(c, ctx["a"])


def case(ctx, ref="NCC1"):
    with ctx["admin"].connect() as c:
        return c.execute(text("""SELECT * FROM cases WHERE process_key='restock' AND subject_ref=:r AND organization_id=:o
          ORDER BY created_at DESC LIMIT 1"""), {"r": ref, "o": ctx["a"]}).mappings().first()


def due(ctx, case_id):
    """Let the step's data check run now."""
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE cases SET next_check_at = now() - interval '1 minute', version=version+1 WHERE id=:id"), {"id": case_id})
    return cases.run_due(engine(), ctx["a"])


def test_nc_226_01_pace_lead_time_and_goods_on_the_way(rctx):
    with rctx["admin"].begin() as c:
        shop = Shop(rctx, c)
        low = shop.product("LOW", 6, reserved=2, sold=STEADY, supplier=A)      # 4 free, one a day, 5 + 7 days needed
        shop.product("ENOUGH", 40, sold=STEADY, supplier=A)
        coming = shop.product("COMING", 2, sold=STEADY, supplier=A)
        shop.purchase(coming, A, quantity=30, received=0, ago=3)
        forgotten = shop.product("FORGOT", 2, sold=STEADY, supplier=B)
        shop.purchase(forgotten, B, quantity=30, ago=200)
        shop.product("ONCE", 0, sold=((3, 20),), supplier=A)                   # one sale is not a pace
        shop.product("MIN", 1, min_level=5, cost=None)                         # never sold, under its minimum, never bought
        shop.product("NEG", -3, sold=STEADY, supplier=B)
        shop.product("STOP", 0, sold=STEADY, supplier=A, status="NGUNG_BAN")
    got = plan(rctx)
    lines = {x["code"]: x | {"ref": ref} for ref, g in got.items() for x in g["lines"]}
    assert set(lines) == {"LOW", "FORGOT", "MIN", "NEG"}
    # 29 sold in 30 days; 5 days to arrive + 30 to cover = 33.83, less 4 free.
    assert lines["LOW"] == {
        "ref": "NCC1", "product_id": str(low), "code": "LOW", "label": "Hàng LOW", "quantity": 30, "suggested": 30,
        "unit_cost_minor": 100_000, "line_total_minor": 3_000_000, "free": 4.0, "incoming": 0.0, "min_level": 0.0,
        "sold_30": 29.0, "lead_days": 5, "days_left": 4}
    assert lines["NEG"]["free"] == 0.0 and lines["NEG"]["quantity"] == 34  # a negative count is read as an empty shelf
    assert (lines["MIN"]["ref"], lines["MIN"]["quantity"], lines["MIN"]["line_total_minor"]) == ("-", 4, None)
    assert got["-"]["name"] is None and "0912345678" not in got["NCC2"]["name"]
    assert next(iter(got)) == "NCC2" and list(got)[-1] == "-"  # the emptiest shelf first


def test_nc_226_02_goods_used_on_service_tickets_count(rctx):
    with rctx["admin"].begin() as c:
        shop = Shop(rctx, c)
        used = shop.product("DRUM", 1)
        void = shop.product("VOID", 1)
        for pid, status in ((used, "completed"), (void, "cancelled")):
            for days in (2, 9, 16):
                t = shop.s.row("biz_service_tickets", opened_at=NOW - timedelta(days=days), status=status)
                shop.s.row("biz_service_lines", ticket_id=t, product_id=pid, quantity=3)
    assert [x["code"] for g in plan(rctx).values() for x in g["lines"]] == ["DRUM"]


def test_nc_226_03_one_case_per_supplier_then_owner_order_and_goods_in(rctx):
    with rctx["admin"].begin() as c:
        shop = Shop(rctx, c)
        one, two = shop.product("P1", 0, sold=STEADY, supplier=A), shop.product("P2", 0, sold=STEADY, supplier=A)
        shop.s.row("biz_payables", external_id="NCC1", supplier_name="Mực Việt", remaining_minor=7_000_000)
        read(c, rctx, payables=0, purchases=0)
    assert rctx["a"] in restock_p7.due_organizations(engine())
    assert (open_due(rctx), open_due(rctx)) == (1, 0)
    row = case(rctx)
    assert (row["step_key"], row["assignee_id"], row["title"]) == ("decide", rctx["owner"], "Nhập hàng Mực Việt: 2 mã sắp hết")
    client = rctx["client"]
    got = client.get(f"/org/cases/{row['id']}").json()
    assert got["restock"]["debt_minor"] == 7_000_000 and got["restock"]["total_minor"] == 6_800_000
    page = client.get("/org/restock").json()
    assert (page["fresh"], page["owed_total_minor"], len(page["cases"]), page["suppliers"][0]["count"]) == (True, 7_000_000, 1, 2)
    # A plain move cannot skip the owner's list, and only products of the list can be approved.
    assert client.post(f"/org/cases/{row['id']}/advance", json={"to_step": "order"}).status_code == 409
    assert client.post(f"/org/cases/{row['id']}/advance", json={"to_step": "receive"}).status_code in (409, 422)
    url = f"/org/cases/{row['id']}/restock"
    assert client.post(url, json={"lines": [{"product_id": str(rctx["owner"]), "quantity": 1}]}).status_code == 422
    assert client.post(url, json={"lines": [{"product_id": str(one), "quantity": 1}] * 2}).status_code == 422
    assert client.post(url, json={"lines": [{"product_id": str(one), "quantity": 0}]}).status_code == 422
    r = client.post(url, json={"lines": [{"product_id": str(one), "quantity": 10}], "note": "gọi 0912345678"})
    assert r.status_code == 200 and r.json()["total_minor"] == 1_000_000
    assert client.post(url, json={"lines": [{"product_id": str(one), "quantity": 10}]}).status_code == 409
    row = case(rctx)
    assert row["step_key"] == "order" and row["department"] == "operations"
    event = client.get(f"/org/cases/{row['id']}").json()["events"][-1]["note"]
    assert "P1 × 10" in event and "0912345678" not in event and "1.000.000" not in event
    due(rctx, row["id"])
    assert case(rctx)["step_key"] == "order"  # the purchase from before the case is not this order
    with rctx["admin"].begin() as c:
        shop.s.conn = c
        shop.purchase(one, B, quantity=9, created=datetime.now(UTC), number="ELSE")  # another supplier
    due(rctx, row["id"])
    assert case(rctx)["step_key"] == "order"
    with rctx["admin"].begin() as c:
        shop.s.conn = c
        shop.purchase(two, A, quantity=9, created=datetime.now(UTC), number="OTHER")  # not on the approved list
    due(rctx, row["id"])
    assert case(rctx)["step_key"] == "order"
    expected = TODAY + timedelta(days=12)
    with rctx["admin"].begin() as c:
        shop.s.conn = c
        po = shop.purchase(one, A, quantity=10, created=datetime.now(UTC), expected=expected, number="PO9")
    due(rctx, row["id"])
    assert case(rctx)["step_key"] == "receive"
    due(rctx, row["id"])
    assert case(rctx)["step_due_at"].astimezone(cases.VN).date() == expected + timedelta(days=1)
    with rctx["admin"].begin() as c:
        c.execute(text("UPDATE biz_purchase_orders SET status='received' WHERE id=:id"), {"id": po})
    due(rctx, row["id"])
    row = case(rctx)
    assert (row["status"], row["outcome_code"], row["outcome_amount_minor"]) == ("done", "received", None)


def test_nc_226_04_cancelled_order_goes_back_and_owner_may_skip(rctx):
    with rctx["admin"].begin() as c:
        shop = Shop(rctx, c)
        one = shop.product("P1", 0, sold=STEADY, supplier=A)
    open_due(rctx)
    row = case(rctx)
    with rctx["admin"].begin() as c:
        shop.s.conn = c
        po = shop.purchase(one, A, quantity=10, created=datetime.now(UTC))
    due(rctx, row["id"])
    assert case(rctx)["step_key"] == "receive"  # ordered in the software before the owner looked here
    with rctx["admin"].begin() as c:
        c.execute(text("UPDATE biz_purchase_orders SET status='cancelled' WHERE id=:id"), {"id": po})
    due(rctx, row["id"])
    assert case(rctx)["step_key"] == "decide"  # never approved here: back to the owner, not to the person who orders
    assert rctx["client"].post(f"/org/cases/{row['id']}/cancel", json={}).status_code == 200
    assert open_due(rctx) == 0  # rests for a week
    with rctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE cases SET closed_at = now() - interval '8 days' WHERE id=:id"), {"id": row["id"]})
    assert open_due(rctx) == 1
    row = case(rctx)
    r = rctx["client"].post(f"/org/cases/{row['id']}/advance", json={"to_step": "done", "outcome": "skipped"})
    assert r.status_code == 200 and case(rctx)["outcome_code"] == "skipped"


def test_nc_226_13_cancelled_after_approval_goes_back_to_the_order_step_once(rctx):
    with rctx["admin"].begin() as c:
        shop = Shop(rctx, c)
        one = shop.product("P1", 0, sold=STEADY, supplier=A)
    open_due(rctx)
    row = case(rctx)
    with rctx["admin"].begin() as c:  # ONE's own suggestion is not an order for anybody yet
        assert restock_p7.latest(c, row["id"])["kind"] == "suggested" and restock_p7.order_lists(c, [row["id"]]) == {}
    sent = {"lines": [{"product_id": str(one), "quantity": 10}]}
    assert sign_in(rctx).post(f"/org/cases/{row['id']}/restock", json=sent).status_code == 200
    with rctx["admin"].begin() as c:
        assert list(restock_p7.order_lists(c, [row["id"]])) == [row["id"]]
        shop.s.conn = c
        po = shop.purchase(one, A, quantity=10, created=datetime.now(UTC), number="PO7")
    due(rctx, row["id"])
    assert case(rctx)["step_key"] == "receive"
    with rctx["admin"].begin() as c:
        c.execute(text("UPDATE biz_purchase_orders SET status='cancelled' WHERE id=:id"), {"id": po})
    due(rctx, row["id"])
    assert case(rctx)["step_key"] == "order"  # approved already: the person who orders does it again
    with rctx["admin"].begin() as c:  # ordered again, the new order has not reached ONE
        c.execute(text("UPDATE cases SET step_key='receive', version=version+1 WHERE id=:id"), {"id": row["id"]})
    due(rctx, row["id"])
    assert case(rctx)["step_key"] == "receive"
    with rctx["admin"].begin() as c:
        shop.s.conn = c
        shop.purchase(one, A, quantity=10, created=datetime.now(UTC), number="PO8", status="cancelled")
    due(rctx, row["id"])
    assert case(rctx)["step_key"] == "order"  # another cancelled order is news


def test_nc_226_05_list_follows_the_stock_until_the_owner_decides(rctx):
    with rctx["admin"].begin() as c:
        shop = Shop(rctx, c)
        one = shop.product("P1", 0, sold=STEADY, supplier=A)
    open_due(rctx)
    row = case(rctx)
    shown = rctx["client"].get("/org/morning").json()["restock"]
    assert shown["total"] == 1 and shown["items"][0]["checked"] is False and shown["items"][0]["case_id"] == str(row["id"])
    due(rctx, row["id"])
    assert rctx["client"].get("/org/morning").json()["restock"]["items"][0]["id"] == shown["items"][0]["id"]  # nothing changed
    with rctx["admin"].begin() as c:
        c.execute(text("UPDATE biz_inventory SET quantity = 5 WHERE product_id=:p"), {"p": one})
    due(rctx, row["id"])
    approve = lambda item: rctx["client"].post("/org/morning/approve", json={"kind": "restock", "ids": [item]}).json()
    assert approve(shown["items"][0]["id"]) == {"done": 0, "skipped": 1}  # the list he saw is no longer the list
    now = rctx["client"].get("/org/morning").json()["restock"]["items"][0]
    assert now["lines"][0]["quantity"] == 29
    assert approve(now["id"]) == {"done": 1, "skipped": 0}
    assert case(rctx)["step_key"] == "order"
    assert approve(now["id"]) == {"done": 0, "skipped": 1}


def test_nc_226_06_enough_again_closes_and_old_stock_decides_nothing(rctx):
    with rctx["admin"].begin() as c:
        shop = Shop(rctx, c)
        one = shop.product("P1", 0, sold=STEADY, supplier=A)
    open_due(rctx)
    row = case(rctx)
    with rctx["admin"].begin() as c:
        c.execute(text("UPDATE biz_inventory SET quantity = 90 WHERE product_id=:p"), {"p": one})
        c.execute(text("UPDATE data_sources SET last_synced_at = now() - interval '30 hours' WHERE id=:s"), {"s": shop.s.source})
    due(rctx, row["id"])
    assert case(rctx)["status"] == "open"
    assert rctx["client"].get("/org/restock").json()["fresh"] is False
    with rctx["admin"].begin() as c:
        c.execute(text("UPDATE data_sources SET last_synced_at = now() WHERE id=:s"), {"s": shop.s.source})
    due(rctx, row["id"])
    assert (case(rctx)["status"], case(rctx)["outcome_code"]) == ("done", "not_needed")
    with rctx["admin"].begin() as c:
        c.execute(text("UPDATE biz_inventory SET quantity = 0 WHERE product_id=:p"), {"p": one})
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE cases SET closed_at = now() - interval '9 days' WHERE id=:id"), {"id": row["id"]})
        c.execute(text("UPDATE data_sources SET last_synced_at = now() - interval '30 hours' WHERE id=:s"), {"s": shop.s.source})
    assert open_due(rctx) == 0


def test_nc_226_11_rest_after_a_case(rctx):
    with rctx["admin"].begin() as c:
        Shop(rctx, c).product("P1", 0, sold=STEADY, supplier=A)
    for outcome, days, opened in (("received", 1, 0), ("received", 3, 1), ("not_needed", 1, 0), ("not_needed", 3, 1),
                                  ("skipped", 3, 0), ("skipped", 8, 1)):
        clean(rctx, ("case_events", "restock_lists", "cases"))
        open_due(rctx)
        with rctx["admin"].begin() as c:
            c.execute(text("SET LOCAL session_replication_role = replica"))
            c.execute(text("""UPDATE cases SET status='done', step_due_at=NULL, next_check_at=NULL, outcome_code=:o,
              closed_at = now() - make_interval(days => :d) WHERE organization_id=:a"""), {"a": rctx["a"], "o": outcome, "d": days})
        assert open_due(rctx) == opened, (outcome, days)


def test_nc_226_12_who_may_and_what_the_person_who_orders_sees(rctx):
    with rctx["admin"].begin() as c:
        shop = Shop(rctx, c)
        products = [shop.product(f"CODE-{n:02}-" + "X" * 40, 0, sold=STEADY, supplier=A) for n in range(restock_p7.MAX_LINES)]
        shop.s.row("biz_payables", external_id="NCC1", supplier_name="Mực Việt", remaining_minor=7_654_321)
        read(c, rctx, payables=0)
    open_due(rctx)
    row = case(rctx)
    url, sent = f"/org/cases/{row['id']}/restock", {"lines": [{"product_id": str(p), "quantity": 7} for p in products[1:]],
                                                    "note": "Lấy hàng hộp mới"}
    for role, page in (("viewer", 403), ("operator", 403), ("admin", 200)):
        client = as_role(rctx, role)
        assert (client.get("/org/restock").status_code, client.post(url, json=sent).status_code) == (page, 403), role
    assert sign_in(rctx).post(url, json=sent).status_code == 200
    with rctx["admin"].begin() as c:
        c.execute(text("UPDATE cases SET assignee_type='user', assignee_id=:v, version=version+1 WHERE id=:id"),
                  {"v": rctx["viewer"], "id": row["id"]})
    staff = as_role(rctx, "operator")
    (mine,) = staff.get("/org/my/cases").json()["cases"]
    assert mine["title"] == "Nhập hàng Mực Việt: 29 mã" and mine["restock"]["note"] == "Lấy hàng hộp mới"
    assert [x["quantity"] for x in mine["restock"]["lines"]] == [7] * 29
    assert set(mine["restock"]) == {"supplier_name", "note", "lines"}
    assert set(mine["restock"]["lines"][0]) == {"product_id", "code", "label", "quantity"}
    one = staff.get(f"/org/my/cases/{row['id']}").json()
    assert one["restock"] == mine["restock"] and "Lấy hàng hộp mới" in one["events"][-1]["note"]
    assert "7654321" not in str(one) + str(mine) and "100000" not in str(one) + str(mine)


def test_nc_226_07_caps_and_other_organizations(rctx):
    with rctx["admin"].begin() as c:
        shop = Shop(rctx, c)
        for n in range(restock_p7.MAX_OPEN + 2):
            shop.product(f"P{n}", 0, min_level=2, supplier=(f"S{n}", f"NCC {n}"))
        for n in range(restock_p7.MAX_LINES + 3):
            shop.product(f"Q{n:02}", 0, sold=STEADY, supplier=A)
    assert (open_due(rctx), open_due(rctx)) == (restock_p7.MAX_OPEN, 0)
    with rctx["admin"].connect() as c:
        assert c.scalar(text("SELECT max(jsonb_array_length(lines)) FROM restock_lists")) == restock_p7.MAX_LINES
    with tenant_transaction(engine(), TenantContext(rctx["b"])) as c:
        assert restock_p7.plan(c) == {} and c.scalar(text("SELECT count(*) FROM restock_lists")) == 0


# ---- reading the app ----------------------------------------------------------------------------------------------

def rows(ctx, table):
    with ctx["admin"].connect() as c:
        return c.execute(text(f"SELECT * FROM {table} WHERE organization_id=:a ORDER BY external_id"), ctx).mappings().all()


def last_run(ctx, source, app, private):
    run(ctx, source, app, private)
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM sync_runs WHERE source_id=:s ORDER BY created_at DESC, id LIMIT 1"),
                         {"s": source["id"]}).mappings().one()


SUPPLIERS = [{"external_id": "NCC1", "name": "Mực Việt 0912345678", "tax_code": "0312345678", "active": True}]
PO = {"external_id": "9", "number": "DM-9", "supplier_external_id": "NCC1", "order_date": "2026-12-01", "expected_date": "2026-12-08",
      "status_raw": "NHAN_MOT_PHAN", "total_with_vat": 1_080_000, "created_at": "2026-12-01T08:00:00+07:00",
      "lines": [{"external_id": "91", "line_no": 1, "product_external_id": "SP01", "quantity": "10", "unit_cost": 100_000,
                 "received_qty": "4"}],
      "receipts": [{"external_id": "5", "date": "2026-12-03", "voided_at": "2026-12-03T10:00:00+07:00"},
                   {"external_id": "6", "date": "2026-12-05", "voided_at": None}]}
PURCHASING = {"/one/v1/suppliers": SUPPLIERS,
              "/one/v1/purchase-orders": [PO, PO | {"external_id": "1", "order_date": "2024-01-01", "status_raw": "DA_NHAN"}],
              "/one/v1/payables": [{"external_id": "NCC1", "supplier_external_id": "NCC1", "remaining": -5000}]}


def test_nc_226_08_purchasing_comes_with_the_stock_source(sctx, keys):
    run(sctx, add(sctx, body("products", mode="primary")), None, keys)
    source = add(sctx, body("inventory", mode="primary"))
    app = FakeApp(data=PURCHASING)
    assert last_run(sctx, source, app, keys)["status"] == "succeeded"
    (po,) = rows(sctx, "biz_purchase_orders")
    assert (po["number"], po["status"], po["supplier_ref"], str(po["first_receipt_on"]), po["total_minor"]) == (
        "DM-9", "partial", "NCC1", "2026-12-05", 1_080_000)
    assert po["supplier_name"].startswith("Mực Việt") and "0912345678" not in po["supplier_name"]
    (line,) = rows(sctx, "biz_purchase_lines")
    assert (line["quantity"], line["received"], line["product_id"] is not None) == (10, 4, True)
    assert rows(sctx, "biz_payables")[0]["remaining_minor"] == -5000
    stock = {r["external_id"]: r for r in rows(sctx, "biz_inventory")}
    assert (stock["SP01@K1"]["reserved"], stock["SP01@K1"]["min_level"]) == (2, 0)
    # The key loses the finance scope: the stock is still read and what ONE holds stays.
    app.status = {"/one/v1/purchase-orders": 403, "/one/v1/payables": 404}
    result = last_run(sctx, source, app, keys)
    assert result["status"] == "succeeded" and result["skip_reasons"] == {"purchases_unread": 1, "payables_unread": 1}
    assert len(rows(sctx, "biz_purchase_orders")) == 1 and len(rows(sctx, "biz_payables")) == 1
    # A slow or broken connection on any of these paths does not stop the stock either (review #472 M1).
    plain = app.handler
    for path in PURCHASING:
        def slow(request, path=path):
            if request.url.path == path:
                raise httpx.ReadTimeout("slow", request=request)
            return plain(request)
        app.status, app.handler = {}, slow
        result = last_run(sctx, source, app, keys)
        assert result["status"] == "succeeded" and result["rows_written"] > 0, path
        assert len(rows(sctx, "biz_purchase_orders")) == 1 and len(rows(sctx, "biz_payables")) == 1
    app.handler = plain
    # Most of a read unusable: nothing ONE holds is removed on its word.
    app.data["/one/v1/purchase-orders"] = [PO | {"external_id": "12"}] + [PO | {"external_id": None}] * 2
    run(sctx, source, app, keys)
    assert [r["external_id"] for r in rows(sctx, "biz_purchase_orders")] == ["12", "9"]
    # A purchase the app no longer lists goes, with its lines.
    app.status, app.data["/one/v1/purchase-orders"] = {}, [PO | {"external_id": "10", "lines": []}]
    run(sctx, source, app, keys)
    assert [r["external_id"] for r in rows(sctx, "biz_purchase_orders")] == ["10"] and rows(sctx, "biz_purchase_lines") == []


def test_nc_226_09_compare_mode_and_bad_rows(sctx, keys):
    app = FakeApp(data=PURCHASING)
    run(sctx, add(sctx, body("inventory")), app, keys)  # compare mode reads the stock only
    assert not [r for r in app.requests if r.url.path in PURCHASING] and rows(sctx, "biz_purchase_orders") == []
    primary = add(sctx, body("inventory", mode="primary"))
    app.data["/one/v1/purchase-orders"] = [PO, PO | {"external_id": "11", "expected_date": "someday"}]
    app.data["/one/v1/inventory"] = [app.data["/one/v1/inventory"][0] | {"reserved": "-1"}]
    result = last_run(sctx, primary, app, keys)
    assert result["status"] == "succeeded" and result["skip_reasons"] == {"purchases_bad_date": 1}
    assert [r["external_id"] for r in rows(sctx, "biz_purchase_orders")] == ["9"]
    assert rows(sctx, "biz_inventory")[0]["reserved"] is None


def test_nc_226_10_ticket_goods(sctx, keys):
    run(sctx, add(sctx, body("products", mode="primary")), None, keys)
    source, app = add(sctx, body("service_tickets", mode="primary")), FakeApp()
    lines = [{"line_no": 1, "kind": "HANG", "product_external_id": "SP01", "quantity": "2", "unit_price": 1, "line_total": 2},
             {"line_no": 2, "kind": "CONG", "product_external_id": None, "quantity": "1", "unit_price": 1, "line_total": 1}]
    app.data["/one/v1/service-tickets"] = [app.data["/one/v1/service-tickets"][0] | {"lines": lines}]
    run(sctx, source, app, keys)
    (line,) = rows(sctx, "biz_service_lines")
    assert (line["external_id"], line["quantity"], line["product_id"] is not None) == ("501:1", 2, True)
    app.data["/one/v1/service-tickets"] = [app.data["/one/v1/service-tickets"][0] | {"lines": []}]
    run(sctx, source, app, keys)
    assert rows(sctx, "biz_service_lines") == []
    assert thanhduc_api.PURCHASE_STATUS["DA_HUY"] == "cancelled"


def test_nc_226_30_old_purchase_orders_open_nothing(rctx):
    """Goods ordered since would be proposed again (review PR #476 M2)."""
    with rctx["admin"].begin() as c:
        Shop(rctx, c).product("P1", 0, sold=STEADY, supplier=A)
        read(c, rctx, purchases=30, payables=30)
    assert open_due(rctx) == 0
    page = rctx["client"].get("/org/restock").json()
    assert page["fresh"] is False and page["owed_total_minor"] == 0
    with rctx["admin"].begin() as c:
        read(c, rctx, purchases=0)
    assert open_due(rctx) == 1
    assert rctx["client"].get(f"/org/cases/{case(rctx)['id']}").json()["restock"]["debt_minor"] is None

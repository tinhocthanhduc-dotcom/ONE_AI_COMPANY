"""ONE-170: the shop's own stock book (kiểm kho, nhập hàng, điều chỉnh) and its alerts (hết, sắp hết, bán chậm)."""
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
import stock
from sqlalchemy import text
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import VN, Seed, mctx  # noqa: F401  (fixture)


@pytest.fixture
def sctx(mctx):  # noqa: F811
    yield mctx
    with mctx["admin"].begin() as c:
        # Superuser-only teardown of the append-only table in the isolated test database.
        c.execute(text("DELETE FROM stock_moves WHERE organization_id IN (:a, :b)"), mctx)


def today():
    return datetime.now(VN).date()


def at(day, hour=10):
    return datetime(day.year, day.month, day.day, hour, tzinfo=VN)


def sell(ctx, sku, qty, day, status="completed", name="Sản phẩm"):
    with ctx["admin"].begin() as c:
        s = Seed(c, ctx["a"], ctx["owner"], synced=datetime.now(UTC))
        p = c.scalar(text("SELECT id FROM biz_products WHERE organization_id = :a AND code = :sku"),
                     {"a": ctx["a"], "sku": sku}) or s.row("biz_products", name=name, code=sku)
        o = s.row("biz_orders", ordered_at=at(day), status=status, total_minor=100_000 * qty)
        s.row("biz_order_lines", order_id=o, product_id=p, quantity=qty, unit_price_minor=100_000,
              line_total_minor=100_000 * qty)


def moves(ctx, kind, lines, day=None, note=""):
    return ctx["client"].post("/org/stock/moves", json={
        "kind": kind, "moved_on": (day or today()).isoformat(), "note": note, "lines": lines})


def by_sku(ctx):
    r = ctx["client"].get("/org/stock")
    assert r.status_code == 200, r.text
    return r.json(), {i["sku"]: i for i in r.json()["items"]}


def test_stock_count_receipts_and_sales_after_the_count(sctx):
    d = today()
    # Sold before the count: already reflected in the count, not taken off again.
    sell(sctx, "A1", 5, d - timedelta(days=20))
    assert moves(sctx, "count", [{"sku": "A1", "name": "Áo thun", "quantity": 40, "unit_cost_minor": 50_000}],
                 d - timedelta(days=15)).status_code == 201
    assert moves(sctx, "receive", [{"sku": "A1", "quantity": 20, "unit_cost_minor": 80_000}],
                 d - timedelta(days=10), "Nhập lô 2").status_code == 201
    assert moves(sctx, "adjust", [{"sku": "A1", "quantity": -2}], d - timedelta(days=5), "Hỏng").status_code == 201
    sell(sctx, "A1", 3, d - timedelta(days=4))
    sell(sctx, "A1", 4, d - timedelta(days=3), status="cancelled")  # not a sale
    sell(sctx, "A1", 1, d - timedelta(days=2), status="returned")   # came back
    body, items = by_sku(sctx)
    a1 = items["A1"]
    assert a1["on_hand"] == 40 + 20 - 2 - 3
    assert a1["sold_30d"] == 5 + 3 and a1["name"] == "Áo thun"
    # Weighted cost of the count and the receipt: (40 x 50.000 + 20 x 80.000) / 60 = 60.000.
    assert a1["unit_cost_minor"] == 60_000 and a1["stock_value_minor"] == 55 * 60_000
    assert a1["last_count_on"] == (d - timedelta(days=15)).isoformat() and a1["counted"] is True
    assert body["summary"]["stock_value_minor"] == 55 * 60_000
    # Audit keeps the kind and the size of the batch, never the SKU or the note.
    with sctx["admin"].connect() as c:
        meta = c.execute(text("""SELECT metadata FROM audit_events WHERE organization_id = :a AND action = 'stock.moves'
          ORDER BY created_at"""), sctx).scalars().all()
    assert [m["kind"] for m in meta] == ["count", "receive", "adjust"]
    assert "A1" not in str(meta) and "Hỏng" not in str(meta)
    assert [b["kind"] for b in body["recent"]] == ["adjust", "receive", "count"]


def test_count_holds_at_the_end_of_its_day(sctx):
    """Review #363 Low: a count includes the sales of its own day; moves of that day entered after it add to it."""
    d = today()
    count_day = d - timedelta(days=6)
    sell(sctx, "B1", 4, count_day)                      # same day as the count: already in the count
    assert moves(sctx, "count", [{"sku": "B1", "quantity": 30}], count_day).status_code == 201
    assert moves(sctx, "receive", [{"sku": "B1", "quantity": 5, "unit_cost_minor": 10_000}],
                 count_day).status_code == 201         # same day, entered after the count: added
    sell(sctx, "B1", 2, count_day + timedelta(days=1))  # next day: taken off
    _, items = by_sku(sctx)
    assert items["B1"]["on_hand"] == 30 + 5 - 2
    # A newer count of the same day replaces the earlier count and the receipt before it.
    assert moves(sctx, "count", [{"sku": "B1", "quantity": 33}], count_day).status_code == 201
    _, items = by_sku(sctx)
    assert items["B1"]["on_hand"] == 33 - 2


def test_alerts_out_low_slow_and_ok(sctx):
    d = today()
    old = d - timedelta(days=60)
    moves(sctx, "count", [{"sku": "OUT", "quantity": 1}, {"sku": "LOW", "quantity": 15}, {"sku": "SLOW", "quantity": 50},
                          {"sku": "OK", "quantity": 100}, {"sku": "NEW", "quantity": 10}], old)
    sell(sctx, "OUT", 1, d - timedelta(days=1))
    for i in range(12):  # LOW: 12 sold in 30 days, 3 left -> 7 days at 0,4 a day
        sell(sctx, "LOW", 1, d - timedelta(days=i))
    for i in range(30):  # OK: 30 sold in 30 days, 70 left -> 70 days
        sell(sctx, "OK", 1, d - timedelta(days=i))
    sell(sctx, "SLOW", 1, d - timedelta(days=45))  # nothing in the last 30 days
    moves(sctx, "receive", [{"sku": "FRESH", "quantity": 5}], d - timedelta(days=3))  # too new to be slow
    _, items = by_sku(sctx)
    assert items["OUT"]["flag"] == "out" and items["OUT"]["on_hand"] == 0
    assert items["LOW"]["on_hand"] == 3 and items["LOW"]["days_left"] == 7 and items["LOW"]["flag"] == "low"
    assert items["OK"]["days_left"] == 70 and items["OK"]["flag"] == "ok"
    assert items["SLOW"]["flag"] == "slow" and items["SLOW"]["days_left"] is None
    assert items["NEW"]["flag"] == "slow"  # 60 days, never sold
    assert items["FRESH"]["flag"] == "ok"


def test_low_stock_from_pace():
    d = datetime(2026, 12, 17).date()
    count = {"kind": "count", "quantity": Decimal(10), "unit_cost_minor": None, "moved_on": d - timedelta(days=40),
             "created_at": None, "name": "x"}
    sold = [(at(d - timedelta(days=i)), d - timedelta(days=i), Decimal(1)) for i in range(8)]  # 8 in 30 days -> 7 days
    item = stock.item("X", [count], sold, None, d)
    assert item["on_hand"] == 2 and item["days_left"] == 7 and item["flag"] == "low"


def test_moves_are_validated_and_append_only(sctx):
    d = today()
    bad = [
        ("count", [{"sku": "A", "quantity": -1}]),
        ("receive", [{"sku": "A", "quantity": 0}]),
        ("adjust", [{"sku": "A", "quantity": 0}]),
        ("adjust", [{"sku": "A", "quantity": -1, "unit_cost_minor": 5}]),
        ("count", [{"sku": "A", "quantity": 1}, {"sku": "A", "quantity": 2}]),
        ("count", [{"sku": " ", "quantity": 1}]),
        ("count", []),
        ("count", [{"sku": f"S{i}", "quantity": 1} for i in range(501)]),
        ("lend", [{"sku": "A", "quantity": 1}]),
    ]
    for kind, lines in bad:
        assert moves(sctx, kind, lines).status_code == 422, (kind, lines[:2])
    assert moves(sctx, "count", [{"sku": "A", "quantity": 1}], d + timedelta(days=1)).status_code == 422
    assert moves(sctx, "count", [{"sku": "  A  b ", "quantity": 1.5}]).status_code == 201
    _, items = by_sku(sctx)
    assert items["A b"]["on_hand"] == 1.5
    # The app role may only add rows; the table trigger also refuses changes from the owner role.
    with sctx["admin"].connect() as c:
        c.execute(text("SELECT set_config('app.organization_id', :a, false)"), {"a": str(sctx["a"])})
        for role, sql in (("one_app", "UPDATE stock_moves SET quantity = 9"), ("one_app", "DELETE FROM stock_moves"),
                          ("one_owner", "UPDATE stock_moves SET quantity = 9")):
            c.execute(text(f"SET ROLE {role}"))
            with pytest.raises(Exception, match="permission denied|append-only"):
                c.execute(text(sql))
            c.rollback()
            c.execute(text("SELECT set_config('app.organization_id', :a, false)"), {"a": str(sctx["a"])})


def test_stock_is_admin_only_and_tenant_isolated(sctx):
    assert moves(sctx, "count", [{"sku": "A", "quantity": 3}]).status_code == 201
    viewer = sign_in(sctx, "viewer")
    assert viewer.get("/org/stock").status_code == 403
    assert moves(sctx, "count", [{"sku": "B", "quantity": 1}]).status_code == 403
    with sctx["admin"].connect() as c:
        c.execute(text("SELECT set_config('app.organization_id', :b, false)"), {"b": str(sctx["b"])})
        c.execute(text("SET ROLE one_app"))
        assert c.scalar(text("SELECT count(*) FROM stock_moves")) == 0
        c.execute(text("RESET ROLE"))

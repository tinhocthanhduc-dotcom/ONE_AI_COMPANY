"""ONE-180: edit a SKU on the stock list (name, stock on hand, cost, selling price)."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import profit
import pytest
import stock
from sqlalchemy import text
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import mctx  # noqa: F401  (fixture)
from test_stock170 import by_sku, moves, sell, today


@pytest.fixture
def ectx(mctx):  # noqa: F811
    yield mctx
    with mctx["admin"].begin() as c:
        # Superuser-only teardown of the append-only stock book in the isolated test database.
        c.execute(text("DELETE FROM stock_moves WHERE organization_id IN (:a, :b)"), mctx)
        c.execute(text("DELETE FROM stock_items WHERE organization_id IN (:a, :b)"), mctx)


def edit(ctx, **body):
    return ctx["client"].post("/org/stock/items", json=body)


def test_edit_on_the_list_sets_stock_cost_name_and_price(ectx):
    d = today()
    assert moves(ectx, "count", [{"sku": "A1", "name": "Áo", "quantity": 10, "unit_cost_minor": 50_000}],
                 d - timedelta(days=5)).status_code == 201
    sell(ectx, "A1", 2, d - timedelta(days=2))
    _, items = by_sku(ectx)
    assert items["A1"]["on_hand"] == 8
    # Stock on hand: a count dated today with the new number.
    r = edit(ectx, sku="A1", on_hand=20)
    assert r.status_code == 200 and r.json()["changed"] == ["on_hand"] and r.json()["item"]["on_hand"] == 20
    # Cost alone: a count of the current stock with the new cost, which becomes the cost (not averaged in).
    r = edit(ectx, sku="A1", unit_cost_minor=60_000)
    assert r.json()["changed"] == ["unit_cost"] and r.json()["item"]["on_hand"] == 20
    assert r.json()["item"]["unit_cost_minor"] == 60_000
    # A receipt after it is weighted with that cost: (20 x 60.000 + 10 x 90.000) / 30 = 70.000.
    assert moves(ectx, "receive", [{"sku": "A1", "quantity": 10, "unit_cost_minor": 90_000}]).status_code == 201
    _, items = by_sku(ectx)
    assert items["A1"]["unit_cost_minor"] == 70_000 and items["A1"]["on_hand"] == 30
    # Name and selling price are settings; a price under cost is flagged.
    r = edit(ectx, sku="A1", name="  Áo thun   đen ", sale_price_minor=65_000)
    assert sorted(r.json()["changed"]) == ["name", "sale_price"]
    body, items = by_sku(ectx)
    a1 = items["A1"]
    assert a1["name"] == "Áo thun đen" and a1["sale_price_minor"] == 65_000
    assert a1["margin_minor"] == -5_000 and a1["below_cost"] is True and body["summary"]["below_cost"] == 1
    # Clearing the price; the name stays.
    edit(ectx, sku="A1", sale_price_minor=None)
    _, items = by_sku(ectx)
    assert items["A1"]["sale_price_minor"] is None and items["A1"]["name"] == "Áo thun đen"
    # Nothing changed: no new move.
    with ectx["admin"].connect() as c:
        before = c.scalar(text("SELECT count(*) FROM stock_moves WHERE organization_id = :a"), ectx)
    assert edit(ectx, sku="A1", on_hand=30).json()["changed"] == []
    with ectx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM stock_moves WHERE organization_id = :a"), ectx) == before
        meta = c.execute(text("""SELECT metadata FROM audit_events WHERE organization_id = :a AND action = 'stock.item'
          ORDER BY created_at"""), ectx).scalars().all()
    assert [m["fields"] for m in meta][:2] == [["on_hand"], ["unit_cost"]]
    assert "Áo" not in str(meta) and "65000" not in str(meta)


def test_new_sku_from_the_list_and_validation(ectx):
    r = edit(ectx, sku="NEW-1", name="Mới", on_hand=5, unit_cost_minor=10_000, sale_price_minor=15_000)
    assert r.status_code == 200
    item = r.json()["item"]
    assert (item["on_hand"], item["unit_cost_minor"], item["sale_price_minor"], item["margin_minor"]) == (5, 10_000, 15_000, 5_000)
    # A price alone puts a SKU on the list even before any stock.
    assert edit(ectx, sku="ONLY-PRICE", sale_price_minor=1_000).status_code == 200
    _, items = by_sku(ectx)
    assert "ONLY-PRICE" in items and items["ONLY-PRICE"]["on_hand"] == 0
    for bad in ({"sku": "A"}, {"sku": " ", "on_hand": 1}, {"sku": "A", "on_hand": -1},
                {"sku": "A", "unit_cost_minor": 1.5}, {"sku": "A", "other": 1}):
        assert edit(ectx, **bad).status_code == 422, bad
    # Cost alone on a SKU sold below zero needs the stock on hand too.
    sell(ectx, "NEG", 3, today())
    assert edit(ectx, sku="NEG", unit_cost_minor=5_000).status_code == 422
    assert edit(ectx, sku="NEG", on_hand=4, unit_cost_minor=5_000).status_code == 200


def test_count_today_holds_from_when_it_was_entered(ectx):
    """An edit today must not swallow today's later sales (a past-dated count still holds to the end of its day)."""
    d = today()
    noon = datetime.combine(d, datetime.min.time(), ZoneInfo("Asia/Ho_Chi_Minh")).replace(hour=12)  # not the clock: 23:59 failed
    # The count was entered an hour ago; one sale came before it, one after.
    item_moves = [{"kind": "count", "quantity": 10, "unit_cost_minor": None, "moved_on": d, "name": "",
                   "created_at": noon - timedelta(hours=1)}]
    sold = [(noon - timedelta(hours=2), d, 1), (noon - timedelta(minutes=5), d, 2)]
    assert stock.item("T1", item_moves, sold, None, d)["on_hand"] == 8
    # Dated yesterday, the same count holds to the end of that day: yesterday's sales are already in it.
    past = [dict(item_moves[0], moved_on=d - timedelta(days=1), created_at=noon)]
    sold = [(noon - timedelta(days=1, minutes=-1), d - timedelta(days=1), 1)]
    assert stock.item("T1", past, sold, None, d)["on_hand"] == 10
    # Entered on its own (past) day at 10:00: a sale that day at 15:00 still comes off (review #376 L2).
    entered = datetime.combine(d - timedelta(days=1), datetime.min.time(), ZoneInfo("Asia/Ho_Chi_Minh")).replace(hour=10)
    same_day = [dict(item_moves[0], moved_on=d - timedelta(days=1), created_at=entered)]
    sold = [(entered.replace(hour=9), d - timedelta(days=1), 1), (entered.replace(hour=15), d - timedelta(days=1), 2)]
    assert stock.item("T1", same_day, sold, None, d)["on_hand"] == 8


def test_edit_is_admin_only_and_tenant_isolated(ectx):
    assert edit(ectx, sku="ISO", sale_price_minor=5).status_code == 200
    viewer = sign_in(ectx, "viewer")
    assert viewer.post("/org/stock/items", json={"sku": "A", "on_hand": 1}).status_code == 403
    with ectx["admin"].connect() as c:
        c.execute(text("SELECT set_config('app.organization_id', :b, false)"), {"b": str(ectx["b"])})
        c.execute(text("SET ROLE one_app"))
        assert c.scalar(text("SELECT count(*) FROM stock_items")) == 0
        with pytest.raises(Exception, match="permission denied"):
            c.execute(text("DELETE FROM stock_items"))
        c.rollback()


def test_profit_uses_the_stock_page_cost(ectx):
    """Review #376 L1: Lãi thật and Kho hàng take the cost by the same rule (stock.cost_of)."""
    d = today()
    assert moves(ectx, "receive", [{"sku": "C1", "quantity": 10, "unit_cost_minor": 100_000}],
                 d - timedelta(days=3)).status_code == 201
    edit(ectx, sku="C1", unit_cost_minor=60_000)          # cost set on the list: the old receipt no longer counts
    assert moves(ectx, "receive", [{"sku": "C1", "quantity": 10, "unit_cost_minor": 80_000}]).status_code == 201
    _, items = by_sku(ectx)
    assert items["C1"]["unit_cost_minor"] == 70_000
    with ectx["admin"].connect() as c:
        c.execute(text("SELECT set_config('app.organization_id', :a, false)"), {"a": str(ectx["a"])})
        c.execute(text("SET ROLE one_app"))
        assert profit.unit_costs(c)["C1"] == items["C1"]["unit_cost_minor"]
        c.execute(text("RESET ROLE"))

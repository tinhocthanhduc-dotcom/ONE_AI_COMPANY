"""ONE-096: contracts with customers (5 kinds), schedule items, progress and alerts; admin+ only."""
from datetime import UTC, date, datetime, timedelta

import contracts
import kpis
import pytest
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import Seed, mctx, seed_b  # noqa: F401  (fixture)
from test_ledger import as_role

TODAY = kpis.today_in("Asia/Ho_Chi_Minh")


@pytest.fixture
def kctx(mctx):  # noqa: F811
    yield mctx
    with mctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("contract_items", "contracts"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), mctx)


def create(client, **body):
    r = client.post("/org/contracts", json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def listed(client, status="active"):
    r = client.get("/org/contracts", params={"status": status})
    assert r.status_code == 200, r.text
    return r.json()


def one(body, cid):
    return next(c for c in body["contracts"] if c["id"] == cid)


def test_nc_096_01_sale_items_paid_overdue_and_done(kctx):
    client = kctx["client"]
    past, soon = (TODAY - timedelta(days=3)).isoformat(), (TODAY + timedelta(days=10)).isoformat()
    cid = create(client, kind="sale", title="Bán 10 máy in", code="HD-01", customer_name="Công ty\u200b Phúc An",
                 value_minor=50_000_000, starts_on=TODAY.isoformat(), ends_on=soon, items=[
                     {"kind": "payment", "title": "Đặt cọc", "due_on": past, "amount_minor": 20_000_000},
                     {"kind": "delivery", "title": "Giao đợt 1", "due_on": past},
                     {"kind": "payment", "title": "Thanh toán còn lại", "due_on": soon, "amount_minor": 30_000_000}])
    c = one(listed(client), cid)
    assert c["customer_name"] == "Công ty Phúc An" and c["kind"] == "sale"
    p = c["progress"]
    assert (p["paid_minor"], p["unpaid_minor"], p["paid_percent"], p["overdue"]) == (0, 50_000_000, 0, 2)
    assert set(p["alerts"]) == {"overdue", "expiring"}
    deposit = next(i for i in c["items"] if i["title"] == "Đặt cọc")
    r = client.post(f"/org/contracts/{cid}/items/{deposit['id']}/done", json={"done": True})
    assert r.status_code == 200, r.text
    p = one(listed(client), cid)["progress"]
    assert (p["paid_minor"], p["paid_percent"], p["overdue"], p["work_done"], p["work_total"]) == (20_000_000, 40, 1, 0, 1)
    body = listed(client)
    assert body["alerts"] == {"overdue": 1, "expiring": 1, "behind": 0}
    # Closing the contract: no more alerts, listed under done.
    assert client.post(f"/org/contracts/{cid}", json={"status": "done"}).status_code == 200
    assert listed(client)["contracts"] == [] and one(listed(client, "done"), cid)["progress"]["alerts"] == []
    with kctx["admin"].begin() as conn:
        meta = conn.execute(text("""SELECT action, metadata::text FROM audit_events
          WHERE organization_id = :a AND action LIKE 'contract.%' ORDER BY created_at"""), kctx).all()
    assert [m[0] for m in meta] == ["contract.create", "contract.item_done", "contract.change"]
    assert "Phúc An" not in str(meta) and "Đặt cọc" not in str(meta)  # ids and amounts only


def test_nc_096_02_service_schedule_split_and_rental(kctx):
    client = kctx["client"]
    start = date(2026, 1, 31)
    cid = create(client, kind="service", title="Bảo trì máy in 2026", value_minor=1_000_001, starts_on=start.isoformat(),
                 ends_on="2026-12-31", schedule={"every_months": 1, "count": 12})
    c = one(listed(client, "all"), cid)
    pay = [i for i in c["items"] if i["kind"] == "payment"]
    work = [i for i in c["items"] if i["kind"] == "delivery"]
    assert len(pay) == len(work) == 12
    assert [i["amount_minor"] for i in pay] == [83_333] * 11 + [83_338]
    assert pay[1]["due_on"] == "2026-02-28" and pay[2]["due_on"] == "2026-03-31"  # month end kept
    rid = create(client, kind="rental", title="Thuê máy photocopy", value_minor=600, starts_on="2026-01-01",
                 schedule={"every_months": 3, "count": 4})
    items = one(listed(client, "all"), rid)["items"]
    assert [i["due_on"] for i in items] == ["2026-01-01", "2026-04-01", "2026-07-01", "2026-10-01"]
    assert all(i["kind"] == "payment" for i in items)
    for bad in ({"kind": "sale", "schedule": {"every_months": 1, "count": 2}},
                {"kind": "service", "schedule": {"every_months": 1, "count": 61}},
                {"kind": "service", "schedule": {"every_months": 13, "count": 2}},
                {"kind": "loan"}, {"kind": "sale", "ends_on": "2025-12-31"}, {"kind": "sale", "title": "   "},
                {"kind": "sale", "value_minor": -1}, {"kind": "sale", "customer_code": "KHONG-CO"}):
        body = {"title": "x", "value_minor": 1, "starts_on": "2026-01-01"} | bad
        assert client.post("/org/contracts", json=body).status_code == 422, bad


def test_nc_096_03_framework_progress_from_orders_and_tenant(kctx):
    seed_b(kctx)
    start = TODAY - timedelta(days=50)
    with kctx["admin"].begin() as conn:
        s = Seed(conn, kctx["a"], kctx["owner"], synced=datetime.now(UTC))
        cust = s.row("biz_customers", display_name="Trường Hòa Bình", code="KH-77")
        other = s.row("biz_customers", display_name="Khách khác", code="KH-78")
        when = datetime.combine(start + timedelta(days=5), datetime.min.time(), UTC) + timedelta(hours=3)
        s.row("biz_orders", customer_id=cust, ordered_at=when, total_minor=10_000_000)
        s.row("biz_orders", customer_id=cust, ordered_at=when, total_minor=9_000_000, status="Đã hủy")
        s.row("biz_orders", customer_id=other, ordered_at=when, total_minor=7_000_000)
        s.row("biz_orders", customer_id=cust, ordered_at=when - timedelta(days=30), total_minor=5_000_000)  # before start
    client = kctx["client"]
    cid = create(client, kind="framework", title="Cung cấp vật tư năm", customer_code="KH-77", value_minor=100_000_000,
                 starts_on=start.isoformat(), ends_on=(start + timedelta(days=100)).isoformat())
    c = one(listed(client), cid)
    assert c["customer_name"] == "Trường Hòa Bình" and c["customer_id"]
    p = c["progress"]
    assert (p["actual_minor"], p["actual_percent"]) == (10_000_000, 10)
    assert p["expected_minor"] == 100_000_000 * 50 // 100
    assert "behind" in p["alerts"] and listed(client)["alerts"]["behind"] == 1
    # Row-level security: in tenant B's transaction (application role) A's contracts and items do not exist.
    with tenant_transaction(engine(), TenantContext(kctx["b"])) as conn:
        assert conn.scalar(text("SELECT count(*) FROM contracts")) == 0
        assert conn.scalar(text("SELECT count(*) FROM contract_items")) == 0
        assert contracts.list_contracts(conn, "all", TODAY)["contracts"] == []


def test_nc_096_04_access_and_no_delete(kctx):
    for role in ("viewer", "operator"):
        client = as_role(kctx, role)
        assert client.get("/org/contracts").status_code == 403, role
        assert client.post("/org/contracts", json={"kind": "sale", "title": "x", "value_minor": 1,
                                                   "starts_on": "2026-01-01"}).status_code == 403, role
    client = sign_in(kctx)
    cid = create(client, kind="project", title="Lắp đặt mạng", value_minor=30, starts_on="2026-01-01",
                 items=[{"kind": "milestone", "title": "Nghiệm thu", "due_on": "2026-02-01", "amount_minor": 30}])
    assert client.get("/org/contracts", params={"status": "x"}).status_code == 422
    assert client.post(f"/org/contracts/{cid}", json={}).status_code == 422
    assert client.post(f"/org/contracts/{cid}", json={"ends_on": "2025-01-01"}).status_code == 422
    assert client.post("/org/contracts/3e18aa97-3a6a-40eb-8343-0e7a1f2d6b23", json={"status": "done"}).status_code == 404
    with pytest.raises(DBAPIError), kctx["admin"].begin() as conn:
        conn.execute(text("DELETE FROM contracts WHERE id = :id"), {"id": cid})


def test_nc_096_05_pure_rules():
    assert contracts.add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert contracts.add_months(date(2026, 11, 15), 3) == date(2027, 2, 15)
    with pytest.raises(ValueError):
        contracts.schedule("service", 10, date(2026, 1, 1), 1, 0)
    row = {"value_minor": 0, "status": "active", "ends_on": None, "kind": "sale", "starts_on": date(2026, 1, 1)}
    p = contracts.progress(row, [], date(2026, 6, 1))
    assert p["paid_percent"] is None and p["unpaid_minor"] is None and p["alerts"] == [] and p["next"] is None


def test_nc_097_01_item_of_another_contract_closed_contract_and_paid_milestones(kctx):
    """Review #216: L1 an item id from another contract is refused; I1 milestone amounts are money collected;
    I2 a done or cancelled contract cannot be changed item by item."""
    client = kctx["client"]
    a = create(client, kind="project", title="Lắp đặt mạng", value_minor=100, starts_on="2026-01-01", items=[
        {"kind": "milestone", "title": "Nghiệm thu 1", "due_on": "2026-02-01", "amount_minor": 40},
        {"kind": "milestone", "title": "Khảo sát", "due_on": "2026-01-10"}])
    b = create(client, kind="sale", title="Bán máy", value_minor=10, starts_on="2026-01-01",
               items=[{"kind": "payment", "title": "Thu đủ", "due_on": "2026-01-05", "amount_minor": 10}])
    body = listed(client, "all")
    item_a = next(i for i in one(body, a)["items"] if i["title"] == "Nghiệm thu 1")
    item_b = one(body, b)["items"][0]
    assert client.post(f"/org/contracts/{a}/items/{item_b['id']}/done", json={"done": True}).status_code == 404
    assert client.post(f"/org/contracts/{a}/items/{item_a['id']}/done", json={"done": True}).status_code == 200
    p = one(listed(client, "all"), a)["progress"]
    assert (p["paid_minor"], p["unpaid_minor"], p["paid_percent"], p["work_done"], p["work_total"]) == (40, 60, 40, 1, 2)
    assert client.post(f"/org/contracts/{b}", json={"status": "cancelled"}).status_code == 200
    assert client.post(f"/org/contracts/{b}/items/{item_b['id']}/done", json={"done": True}).status_code == 409
    assert client.post(f"/org/contracts/{b}/items", json={"kind": "payment", "title": "x", "due_on": "2026-02-01"}).status_code == 409
    assert one(listed(client, "all"), b)["items"][0]["done_on"] is None

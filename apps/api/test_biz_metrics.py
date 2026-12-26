"""ONE-036 PR1: read-only business metrics from biz_* tables (synthetic data, isolated PostgreSQL)."""
import json
import unicodedata
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import biz_metrics
import pytest
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_data_sources import BIZ

VN = ZoneInfo("Asia/Ho_Chi_Minh")
NOV = {"from": "2026-11-01", "to": "2026-11-30"}
SECRET_NAME = "Nguyễn Văn Khách Bí Mật"


def vn(*args):
    return datetime(*args, tzinfo=VN)


class Seed:
    """Insert synthetic biz rows as the test superuser (one_app can only read them)."""

    def __init__(self, conn, org, user, **source):  # source: add_source keyword arguments
        self.conn, self.org, self.n = conn, org, 0
        self.source = self.add_source(user, **source)

    def add_source(self, user, entity="orders", kind="fake", status="active", minutes=60, synced=None, verified=True, parts=()):
        sid = uuid4()
        self.conn.execute(text("""INSERT INTO data_sources(id, organization_id, kind, entity, name, mapping, schedule_minutes,
            status, verify_code, created_by, verified_at, last_synced_at, parts_synced_at, deleted_at)
          VALUES (:id, :org, :kind, :entity, 'synthetic', '{}'::jsonb, :minutes, :status, :code, :user,
            CASE WHEN :verified THEN now() END, :synced, CAST(:parts AS jsonb), CASE WHEN :status = 'deleted' THEN now() END)"""),
            {"id": sid, "org": self.org, "kind": kind, "entity": entity, "minutes": minutes, "status": status,
             "code": f"ONE-{uuid4().hex}", "user": user, "verified": verified, "synced": synced,
             "parts": json.dumps({p: synced.isoformat() for p in parts})})
        return sid

    def row(self, table, **values):
        self.n += 1
        rid = uuid4()
        values = {"id": rid, "organization_id": self.org, "source_id": self.source, "external_id": f"x{self.n}"} | values
        cols = ", ".join(values)
        self.conn.execute(text(f"INSERT INTO {table}({cols}) VALUES ({', '.join(':' + k for k in values)})"), values)
        return rid


def seed_a(ctx):
    today = datetime.now(VN).date()
    with ctx["admin"].begin() as c:
        s = Seed(c, ctx["a"], ctx["owner"], synced=datetime.now(UTC))
        p1 = s.row("biz_products", name="Mực HP 12A", price_minor=250_000, cost_minor=100_000)
        p2 = s.row("biz_products", name="Máy in cũ", price_minor=100_000)
        c1 = s.row("biz_customers", display_name=SECRET_NAME)
        c2 = s.row("biz_customers", display_name="Công ty Thử")
        o1 = s.row("biz_orders", customer_id=c1, ordered_at=vn(2026, 11, 5, 10), status="Hoàn thành",
                   total_minor=500_000, discount_minor=20_000, channel="Shopee")
        o2 = s.row("biz_orders", customer_id=c2, ordered_at=vn(2026, 11, 30, 23, 30), status=None,
                   total_minor=300_000, channel="Cửa hàng")
        # Cancelled in NFD form with spaces and capitals: still recognised.
        o3 = s.row("biz_orders", customer_id=c1, ordered_at=vn(2026, 11, 10), status=unicodedata.normalize("NFD", " Đã Hủy "),
                   total_minor=1_000_000)
        s.row("biz_orders", ordered_at=vn(2026, 12, 1, 0, 10), total_minor=900_000)  # next day in VN
        s.row("biz_orders", ordered_at=vn(2026, 10, 31, 23, 59), total_minor=800_000)  # previous day in VN
        s.row("biz_order_lines", order_id=o1, product_id=p1, quantity=2, unit_price_minor=200_000, line_total_minor=400_000)
        s.row("biz_order_lines", order_id=o1, product_id=p2, quantity=1, unit_price_minor=100_000, line_total_minor=100_000)
        s.row("biz_order_lines", order_id=o2, product_id=p1, quantity=1.5, unit_price_minor=200_000, line_total_minor=300_000)
        s.row("biz_order_lines", order_id=o3, product_id=p1, quantity=10, unit_price_minor=100_000, line_total_minor=1_000_000)
        now = datetime.now(UTC)
        s.row("biz_inventory", product_id=p1, warehouse="Kho A", quantity=5, snapshot_at=now - timedelta(days=2))
        s.row("biz_inventory", product_id=p1, warehouse="Kho A", quantity=3, snapshot_at=now)
        s.row("biz_inventory", product_id=p2, warehouse="Kho A", quantity=0, snapshot_at=now)
        s.row("biz_inventory", product_id=p1, warehouse="Kho B", quantity=-2, snapshot_at=now)
        s.row("biz_inventory", product_id=None, warehouse="Kho A", quantity=4, snapshot_at=now)
        s.row("biz_receivables", customer_id=c1, amount_minor=1_000_000, paid_minor=200_000, due_date=today - timedelta(days=10))
        s.row("biz_receivables", customer_id=c1, amount_minor=500_000, due_date=today - timedelta(days=45))
        s.row("biz_receivables", customer_id=c2, amount_minor=300_000, due_date=today + timedelta(days=5))
        s.row("biz_receivables", customer_id=c2, amount_minor=400_000, due_date=today - timedelta(days=100))
        s.row("biz_receivables", customer_id=c2, amount_minor=200_000, paid_minor=250_000, due_date=today - timedelta(days=3))
        s.row("biz_receivables", customer_id=c1, amount_minor=999_000, due_date=today - timedelta(days=10), status="huy")
        s.row("biz_receivables", customer_id=None, amount_minor=100_000)
    return {"p1": p1, "p2": p2}


def seed_b(ctx):
    with ctx["admin"].begin() as c:
        c.execute(text("INSERT INTO users(id, email, display_name, status) VALUES (:u, :e, 'B owner', 'active')"),
                  {"u": ctx["b_user"], "e": f"{ctx['b_user']}@example.invalid"})
        c.execute(text("INSERT INTO memberships(id, organization_id, user_id, role, status) VALUES (:m, :b, :u, 'owner', 'active')"),
                  {"m": uuid4(), "b": ctx["b"], "u": ctx["b_user"]})
        s = Seed(c, ctx["b"], ctx["b_user"])
        p = s.row("biz_products", name="Hàng của B", cost_minor=1)
        o = s.row("biz_orders", ordered_at=vn(2026, 11, 15), total_minor=7_000_000, channel="B-only")
        s.row("biz_order_lines", order_id=o, product_id=p, quantity=7, unit_price_minor=1_000_000, line_total_minor=7_000_000)
        s.row("biz_inventory", product_id=p, warehouse="Kho B", quantity=-50, snapshot_at=datetime.now(UTC))
        s.row("biz_receivables", amount_minor=9_000_000, due_date=date(2020, 1, 1))


@pytest.fixture
def mctx(context):  # noqa: F811
    context["client"] = sign_in(context)
    context["b_user"] = uuid4()
    yield context
    with context["admin"].begin() as c:
        for table in (*BIZ, "data_sources", "business_profiles"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), context)
        c.execute(text("DELETE FROM memberships WHERE user_id = :b_user"), context)
        c.execute(text("DELETE FROM users WHERE id = :b_user"), context)


def metrics(ctx, period=NOV):
    r = ctx["client"].get("/org/business-metrics", params=period)
    assert r.status_code == 200, r.text
    return r.json()


def test_nc_036_01_figures_are_computed_by_code(mctx):
    ids = seed_a(mctx)
    seed_b(mctx)
    body = metrics(mctx)
    assert body["timezone"] == "Asia/Ho_Chi_Minh"
    assert body["sales"] == {
        "orders": 2, "cancelled_orders": 1, "revenue_minor": 800_000, "discount_minor": 20_000, "customers": 2,
        "orders_without_customer": 0, "line_revenue_minor": 800_000, "costed_revenue_minor": 700_000,
        "cost_minor": 350_000, "units": 4.5, "unmatched_lines": 0, "average_order_minor": 400_000,
        "gross_profit_minor": 350_000, "cost_coverage_percent": 87}
    assert body["top_products"] == [
        {"key": str(ids["p1"]), "label": "Mực HP 12A", "revenue_minor": 700_000, "units": 3.5},
        {"key": str(ids["p2"]), "label": "Máy in cũ", "revenue_minor": 100_000, "units": 1}]
    assert body["top_channels"] == [{"label": "Shopee", "orders": 1, "revenue_minor": 500_000},
                                    {"label": "Cửa hàng", "orders": 1, "revenue_minor": 300_000}]
    inventory = body["inventory"]
    assert {k: inventory[k] for k in ("items", "out_of_stock", "negative", "unmatched", "costed_items",
                                      "value_at_cost_minor", "warehouses")} == {
        "items": 4, "out_of_stock": 2, "negative": 1, "unmatched": 1, "costed_items": 2,
        "value_at_cost_minor": 300_000, "warehouses": 2}
    assert body["receivables"] == {
        "open_items": 5, "open_minor": 2_100_000, "customers_open": 2, "overdue_items": 3, "overdue_minor": 1_700_000,
        "overdue_1_30_items": 1, "overdue_1_30_minor": 800_000, "overdue_31_60_items": 1, "overdue_31_60_minor": 500_000,
        "overdue_61_90_items": 0, "overdue_61_90_minor": 0, "overdue_over_90_items": 1, "overdue_over_90_minor": 400_000,
        "no_due_date_items": 1, "unmatched_items": 1, "overpaid_items": 1, "largest_customer_open_minor": 1_300_000}
    # Customer names are level R: never in the output.
    assert SECRET_NAME not in json.dumps(body, ensure_ascii=False)


def test_nc_036_02_other_tenant_is_invisible(mctx):
    seed_b(mctx)
    body = metrics(mctx)
    assert body["sales"]["orders"] == 0 and body["sales"]["revenue_minor"] == 0
    assert body["top_products"] == [] and body["top_channels"] == []
    assert body["inventory"]["items"] == 0 and body["receivables"]["open_minor"] == 0
    assert body["data"] == {"entities": {}, "sources_failed": 0, "sources_stale": 0,
                            "sources_key_rejected": 0, "sources_stale_other": 0}
    with biz_metrics.snapshot_transaction(engine(), TenantContext(mctx["a"])) as c, \
            pytest.raises(ValueError, match="tenant mismatch"):
        biz_metrics.build_metrics(c, mctx["b"], date(2026, 11, 1), date(2026, 11, 30))


def test_nc_036_03_read_only_snapshot_and_access(mctx):
    seed_a(mctx)
    with biz_metrics.snapshot_transaction(engine(), TenantContext(mctx["a"])) as c:
        assert c.scalar(text("SHOW transaction_isolation")) == "repeatable read"
        biz_metrics.build_metrics(c, mctx["a"], date(2026, 11, 1), date(2026, 11, 30))
        assert c.scalar(text("SHOW transaction_read_only")) == "on"
        with pytest.raises(DBAPIError, match="read-only transaction"):
            c.execute(text("UPDATE business_units SET name = name"))
    client = mctx["client"]
    for bad in ({"from": "2026-01-01", "to": "2027-01-02"}, {"from": "2026-12-01", "to": "2026-11-01"},
                {"from": "1999-12-31", "to": "2000-01-01"}, {"from": "x", "to": "2026-11-01"}):
        assert client.get("/org/business-metrics", params=bad).status_code == 422
    client.post("/auth/logout")
    viewer = sign_in(mctx, "viewer")
    assert viewer.get("/org/business-metrics", params=NOV).status_code == 403


def test_nc_036_04_period_follows_profile_timezone(mctx):
    seed_a(mctx)
    r = mctx["client"].post("/org/business-profile", json={"document": {"name": "Thử", "timezone": "UTC"}})
    assert r.status_code == 201, r.text
    body = metrics(mctx)
    # In UTC the 30/11 23:30 VN order (16:30 UTC) stays, the 01/12 00:10 VN order (30/11 17:10 UTC) joins.
    assert body["timezone"] == "UTC"
    assert body["sales"]["orders"] == 3 and body["sales"]["revenue_minor"] == 1_700_000


def test_nc_036_05_data_freshness(mctx):
    with mctx["admin"].begin() as c:
        s = Seed(c, mctx["a"], mctx["owner"], entity="products", synced=datetime.now(UTC))
        s.add_source(mctx["owner"], entity="products", synced=datetime.now(UTC) - timedelta(hours=3))  # stale (> 2h)
        s.add_source(mctx["owner"], entity="orders", kind="xlsx_upload", synced=datetime.now(UTC) - timedelta(days=9))
        s.add_source(mctx["owner"], entity="orders", status="failed")
        s.add_source(mctx["owner"], entity="inventory", status="pending_verification", verified=False)
        s.add_source(mctx["owner"], entity="inventory", status="deleted", verified=False)
    data = metrics(mctx)["data"]
    assert data["entities"]["products"] == {"active": 2, "failed": 0, "pending": 0, "stale": 1, "hours_since_sync": 0}
    assert data["entities"]["orders"] == {"active": 1, "failed": 1, "pending": 0, "stale": 0, "hours_since_sync": 216}
    assert data["entities"]["inventory"] == {"active": 0, "failed": 0, "pending": 1, "stale": 0, "hours_since_sync": None}
    assert data["sources_failed"] == 1 and data["sources_stale"] == 1


def test_empty_organization_has_zero_metrics(mctx):
    body = metrics(mctx, {"from": "2026-01-01", "to": "2026-12-31"})
    assert body["sales"]["average_order_minor"] == 0 and body["sales"]["cost_coverage_percent"] == 0
    assert body["inventory"]["oldest_snapshot_days"] == 0
    assert body["receivables"]["largest_customer_open_minor"] == 0


def test_nc_036_10_rows_of_deleted_sources_are_not_counted(mctx):
    seed_a(mctx)
    before = metrics(mctx)
    with mctx["admin"].begin() as c:
        # A deleted source keeps its rows until the purge: the same data, as after "delete and recreate".
        s = Seed(c, mctx["a"], mctx["owner"], status="deleted", verified=False)
        p = s.row("biz_products", name="Bản cũ", cost_minor=1)
        o = s.row("biz_orders", ordered_at=vn(2026, 11, 20), total_minor=5_000_000, channel="Shopee")
        s.row("biz_order_lines", order_id=o, product_id=p, quantity=5, unit_price_minor=1_000_000, line_total_minor=5_000_000)
        s.row("biz_inventory", product_id=p, warehouse="Kho A", quantity=-9, snapshot_at=datetime.now(UTC))
        s.row("biz_receivables", amount_minor=7_000_000, due_date=date(2026, 1, 1))
    after = metrics(mctx)
    for key in ("sales", "top_products", "top_channels", "receivables", "data"):
        assert after[key] == before[key], key
    assert after["inventory"] == before["inventory"]


def test_unknown_postgres_timezone_falls_back(mctx, monkeypatch):
    monkeypatch.setattr(biz_metrics.business_profile, "current",
                        lambda conn: {"document": {"timezone": "Asia/Ho_Chi_Minh"}})
    with biz_metrics.snapshot_transaction(engine(), TenantContext(mctx["a"])) as c:
        assert biz_metrics._timezone(c) == "Asia/Ho_Chi_Minh"
    monkeypatch.setattr(biz_metrics.business_profile, "current", lambda conn: {"document": {"timezone": "Factory"}})
    with biz_metrics.snapshot_transaction(engine(), TenantContext(mctx["a"])) as c:
        # "Factory" exists in Python's tzdata; whatever PostgreSQL knows, the result is a name it accepts.
        name = biz_metrics._timezone(c)
        assert c.scalar(text("SELECT EXISTS (SELECT 1 FROM pg_timezone_names WHERE name = :n)"), {"n": name})
        biz_metrics.build_metrics(c, mctx["a"], date(2026, 11, 1), date(2026, 11, 30))
        assert c.scalar(text("SHOW statement_timeout")) == "15s"

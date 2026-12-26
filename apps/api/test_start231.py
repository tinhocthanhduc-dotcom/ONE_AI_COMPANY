"""ONE-231 (DATA-CONTRACT §155): a new business opens on the web in one sitting."""
import re
from datetime import date, timedelta
from pathlib import Path
from uuid import uuid4

import collections_p6
import data_sources
import process_switches
import pytest
import secret_box
import start_api
import sync
import worker
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_ledger import as_role
from test_sync import sync_engine, yctx  # noqa: F401  (fixtures)

TODAY = date.today()
CUSTOMERS = "Mã khách hàng;Tên khách hàng;Điện thoại\nKH1;Quán Hoa Mai;0900000001\nKH2;Tiệm Sao Đêm;\n"
ORDERS = "Mã hóa đơn;Thời gian;Mã khách hàng;Khách cần trả;Trạng thái\nHD1;01/12/2026 09:00;KH1;500000;Hoàn thành\n"
DEBTS = f"Mã khách hàng;Nợ cần thu hiện tại;Hạn thanh toán\nKH1;300000;{(TODAY - timedelta(days=2)).strftime('%d/%m/%Y')}\nKH2;90000;\n"


@pytest.fixture
def sctx(yctx):  # noqa: F811
    yield yctx
    with yctx["admin"].begin() as c:
        c.execute(text("DELETE FROM process_switches WHERE organization_id IN (:a, :b)"), yctx)


def send(ctx, entity, content, client=None):
    return (client or ctx["client"]).post(f"/org/start/file/{entity}", content=content.encode())


def read_all(ctx):
    return sync.process_due(ctx["sync"], uuid4())


def scalar(ctx, sql, **p):
    with ctx["admin"].connect() as c:
        return c.scalar(text(sql), {**ctx, **p})


@pytest.mark.parametrize("entity,headers,expected", [
    ("products", ["Loại hàng", "Nhóm hàng(3 Cấp)", "Mã hàng", "Tên hàng", "Giá bán", "Giá vốn", "Tồn kho", "ĐVT"],
     {"external_id": "Mã hàng", "code": "Mã hàng", "name": "Tên hàng", "category": "Nhóm hàng(3 Cấp)", "unit": "ĐVT",
      "price": "Giá bán", "cost": "Giá vốn"}),
    ("inventory", ["Mã hàng", "Tên hàng", "Tồn kho", "Tồn nhỏ nhất"],
     {"external_id": "Mã hàng", "product_external_id": "Mã hàng", "quantity": "Tồn kho", "min_level": "Tồn nhỏ nhất"}),
    ("orders", ["Mã hóa đơn", "Thời gian", "Mã khách hàng", "Khách hàng", "Tổng tiền hàng", "Giảm giá", "Khách cần trả"],
     {"external_id": "Mã hóa đơn", "ordered_at": "Thời gian", "customer_external_id": "Mã khách hàng", "total": "Khách cần trả",
      "discount": "Giảm giá"}),
    ("receivables", ["Mã khách hàng", "Nợ cần thu hiện tại"],
     {"external_id": "Mã khách hàng", "customer_external_id": "Mã khách hàng", "amount": "Nợ cần thu hiện tại"}),
    ("orders", ["Số đơn", "Ngày", "Ngày", "Tổng tiền"], {"external_id": "Số đơn", "total": "Tổng tiền"}),  # twice: not guessed
])
def test_nc_231_01_columns_are_found_by_name(entity, headers, expected):
    assert start_api.guess(entity, headers) == expected


def test_nc_231_02_every_alias_fills_a_known_field_and_the_templates_load():
    for entity, fields in start_api.ALIASES.items():
        required, optional = data_sources.FIELDS[entity]
        assert required <= set(fields) <= required | optional
        assert all(a == start_api.plain(a) for names in fields.values() for a in names)
    web = (Path(__file__).resolve().parents[1] / "web/app/lib/start.mjs").read_text(encoding="utf-8")
    templates = dict(re.findall(r'^  (\w+): "([^"]+)",? // template$', web, re.MULTILINE))
    assert set(templates) == set(start_api.ENTITIES)
    for entity, line in templates.items():
        found = start_api.guess(entity, line.split(";"))
        assert data_sources.FIELDS[entity][0] <= set(found) and set(start_api.WANTED.get(entity, ())) <= set(found)
        assert set(line.split(";")) == set(found.values())  # no column that ONE would ignore


def test_nc_231_03_files_load_link_and_wait_for_the_owner(sctx):
    assert send(sctx, "orders", ORDERS).status_code == 201
    assert read_all(sctx) == {"succeeded": 1}
    assert scalar(sctx, "SELECT count(*) FROM biz_orders WHERE organization_id=:a AND customer_id IS NULL") == 1
    r = send(sctx, "customers", CUSTOMERS)  # the orders file came first: it is read again after the customers
    assert r.status_code == 201 and r.json()["missing"] == []
    assert read_all(sctx) == {"succeeded": 2}
    assert scalar(sctx, "SELECT count(*) FROM biz_orders WHERE organization_id=:a AND customer_id IS NOT NULL") == 1
    assert send(sctx, "receivables", DEBTS).status_code == 201
    read_all(sctx)
    body = sctx["client"].get("/org/start").json()
    assert {e["entity"]: [s["rows_written"] for s in e["sources"]] for e in body["entities"]} == {
        "products": [], "customers": [2], "orders": [1], "inventory": [], "receivables": [2]}
    collect = next(p for p in body["processes"] if p["key"] == "collect")
    assert collect == {"key": "collect", "enabled": False, "would_open": 1}
    assert scalar(sctx, "SELECT count(*) FROM cases WHERE organization_id=:a AND process_key='collect'") == 0  # only a trial


def test_nc_231_04_a_file_without_the_needed_columns_names_them(sctx):
    r = send(sctx, "orders", "Mã hóa đơn;Khách hàng\nHD1;An\n")
    assert r.status_code == 422 and r.json()["detail"] == "Missing columns: ordered_at,total"
    assert scalar(sctx, "SELECT count(*) FROM data_sources WHERE organization_id=:a") == 0
    assert send(sctx, "orders", "\x00").status_code == 422
    assert send(sctx, "order_lines", ORDERS).status_code == 422
    r = send(sctx, "receivables", "Mã khách hàng;Còn nợ\nKH1;5\n")
    assert r.json()["missing"] == ["due_date"]


def test_nc_231_05_a_second_file_uses_the_same_source(sctx):
    first = {"kind": "xlsx_upload", "entity": "orders", "name": "Tay", "config": {},
             "mapping": {"external_id": "Số", "ordered_at": "Lúc", "total": "Tiền"}}
    assert sctx["client"].post("/org/data-sources", json=first).status_code == 201
    kept = send(sctx, "orders", "Số;Lúc;Tiền\n1;01/12/2026;5\n")  # columns the owner named by hand still fit
    assert kept.status_code == 201 and kept.json()["columns"] == first["mapping"]
    changed = send(sctx, "orders", ORDERS)
    assert changed.status_code == 201 and changed.json()["columns"]["external_id"] == "Mã hóa đơn"
    assert scalar(sctx, "SELECT count(*) FROM data_sources WHERE organization_id=:a") == 1


def test_nc_231_06_one_form_connects_a_shop_once(sctx, monkeypatch):
    _private, public = secret_box.generate_keypair()
    monkeypatch.setenv("ONE_SECRETS_PUBLIC_KEY", public)
    body = {"kind": "sapo", "shop": "cua-hang-thu", "secret": "a" * 32 + ":" + "b" * 32}
    assert sctx["client"].post("/org/start/shop", json={**body, "secret": "x"}).status_code == 422
    r = sctx["client"].post("/org/start/shop", json=body)
    assert r.status_code == 201, r.text
    assert set(r.json()["entities"]) == set(data_sources.SAPO_FIELDS)
    assert scalar(sctx, "SELECT count(*) FROM sync_runs WHERE organization_id=:a AND status='queued'") == 4
    assert sctx["client"].post("/org/start/shop", json=body).status_code == 409
    assert send(sctx, "orders", ORDERS).status_code == 409  # orders would count twice


def test_nc_231_07_products_and_customers_are_read_first(sctx):
    for entity, content in (("orders", ORDERS), ("receivables", DEBTS), ("customers", CUSTOMERS)):
        assert send(sctx, entity, content).status_code == 201
    with sctx["admin"].connect() as c:
        order = c.execute(text("""SELECT s.entity FROM sync_due() WITH ORDINALITY AS d(o, sid, n) JOIN data_sources s ON s.id = d.sid
          WHERE d.o = :a ORDER BY d.n"""), sctx).scalars().all()
    assert order[0] == "customers" and len(order) == 3
    read_all(sctx)
    assert scalar(sctx, "SELECT count(*) FROM biz_orders WHERE organization_id=:a AND customer_id IS NOT NULL") == 1


def test_nc_231_08_only_the_owner_changes_and_each_switch_is_audited(sctx):
    on = {"key": "collect", "enabled": True}
    for role in ("admin", "operator", "viewer"):
        other = as_role(sctx, role)
        assert other.post("/org/start/processes", json=on).status_code == 403
        assert send(sctx, "orders", ORDERS, other).status_code == 403
        assert other.get("/org/start").status_code == (200 if role == "admin" else 403)
    owner = sign_in(sctx)
    before = scalar(sctx, "SELECT count(*) FROM audit_events WHERE organization_id=:a AND action='process.switch'")
    for _ in range(2):
        assert owner.post("/org/start/processes", json=on).json() == on
    assert owner.post("/org/start/processes", json={"key": "restock", "enabled": True}).status_code == 422
    assert scalar(sctx, "SELECT count(*) FROM audit_events WHERE organization_id=:a AND action='process.switch'") == before + 1
    with tenant_transaction(engine(), TenantContext(sctx["b"])) as c:
        assert not process_switches.on(c, "collect")


def test_nc_231_09_the_worker_asks_the_switch(sctx):
    source = Path(worker.__file__).read_text(encoding="utf-8")
    for name in ("collections_p6", "repurchase_p1", "review_asks"):
        assert re.search(rf"if process_switches\.on\(conn, {name}\.PROCESS_KEY\):\n\s+{name}\.open_due\(conn, org\)", source)
    assert set(process_switches.KEYS) == {"collect", "repurchase", "review_ask"} and collections_p6.PROCESS_KEY == "collect"

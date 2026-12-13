"""ONE-086 (ADR-0007 C06 PR2): quote -> order cases (PROCESSES.md P2)."""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import cases
import pytest
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import Seed, mctx  # noqa: F401  (fixture)
from test_ledger import as_role


@pytest.fixture
def qctx(mctx):  # noqa: F811
    yield mctx
    with mctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("case_quotes", "app_outbox", "collection_subjects", "case_events", "cases", "staff_profiles"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), mctx)


def seed(ctx):
    """Catalogue: ink (list 250.000, cost 100.000, 3 in stock), printer (list 30tr, cost 25tr), no-cost part.
    Customers: KH01 bought before, KH02 never."""
    with ctx["admin"].begin() as c:
        s = Seed(c, ctx["a"], ctx["owner"], entity="orders", synced=datetime.now(UTC))
        ids = {
            "ink": s.row("biz_products", code="M12A", name="Mực HP 12A", price_minor=250_000, cost_minor=100_000),
            "printer": s.row("biz_products", code="MAYIN", name="Máy in Canon", price_minor=30_000_000,
                             cost_minor=25_000_000),
            "part": s.row("biz_products", code="LK01", name="Linh kiện", price_minor=50_000),
            "old": s.row("biz_customers", code="KH01", display_name="Khách cũ"),
            "new": s.row("biz_customers", code="KH02", display_name="Khách mới"),
        }
        s.row("biz_inventory", product_id=ids["ink"], quantity=3, snapshot_at=datetime.now(UTC), warehouse="A")
        s.row("biz_orders", customer_id=ids["old"], ordered_at=datetime.now(UTC) - timedelta(days=60),
              total_minor=500_000)
        c.execute(text("""INSERT INTO staff_profiles(id, organization_id, user_id, department, capacity, updated_by)
          VALUES (:id, :a, :u, 'sales', 10, :o)"""), {"id": uuid4(), "a": ctx["a"], "u": ctx["viewer"], "o": ctx["owner"]})
    return ids, s


def row(ctx, case_id):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM cases WHERE id=:id"), {"id": case_id}).mappings().one()


def open_quote(member, code="KH01", title="Báo giá mực cho khách"):
    body = {"process": "quote", "title": title} | ({"customer_code": code} if code else {})
    return member.post("/org/my/cases", json=body)


def test_nc_086_01_staff_quote_goes_to_owner_then_back(qctx):
    seed(qctx)
    member = as_role(qctx, "operator")
    assert open_quote(member, code="KHONGCO").status_code == 422
    r = open_quote(member)
    assert r.status_code == 201, r.text
    case_id = r.json()["id"]
    assert open_quote(member).status_code == 409  # one open quote per customer
    case = row(qctx, case_id)
    assert (case["step_key"], case["assignee_id"], case["subject_type"]) == ("draft", qctx["viewer"], "customer")
    assert member.post(f"/org/my/cases/{case_id}/done", json={"note": "xong"}).status_code == 409  # the quote moves it
    products = member.get("/org/my/products").json()["products"]
    assert {p["code"] for p in products} == {"M12A", "MAYIN", "LK01"} and "cost_minor" not in products[0]
    q = member.post(f"/org/my/cases/{case_id}/quote",
                    json={"lines": [{"code": "M12A", "quantity": 2, "unit_price_minor": 250_000}], "note": "giao tuần sau"})
    assert q.status_code == 200, q.text
    assert q.json()["quote"]["route"] == "approve" and "cost_minor" not in q.json()["quote"]
    assert "margin_bp" not in q.json()["quote"] and "cost_minor" not in q.json()["quote"]["lines"][0]
    case = row(qctx, case_id)
    assert (case["step_key"], case["assignee_id"]) == ("approve", qctx["owner"])
    assert member.get(f"/org/my/cases/{case_id}").status_code == 404  # now the owner's step
    owner = sign_in(qctx)
    detail = owner.get(f"/org/cases/{case_id}").json()
    assert detail["quote"]["total_minor"] == 500_000 and detail["quote"]["margin_bp"] == 6000
    adv = owner.post(f"/org/cases/{case_id}/advance", json={"to_step": "send", "note": "duyệt"})
    assert adv.status_code == 200, adv.text
    member = sign_in(qctx, "viewer")
    case = row(qctx, case_id)
    assert (case["step_key"], case["assignee_id"]) == ("send", qctx["viewer"])  # back to the person who drafted
    mine = member.get(f"/org/my/cases/{case_id}").json()
    quote = mine["quote"]
    assert quote["total_minor"] == 500_000 and "margin_bp" not in quote
    notes = " ".join(e["note"] for e in mine["events"])  # review #198 M1: no margin or cost in the timeline
    assert "Báo giá 1 dòng" in notes and "lãi" not in notes and "60" not in notes and "vốn" not in notes
    listed = next(x for x in member.get("/org/my/cases").json()["cases"] if x["id"] == case_id)
    assert listed["quote"]["total_minor"] == 500_000 and "cost_minor" not in listed["quote"]["lines"][0]
    assert member.post(f"/org/my/cases/{case_id}/done", json={"note": "đã gửi Zalo"}).status_code == 200
    assert row(qctx, case_id)["step_key"] == "wait_reply"


@pytest.mark.parametrize("lines,code,flag", [
    ([{"code": "M12A", "quantity": 1, "unit_price_minor": 105_000}], "KH01", "below_margin"),
    ([{"code": "M12A", "quantity": 1, "unit_price_minor": 200_000}], "KH01", "below_list"),
    ([{"code": "LK01", "quantity": 1, "unit_price_minor": 50_000}], "KH01", "no_cost"),
    ([{"code": "MAYIN", "quantity": 1, "unit_price_minor": 30_000_000}], "KH02", "new_customer_limit"),
])
def test_nc_086_02_owner_decides_price(qctx, lines, code, flag):
    seed(qctx)
    member = as_role(qctx, "operator")
    case_id = open_quote(member, code=code).json()["id"]
    q = member.post(f"/org/my/cases/{case_id}/quote", json={"lines": lines})
    assert q.status_code == 200, q.text
    assert q.json()["quote"]["route"] == "owner_price" and flag in q.json()["quote"]["flags"]
    case = row(qctx, case_id)
    assert (case["step_key"], case["assignee_id"]) == ("owner_price", qctx["owner"])
    # The owner sends it back; it returns to the person who drafted it, who can quote again.
    owner = sign_in(qctx)
    assert owner.post(f"/org/cases/{case_id}/advance", json={"to_step": "draft", "note": "giá"}).status_code == 200
    assert row(qctx, case_id)["assignee_id"] == qctx["viewer"]
    member = sign_in(qctx, "viewer")
    assert member.post(f"/org/my/cases/{case_id}/quote", json={"lines": lines}).status_code == 200
    # Or the owner enters the price they decided (review #198 I2): stored, then back to the drafter to send.
    owner = sign_in(qctx)
    fixed = [line | {"unit_price_minor": line["unit_price_minor"] + 1} for line in lines]
    q = owner.post(f"/org/cases/{case_id}/quote", json={"lines": fixed})
    assert q.status_code == 200, q.text
    assert owner.get(f"/org/cases/{case_id}").json()["quote"]["route"] == "owner"
    case = row(qctx, case_id)
    assert (case["step_key"], case["assignee_id"]) == ("send", qctx["viewer"])


def test_nc_086_03_stock_and_bad_lines(qctx):
    seed(qctx)
    member = as_role(qctx, "operator")
    case_id = open_quote(member).json()["id"]
    path = f"/org/my/cases/{case_id}/quote"
    assert member.post(path, json={"lines": [{"code": "KHONG", "quantity": 1, "unit_price_minor": 1}]}).status_code == 422
    assert member.post(path, json={"lines": [{"code": "M12A", "quantity": 0, "unit_price_minor": 1}]}).status_code == 422
    assert member.post(path, json={"lines": [{"quantity": 1, "unit_price_minor": 1}]}).status_code == 422
    assert member.post(path, json={"lines": []}).status_code == 422
    q = member.post(path, json={"lines": [{"code": "M12A", "quantity": 5, "unit_price_minor": 250_000}]})
    assert "short_stock" in q.json()["quote"]["flags"] and q.json()["quote"]["route"] == "approve"  # stock: info only
    assert member.post(path, json={"lines": [{"code": "M12A", "quantity": 1, "unit_price_minor": 1}]}).status_code == 404


def test_nc_086_04_order_closes_quote(qctx):
    ids, s = seed(qctx)
    member = as_role(qctx, "operator")
    case_id = open_quote(member).json()["id"]
    lead = open_quote(member, code=None, title="Khách mới hỏi giá máy in").json()["id"]
    assert row(qctx, lead)["subject_type"] == "none"
    with qctx["admin"].begin() as c:
        s.conn = c
        s.row("biz_orders", customer_id=ids["old"], ordered_at=datetime.now(UTC), total_minor=700_000)
        c.execute(text("UPDATE cases SET next_check_at = now() - interval '1 minute', version = version + 1 WHERE id = ANY(:ids)"),
                  {"ids": [case_id, lead]})
    cases.run_due(engine(), qctx["a"])
    done = row(qctx, case_id)
    assert (done["status"], done["outcome_code"], done["outcome_amount_minor"]) == ("done", "ordered", 700_000)
    assert row(qctx, lead)["status"] == "open"  # no customer to watch


def test_nc_086_05_who_may_open_and_quote(qctx):
    seed(qctx)
    member = as_role(qctx, "viewer")
    assert open_quote(member).status_code == 403
    member = as_role(qctx, "operator")
    assert member.post("/org/my/cases", json={"process": "repurchase", "title": "x"}).status_code == 422
    assert member.post("/org/my/cases", json={"process": "manual", "title": "x"}).status_code == 422
    owner = sign_in(qctx)
    assert owner.post("/org/cases", json={"process": "manual", "title": "x", "customer_code": "KH01"}).status_code == 422
    r = owner.post("/org/cases", json={"process": "quote", "title": "Báo giá", "customer_code": "KH02", "auto_assign": True})
    assert r.status_code == 201, r.text
    case_id = r.json()["id"]
    assert row(qctx, case_id)["assignee_id"] == qctx["viewer"]
    q = owner.post(f"/org/cases/{case_id}/quote", json={"lines": [{"code": "M12A", "quantity": 1, "unit_price_minor": 250_000}]})
    assert q.status_code == 200 and q.json()["quote"]["margin_bp"] == 6000  # the owner sees the margin
    for sql in ("UPDATE case_quotes SET total_minor = 0 WHERE case_id = :id", "DELETE FROM case_quotes WHERE case_id = :id"):
        with pytest.raises(Exception, match="permission denied"), \
                tenant_transaction(engine(), TenantContext(qctx["a"])) as c:  # append-only for the app role
            c.execute(text(sql), {"id": case_id})

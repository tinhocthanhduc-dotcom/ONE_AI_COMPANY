"""ONE-099: match inquiries with their first order in the synced sales data (synthetic data, keyed hashes)."""
# ruff: noqa: F811
from datetime import UTC, datetime, timedelta

import inquiries
import match_keys
import pytest
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import Seed, mctx  # noqa: F401

KEY = "k" * 40
VN = inquiries.VN


@pytest.fixture
def fctx(mctx, monkeypatch):
    monkeypatch.setenv("ONE_CONTACT_HASH_KEY", KEY)
    yield mctx
    with mctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("app_outbox", "collection_subjects", "case_events", "cases", "inquiries"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), mctx)


def ask(ctx, **values):
    body = {"name": "Anh Tâm", "phone": "0912345678", "source": "google_maps"} | values
    r = sign_in(ctx).post("/org/inquiries", json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def seed(ctx, org=None):
    with ctx["admin"].begin() as c:
        return Seed(c, org or ctx["a"], ctx["owner"], synced=datetime.now(UTC))


def customer(ctx, s, name="Anh Tâm 0912345678", phone="0912345678", tax=None):
    with ctx["admin"].begin() as c:
        s.conn = c
        return s.row("biz_customers", display_name=name, phone_hash=match_keys.digest("phone", phone, s.org),
                     tax_hash=match_keys.digest("tax", tax, s.org))


def order(ctx, s, cust, at, total=1_500_000, status=None):
    with ctx["admin"].begin() as c:
        s.conn = c
        return s.row("biz_orders", customer_id=cust, ordered_at=at, total_minor=total, status=status)


def match(ctx, org=None):
    with tenant_transaction(engine(), TenantContext(org or ctx["a"])) as c:
        return inquiries.match_orders(c, org or ctx["a"])


def row(ctx, iid):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM inquiries WHERE id=:id"), {"id": iid}).mappings().one()


def case_of(ctx, iid):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM cases WHERE process_key='inquiry' AND subject_ref=:r"),
                         {"r": str(iid)}).mappings().one()


def now():
    return datetime.now(UTC)


def test_nc_099_01_digest_needs_key_and_normalizes(monkeypatch):
    org, other = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
    monkeypatch.delenv("ONE_CONTACT_HASH_KEY", raising=False)
    assert match_keys.digest("phone", "0912345678", org) is None and not match_keys.enabled()
    monkeypatch.setenv("ONE_CONTACT_HASH_KEY", KEY)
    a = match_keys.digest("phone", "+84 912 345 678", org)
    assert a == match_keys.digest("phone", "0912.345.678", org) == match_keys.digest("phone", 912345678.0, org)
    assert len(a) == 32
    assert match_keys.digest("phone", "12", org) is None  # invalid: no hash, not an error
    assert match_keys.digest("tax", 312345678, org) == match_keys.digest("tax", "0312345678", org)
    assert match_keys.digest("tax", "0912345678", org) != match_keys.digest("phone", "0912345678", org)  # separate domains
    # Review #222 L3: one number gives a different hash in every organization.
    assert match_keys.digest("phone", "0912345678", other) != a
    with pytest.raises(ValueError):
        match_keys.digest("phone", "0912345678", None)
    # Review #222 L2: the hash depends on the secret key (not a plain SHA-256 of the number).
    monkeypatch.setenv("ONE_CONTACT_HASH_KEY", "z" * 40)
    assert match_keys.digest("phone", "0912345678", org) != a


def test_nc_099_02_new_customer_first_order_closes_the_case(fctx):
    iid = ask(fctx)
    s = seed(fctx)
    cust = customer(fctx, s)
    later = order(fctx, s, cust, now() + timedelta(hours=1), total=2_000_000)
    order(fctx, s, cust, now() + timedelta(hours=2), total=9_000_000)
    assert match(fctx) == 1
    r = row(fctx, iid)
    assert r["first_order_id"] == later and r["first_order_minor"] == 2_000_000 and r["customer_was_new"] is True
    assert r["matched_by"] == "phone" and r["stage"] == "won" and r["first_reply_at"] is not None
    assert "0912345678" not in r["customer_name"] and r["customer_name"].startswith("Anh Tâm")
    k = case_of(fctx, iid)
    assert k["status"] == "done" and k["outcome_code"] == "won" and k["outcome_amount_minor"] == 2_000_000
    assert match(fctx) == 0  # once


def test_nc_099_03_returning_customer_is_not_new(fctx):
    iid = ask(fctx)
    s = seed(fctx)
    cust = customer(fctx, s)
    order(fctx, s, cust, now() - timedelta(days=90))
    order(fctx, s, cust, now() + timedelta(minutes=30))
    assert match(fctx) == 1
    assert row(fctx, iid)["customer_was_new"] is False


def test_nc_099_04_by_tax_code_ignores_cancelled_and_old_orders(fctx):
    iid = ask(fctx, phone=None, tax_code="0312345678")
    s = seed(fctx)
    cust = customer(fctx, s, name="Công ty Phú Mỹ", phone="0987000111", tax="0312345678")
    order(fctx, s, cust, now() + timedelta(hours=1), status="Đã hủy")
    assert match(fctx) == 0  # only a cancelled order
    good = order(fctx, s, cust, now() + timedelta(hours=3))
    assert match(fctx) == 1
    r = row(fctx, iid)
    assert r["first_order_id"] == good and r["matched_by"] == "tax_code" and r["customer_was_new"] is True


def test_nc_099_05_order_just_before_the_inquiry_counts(fctx):
    iid = ask(fctx)
    s = seed(fctx)
    cust = customer(fctx, s)
    early = order(fctx, s, cust, now() - timedelta(hours=3))  # typed in before the inquiry was recorded
    assert match(fctx) == 1
    r = row(fctx, iid)
    assert r["first_order_id"] == early and r["customer_was_new"] is True and r["first_reply_at"] >= r["received_at"]


def test_nc_099_06_no_key_no_match_and_other_phone_no_match(fctx, monkeypatch):
    iid = ask(fctx)
    s = seed(fctx)
    other = customer(fctx, s, phone="0987654321")
    order(fctx, s, other, now() + timedelta(hours=1))
    assert match(fctx) == 0
    cust = customer(fctx, s)
    order(fctx, s, cust, now() + timedelta(hours=1))
    monkeypatch.delenv("ONE_CONTACT_HASH_KEY")
    assert match(fctx) == 0 and row(fctx, iid)["matched_at"] is None
    monkeypatch.setenv("ONE_CONTACT_HASH_KEY", KEY)
    assert match(fctx) == 1


def test_nc_099_07_deleted_source_and_other_organization(fctx):
    iid = ask(fctx)
    s = seed(fctx)
    cust = customer(fctx, s)
    order(fctx, s, cust, now() + timedelta(hours=1))
    with fctx["admin"].begin() as c:
        c.execute(text("UPDATE data_sources SET deleted_at=now(), status='deleted' WHERE id=:id"), {"id": s.source})
    assert match(fctx) == 0  # rows of a deleted source do not count
    with fctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO memberships(id, organization_id, user_id, role, status) VALUES
          (gen_random_uuid(), :b, :o, 'owner', 'active')"""), {"b": fctx["b"], "o": fctx["owner"]})
    b = seed(fctx, fctx["b"])
    cust_b = customer(fctx, b)
    order(fctx, b, cust_b, now() + timedelta(hours=1))
    assert match(fctx) == 0 and row(fctx, iid)["matched_at"] is None  # B's customer is not A's
    with fctx["admin"].begin() as c:
        for table in ("biz_orders", "biz_customers", "data_sources"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id=:b"), {"b": fctx["b"]})
        c.execute(text("DELETE FROM memberships WHERE organization_id=:b AND user_id=:o"), {"b": fctx["b"], "o": fctx["owner"]})


def test_nc_099_08_lost_inquiry_keeps_its_stage_but_is_matched(fctx):
    owner = sign_in(fctx)
    iid = ask(fctx)
    assert owner.post(f"/org/inquiries/{iid}/stage", json={"stage": "lost", "lost_reason": "Chê giá"}).status_code == 200
    s = seed(fctx)
    cust = customer(fctx, s)
    order(fctx, s, cust, now() + timedelta(days=2))
    assert match(fctx) == 1
    r = row(fctx, iid)
    assert r["stage"] == "lost" and r["matched_at"] is not None


def test_nc_099_09_match_is_final(fctx):
    iid = ask(fctx)
    s = seed(fctx)
    cust = customer(fctx, s)
    order(fctx, s, cust, now() + timedelta(hours=1))
    match(fctx)
    with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(fctx["a"])) as c:
        c.execute(text("UPDATE inquiries SET first_order_minor=1, version=version+1 WHERE id=:id"), {"id": iid})


def test_nc_099_10_new_customers_report(fctx):
    owner = sign_in(fctx)
    a = ask(fctx)
    b = ask(fctx, name="Chị Hoa", phone="0987000222", source="zalo")
    ask(fctx, name="Chưa mua", phone="0987000333", source="zalo")
    s = seed(fctx)
    ca, cb = customer(fctx, s), customer(fctx, s, name="Chị Hoa", phone="0987000222")
    walk_in = customer(fctx, s, name="Khách lẻ", phone="0987000444")
    order(fctx, s, ca, now() + timedelta(minutes=5), total=1_000_000)
    order(fctx, s, cb, now() - timedelta(days=200))  # bought before: returning
    order(fctx, s, cb, now() + timedelta(minutes=5), total=3_000_000)
    order(fctx, s, walk_in, now(), total=500_000)  # new customer without an inquiry
    assert match(fctx) == 2
    month = datetime.now(VN).strftime("%Y-%m")
    r = owner.get("/org/inquiries/new-customers", params={"month": month})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["matching"] is True and body["month"] == month
    assert body["by_source"] == [{"source": "google_maps", "customers": 1, "first_orders_minor": 1_000_000}]
    assert body["via_inquiries"] == 1 and body["returning_via_inquiries"] == 1
    assert body["all_new_customers"] == 2  # Anh Tâm + walk-in (Chị Hoa bought before)
    assert row(fctx, b)["customer_was_new"] is False and row(fctx, a)["customer_was_new"] is True
    assert owner.get("/org/inquiries/new-customers", params={"month": "2020-01"}).status_code == 422
    assert owner.get("/org/inquiries/new-customers", params={"month": "2026-13"}).status_code == 422
    listed = owner.get("/org/inquiries").json()["inquiries"]
    assert {i["first_order_minor"] for i in listed if i["matched_at"]} == {1_000_000, 3_000_000}


def test_nc_099_11_customer_who_asked_twice_counts_once(fctx):
    """Review #222 M1: a call, then a Zalo message from the same person is one new customer, one first order."""
    owner = sign_in(fctx)
    first = ask(fctx)
    again = ask(fctx, source="zalo", name="Anh Tâm Zalo")
    s = seed(fctx)
    cust = customer(fctx, s)
    order(fctx, s, cust, now() + timedelta(hours=1), total=1_500_000)
    assert match(fctx) == 2
    a, b = row(fctx, first), row(fctx, again)
    assert a["counted_new"] is True and b["counted_new"] is False and b["customer_was_new"] is True
    assert a["stage"] == b["stage"] == "won"
    body = owner.get("/org/inquiries/new-customers", params={"month": datetime.now(VN).strftime("%Y-%m")}).json()
    assert body["via_inquiries"] == 1 and body["via_inquiries_minor"] == 1_500_000 and body["repeat_inquiries"] == 1
    assert body["by_source"] == [{"source": "google_maps", "customers": 1, "first_orders_minor": 1_500_000}]
    assert body["all_new_customers"] == 1
    # The database itself refuses a second counted inquiry for the same first order.
    with pytest.raises(DBAPIError), fctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE inquiries SET counted_new=true WHERE id=:id"), {"id": again})


def test_nc_099_12_customer_of_a_deleted_source_is_not_matched(fctx):
    """Review #222 L1: the customer row must come from a live source, even when its order's source is live."""
    iid = ask(fctx)
    s = seed(fctx)
    cust = customer(fctx, s)
    live = seed(fctx)
    with fctx["admin"].begin() as c:
        live.conn = c
        live.row("biz_orders", customer_id=cust, ordered_at=now() + timedelta(hours=1), total_minor=1_000_000)
        c.execute(text("UPDATE data_sources SET deleted_at=now(), status='deleted' WHERE id=:id"), {"id": s.source})
    assert match(fctx) == 0 and row(fctx, iid)["matched_at"] is None

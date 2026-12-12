"""ONE-128: the quotes page lists the quotes synced from the sales software (biz_quotes), their ONE code and
whether an order followed (same ONE code first, else the same customer); read-only, admin+, per month."""
# ruff: noqa: F811
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
import sales_pages
from sqlalchemy import text
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import Seed, mctx, seed_b  # noqa: F401
from test_first_orders099 import ask, fctx, row, seed  # noqa: F401
from test_ledger import as_role

VN = ZoneInfo("Asia/Ho_Chi_Minh")


@pytest.fixture
def qctx(fctx):
    yield fctx
    with fctx["admin"].begin() as c:
        c.execute(text("DELETE FROM biz_quotes WHERE organization_id IN (:a, :b)"), fctx)


def last_month():
    first = datetime.now(VN).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    start = (first - timedelta(days=1)).replace(day=1)
    return start, start.strftime("%Y-%m")


def put(ctx, s, table, **values):
    with ctx["admin"].begin() as c:
        s.conn = c
        return s.row(table, **values)


def get(client, **params):
    r = client.get("/org/synced-quotes", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def test_nc_128_01_month_quotes_ref_and_following_order(qctx):
    start, month = last_month()
    ref = row(qctx, ask(qctx))["ref"]
    s = seed(qctx)
    a = put(qctx, s, "biz_customers", code="KH-A", display_name="Khách\u200b A")
    b = put(qctx, s, "biz_customers", code="KH-B", display_name="Khách B")
    at = start + timedelta(days=3)
    put(qctx, s, "biz_quotes", external_id="q1", number="BG-1", customer_id=a, quoted_at=at, status="sent",
        total_minor=550_000, one_ref=ref)
    put(qctx, s, "biz_quotes", external_id="q2", number="BG-2", customer_id=b, quoted_at=at + timedelta(days=1),
        status="accepted", total_minor=2_000_000)
    put(qctx, s, "biz_quotes", external_id="q3", number="BG-3", customer_id=b, quoted_at=at + timedelta(days=2),
        status="draft", total_minor=9_000_000)
    put(qctx, s, "biz_quotes", external_id="q0", number="BG-0", customer_id=a, quoted_at=start - timedelta(days=2),
        status="sent", total_minor=1)  # previous month: not listed
    # A: an order of the same customer comes first, but the one carrying the ONE code wins.
    put(qctx, s, "biz_orders", external_id="DH-A1", customer_id=a, ordered_at=at + timedelta(hours=1), total_minor=100)
    put(qctx, s, "biz_orders", external_id="DH-A2", customer_id=a, ordered_at=at + timedelta(days=2), total_minor=550_000,
        extra=json.dumps({"one_ref": ref}))
    # B: an order before the quote or a cancelled one never counts; the next live one does (same customer).
    put(qctx, s, "biz_orders", external_id="DH-B0", customer_id=b, ordered_at=at - timedelta(days=1), total_minor=5)
    put(qctx, s, "biz_orders", external_id="DH-BX", customer_id=b, ordered_at=at + timedelta(days=1, hours=1),
        total_minor=7, status="Cancelled")
    put(qctx, s, "biz_orders", external_id="DH-B1", customer_id=b, ordered_at=at + timedelta(days=1, hours=2),
        total_minor=2_000_000)
    with qctx["admin"].begin() as c:
        gone = Seed(c, qctx["a"], qctx["owner"], entity="quotes", status="deleted")
        gone.row("biz_quotes", external_id="qx", number="BG-X", quoted_at=at, status="sent", total_minor=50_000_000)
    seed_b(qctx)
    with qctx["admin"].begin() as c:
        other = Seed(c, qctx["b"], qctx["b_user"], entity="quotes")
        other.row("biz_quotes", external_id="qb", number="B-only", quoted_at=at, status="sent", total_minor=1)

    body = get(qctx["client"], month=month)
    assert [q["number"] for q in body["quotes"]] == ["BG-3", "BG-2", "BG-1"]  # newest first; deleted source, tenant B out
    assert "B-only" not in json.dumps(body) and "BG-X" not in json.dumps(body)
    assert (body["count"], body["sent_minor"], body["with_ref"], body["ordered"]) == (3, 2_550_000, 1, 2)
    assert body["by_status"] == {"sent": 1, "accepted": 1, "draft": 1}
    q3, q2, q1 = body["quotes"]
    assert q1["one_ref"] == ref and q1["inquiry_id"] and q1["customer"] == "Khách A" and q1["customer_code"] == "KH-A"
    assert q1["order"]["code"] == "DH-A2" and q1["order"]["matched_by"] == "ref" and q1["order"]["total_minor"] == 550_000
    assert q2["order"]["code"] == "DH-B1" and q2["order"]["matched_by"] == "customer" and q2["one_ref"] is None
    assert q3["order"] is None and q3["status"] == "draft"  # B1 came before BG-3


def test_nc_128_02_month_checks_roles_and_empty(qctx):
    body = get(qctx["client"])
    assert body["quotes"] == [] and body["count"] == 0 and body["month"] == datetime.now(VN).strftime("%Y-%m")
    for bad in ("2026-13", "abc", "2999-01"):
        assert qctx["client"].get("/org/synced-quotes", params={"month": bad}).status_code == 422, bad
    viewer = as_role(qctx, "viewer")
    assert viewer.get("/org/synced-quotes").status_code == 403
    sign_in(qctx)


def test_nc_128_03_order_window_is_bounded():
    assert sales_pages.ORDER_AFTER_QUOTE_DAYS == 90 and sales_pages.MAX_QUOTES == 300


def test_nc_132_01_one_order_counts_for_one_quote_and_window(qctx, monkeypatch):
    start, month = last_month()
    s = seed(qctx)
    a = put(qctx, s, "biz_customers", code="KH-A", display_name="Khách A")
    b = put(qctx, s, "biz_customers", code="KH-B", display_name="Khách B")
    at = start + timedelta(days=2)
    put(qctx, s, "biz_quotes", external_id="q1", number="BG-1", customer_id=a, quoted_at=at, status="sent", total_minor=1)
    put(qctx, s, "biz_quotes", external_id="q2", number="BG-2", customer_id=a, quoted_at=at + timedelta(days=1),
        status="sent", total_minor=2)
    put(qctx, s, "biz_orders", external_id="DH-A", customer_id=a, ordered_at=at + timedelta(days=2), total_minor=2)
    # B: the only order comes 91 days after the quote → outside the window.
    put(qctx, s, "biz_quotes", external_id="q3", number="BG-3", customer_id=b, quoted_at=at, status="sent", total_minor=3)
    put(qctx, s, "biz_orders", external_id="DH-B", customer_id=b, ordered_at=at + timedelta(days=91), total_minor=3)
    body = get(qctx["client"], month=month)
    orders = {q["number"]: (q["order"] or {}).get("code") for q in body["quotes"]}
    assert orders == {"BG-1": None, "BG-2": "DH-A", "BG-3": None}  # the latest quote before the order takes it
    assert body["ordered"] == 1
    monkeypatch.setattr(sales_pages, "MAX_QUOTES", 1)
    short = get(qctx["client"], month=month)
    assert len(short["quotes"]) == 1 and short["truncated"] is True
    assert (short["count"], short["ordered"]) == (3, 1)  # counted over the whole month, not the rows shown

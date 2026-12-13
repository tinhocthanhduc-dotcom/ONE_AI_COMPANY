"""ONE-109: win-back and upsell cases leading to a quote, with the money they brought (PROCESSES.md P1b/P1c)."""
from datetime import UTC, datetime, time, timedelta
from uuid import uuid4

import cases
import pytest
import repurchase_p1
import sales_push
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import VN, Seed, mctx  # noqa: F401  (fixture)
from test_ledger import as_role


@pytest.fixture
def pctx(mctx):  # noqa: F811
    yield mctx
    with mctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("case_quotes", "app_outbox", "collection_subjects", "case_events", "cases", "staff_profiles"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), mctx)


def at(day):
    return datetime.combine(day, time(10), tzinfo=VN)


def seed(ctx):
    """lapsed: every 30 days, last 90 days ago; once: one order 130 days ago; recent_once: 40 days ago;
    small: lapsed but 300k; due: due now (P1's); big: ink every 30 days, 4 times, 3tr each; big_paper: same but
    paper only; busy_big: big ink buyer with an open repurchase case."""
    today = datetime.now(VN).date()
    with ctx["admin"].begin() as c:
        s = Seed(c, ctx["a"], ctx["owner"], entity="orders", synced=datetime.now(UTC))
        ink = s.row("biz_products", code="M12A", name="Hộp Mực HP 12A", price_minor=300_000, cost_minor=200_000)
        paper = s.row("biz_products", code="A4", name="Giấy A4 Double A", category="Giấy", price_minor=80_000)
        ids = {}
        plan = (("lapsed", 90, 3, 1_000_000, None), ("once", 130, 1, 2_000_000, None),
                ("recent_once", 40, 1, 2_000_000, None), ("small", 90, 3, 100_000, None), ("due", 30, 3, 900_000, None),
                ("big", 5, 4, 3_000_000, ink), ("big_paper", 5, 4, 3_000_000, paper), ("busy_big", 5, 4, 3_000_000, ink))
        for key, last, n, total, product in plan:
            ids[key] = s.row("biz_customers", code=f"KH-{key}", display_name=f"Khách {key} 0912345678")
            for i in range(n):
                order = s.row("biz_orders", customer_id=ids[key], ordered_at=at(today - timedelta(days=last + 30 * i)),
                              total_minor=total)
                if product:
                    s.row("biz_order_lines", order_id=order, product_id=product, quantity=10,
                          unit_price_minor=total // 10, line_total_minor=total)
    return ids, s


def open_due(ctx, now=None):
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        return sales_push.open_due(c, ctx["a"], now=now)


def case_for(ctx, customer, process=None):
    with ctx["admin"].connect() as c:
        return c.execute(text("""SELECT * FROM cases WHERE subject_type='customer' AND subject_ref=:r
          AND (CAST(:p AS text) IS NULL OR process_key = :p) ORDER BY created_at DESC LIMIT 1"""),
                         {"r": str(customer), "p": process}).mappings().first()


def shift(ctx, case_id, final=False, **values):
    sets = ", ".join(f"{k}=:{k}" for k in values)
    with ctx["admin"].begin() as c:
        if final:
            c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text(f"UPDATE cases SET {sets}, version=version+1 WHERE id=:id"), values | {"id": case_id})


def busy(ctx, customer, process="repurchase"):
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        cases.open_case(c, ctx["a"], cases.processes.get(process), title="Đang gọi", subject_type="customer",
                        subject_ref=str(customer))


def sales_staff(ctx):
    with ctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO staff_profiles(id, organization_id, user_id, department, capacity, updated_by)
          VALUES (:id, :a, :u, 'sales', 50, :o)"""), {"id": uuid4(), "a": ctx["a"], "u": ctx["viewer"], "o": ctx["owner"]})
    return as_role(ctx, "operator")


def test_nc_109_01_who_gets_a_case(pctx):
    ids, _s = seed(pctx)
    busy(pctx, ids["busy_big"])
    assert pctx["a"] in sales_push.due_organizations(engine())
    assert open_due(pctx) == {"winback": 2, "upsell": 1}
    assert open_due(pctx) == {"winback": 0, "upsell": 0}
    for key in ("recent_once", "small", "due", "big_paper"):
        assert case_for(pctx, ids[key]) is None, key
    assert case_for(pctx, ids["busy_big"])["process_key"] == "repurchase"  # someone already calls them
    big = case_for(pctx, ids["big"])
    assert (big["process_key"], big["step_key"], big["department"]) == ("upsell", "offer", "sales")
    assert "KH-big" in big["title"] and "12.000.000 đ" in big["title"] and "~12tr" in big["title"]
    assert "0912345678" not in big["title"]
    lapsed = case_for(pctx, ids["lapsed"])
    assert lapsed["process_key"] == "winback" and "90 ngày chưa mua" in lapsed["title"]
    assert case_for(pctx, ids["once"])["process_key"] == "winback"
    with pctx["admin"].connect() as c:
        hint = c.scalar(text("SELECT note FROM case_events WHERE case_id=:id AND kind='created'"), {"id": lapsed["id"]})
    assert "Gợi ý ưu đãi" in hint and "chủ quyết" in hint
    # The repurchase pass leaves alone a customer someone already calls (here: the big customer).
    with tenant_transaction(engine(), TenantContext(pctx["a"])) as c:
        repurchase_p1.open_due(c, pctx["a"])
    assert case_for(pctx, ids["big"])["process_key"] == "upsell"
    assert case_for(pctx, ids["due"])["process_key"] == "repurchase"


def test_nc_109_02_daily_limit_cap_and_expected_range(pctx, monkeypatch):
    seed(pctx)
    monkeypatch.setattr(sales_push, "WINBACK_PER_DAY", 1)
    assert open_due(pctx)["winback"] == 1
    assert open_due(pctx)["winback"] == 0  # one a day
    tomorrow = datetime.now(UTC) + timedelta(days=1)
    monkeypatch.setattr(sales_push, "WINBACK_MAX_OPEN", 1)
    assert open_due(pctx, now=tomorrow)["winback"] == 0  # one open already
    assert sales_push.expected_minor(1_000) == 10_000_000
    assert sales_push.expected_minor(99_000_000) == 30_000_000


def test_nc_109_03_to_quote_and_money(pctx):
    ids, s = seed(pctx)
    member = sales_staff(pctx)
    open_due(pctx)
    row = case_for(pctx, ids["big"])
    assert row["assignee_id"] == pctx["viewer"]
    done = f"/org/my/cases/{row['id']}/done"
    assert member.post(done, json={"note": "khách hẹn tuần sau"}).status_code == 200
    assert case_for(pctx, ids["big"])["step_key"] == "wait"
    shift(pctx, row["id"], step_key="call_again")
    assert member.post(done, json={"note": "xong"}).status_code == 422  # never into "quoting" without a quote
    # The admin cannot move it into "quoting" by hand either (the test clients share cookies: sign in again).
    assert sign_in(pctx).post(f"/org/cases/{row['id']}/advance", json={"to_step": "quoting"}).status_code == 409
    member = sign_in(pctx, "viewer")
    shift(pctx, case_for(pctx, ids["lapsed"])["id"], assignee_type="user", assignee_id=pctx["owner"])
    assert member.post(f"/org/my/cases/{case_for(pctx, ids['lapsed'])['id']}/to-quote", json={}).status_code == 404
    r = member.post(f"/org/my/cases/{row['id']}/to-quote", json={"note": "cần máy in A3, gọi 0987654321"})
    assert r.status_code == 200, r.text
    assert r.json()["quote_created"] is True and r.json()["masked_values"] >= 1
    moved = case_for(pctx, ids["big"], "upsell")
    assert moved["step_key"] == "quoting"
    quote = case_for(pctx, ids["big"], "quote")
    assert (quote["status"], quote["step_key"], quote["assignee_id"]) == ("open", "draft", pctx["viewer"])
    assert member.post(f"/org/my/cases/{row['id']}/to-quote", json={}).status_code == 409  # already quoting
    assert member.post(done, json={}).status_code == 409  # waits for the order
    with pctx["admin"].begin() as c:
        s.conn = c
        s.row("biz_orders", customer_id=ids["big"], ordered_at=datetime.now(UTC), total_minor=18_500_000)
    past = datetime.now(UTC) - timedelta(minutes=1)
    shift(pctx, row["id"], next_check_at=past)
    cases.run_due(engine(), pctx["a"])
    closed = case_for(pctx, ids["big"], "upsell")
    assert (closed["status"], closed["outcome_code"], closed["outcome_amount_minor"]) == ("done", "ordered", 18_500_000)
    month = datetime.now(VN).strftime("%Y-%m")
    body = sign_in(pctx).get("/org/sales-push", params={"month": month}).json()
    up = body["processes"]["upsell"]
    assert (up["opened"], up["quoted"], up["ordered"], up["money_minor"]) == (2, 1, 1, 18_500_000)  # big + busy_big (not busy here)
    assert body["money_minor"] == 18_500_000 and body["processes"]["winback"]["opened"] == 2


def test_nc_109_04_quote_closed_without_order_and_report_access(pctx):
    ids, _s = seed(pctx)
    open_due(pctx)
    row = case_for(pctx, ids["lapsed"])
    r = pctx["client"].post(f"/org/cases/{row['id']}/to-quote", json={})
    assert r.status_code == 200, r.text
    quote = case_for(pctx, ids["lapsed"], "quote")
    assert quote["assignee_id"] == pctx["owner"]  # nobody had the case: the admin who pressed gets the quote
    shift(pctx, quote["id"], status="done", outcome_code="price", closed_at=datetime.now(UTC), step_due_at=None,
          next_check_at=None)
    shift(pctx, row["id"], next_check_at=datetime.now(UTC) - timedelta(minutes=1))
    cases.run_due(engine(), pctx["a"])
    closed = case_for(pctx, ids["lapsed"], "winback")
    assert (closed["status"], closed["outcome_code"], closed["outcome_amount_minor"]) == ("done", "price", None)
    month = datetime.now(VN).strftime("%Y-%m")
    body = pctx["client"].get("/org/sales-push", params={"month": month}).json()
    assert body["processes"]["winback"]["lost"] == {"price": 1} and body["money_minor"] == 0
    for role in ("viewer", "operator"):
        assert as_role(pctx, role).get("/org/sales-push").status_code == 403, role
    owner = sign_in(pctx)
    for bad in ("2026-13", "x", "2099-01"):
        assert owner.get("/org/sales-push", params={"month": bad}).status_code == 422, bad
    # A case of another process has no "Chuyển sang báo giá".
    rep = case_for(pctx, ids["due"])
    assert rep is None
    busy(pctx, ids["due"])
    rep = case_for(pctx, ids["due"])
    assert owner.post(f"/org/cases/{rep['id']}/to-quote", json={}).status_code == 409


def test_nc_109_05_cool_down(pctx):
    ids, _s = seed(pctx)
    open_due(pctx)
    row = case_for(pctx, ids["once"])
    shift(pctx, row["id"], status="done", outcome_code="no_need", closed_at=datetime.now(UTC), step_due_at=None,
          next_check_at=None)
    tomorrow = datetime.now(UTC) + timedelta(days=1)
    assert open_due(pctx, now=tomorrow)["winback"] == 0  # closed today: not called again for 60 days
    shift(pctx, row["id"], final=True, created_at=datetime.now(UTC) - timedelta(days=61))
    assert open_due(pctx, now=tomorrow)["winback"] == 1


def test_nc_110_01_no_self_reported_sales_money(pctx):
    """Review #239 L1: "Xong" with an amount only on manual work and debt collection (staff KPI "đã thu")."""
    ids, _s = seed(pctx)
    member = sales_staff(pctx)
    open_due(pctx)
    row = case_for(pctx, ids["lapsed"])
    done = f"/org/my/cases/{row['id']}/done"
    assert member.post(done, json={"note": "đã gọi", "amount_minor": 50_000_000}).status_code == 422
    assert case_for(pctx, ids["lapsed"])["step_key"] == "call"
    assert member.post(done, json={"note": "đã gọi"}).status_code == 200
    with tenant_transaction(engine(), TenantContext(pctx["a"])) as c:
        repurchase_p1.open_due(c, pctx["a"])
    rep = case_for(pctx, ids["due"], "repurchase")
    shift(pctx, rep["id"], assignee_type="user", assignee_id=pctx["viewer"])
    assert member.post(f"/org/my/cases/{rep['id']}/done", json={"amount_minor": 7_000_000}).status_code == 422
    detail = member.get(f"/org/my/cases/{rep['id']}").json()["case"]
    assert detail["staff_amount"] is False
    with pctx["admin"].connect() as c:
        assert c.scalar(text("""SELECT count(*) FROM case_events WHERE organization_id=:a AND amount_minor IS NOT NULL"""),
                        pctx) == 0


def test_nc_110_02_repurchase_skips_customers_called_for_winback(pctx):
    """Review #239 L2: P1 leaves alone a customer due to buy again who has an open win-back/upsell case."""
    ids, _s = seed(pctx)
    busy(pctx, ids["due"], "winback")
    with tenant_transaction(engine(), TenantContext(pctx["a"])) as c:
        repurchase_p1.open_due(c, pctx["a"])
    assert case_for(pctx, ids["due"], "repurchase") is None
    with pctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("""UPDATE cases SET status='cancelled', closed_at=now(), step_due_at=NULL, next_check_at=NULL
          WHERE subject_ref=:r AND process_key='winback'"""), {"r": str(ids["due"])})
    with tenant_transaction(engine(), TenantContext(pctx["a"])) as c:
        repurchase_p1.open_due(c, pctx["a"])
    assert case_for(pctx, ids["due"], "repurchase")["status"] == "open"


def test_nc_110_03_hand_closed_money_apart(pctx):
    """Review #239 I1: an admin's own "ordered" amount is not mixed with money from the order data."""
    ids, _s = seed(pctx)
    open_due(pctx)
    row = case_for(pctx, ids["once"])
    owner = sign_in(pctx)
    r = owner.post(f"/org/cases/{row['id']}/advance",
                   json={"to_step": "done", "outcome": "ordered", "amount_minor": 99_000_000})
    assert r.status_code == 200, r.text
    body = owner.get("/org/sales-push", params={"month": datetime.now(VN).strftime("%Y-%m")}).json()
    assert (body["money_minor"], body["manual_money_minor"]) == (0, 99_000_000)
    assert body["processes"]["winback"]["ordered"] == 1

"""ONE-038 ONE's own ledger (ADR-0004): synthetic data in isolated PostgreSQL only."""
# Fixtures are imported from test_budget, so pytest arguments shadow the imports.
# ruff: noqa: F811
import os
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import ledger
import pytest
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_auth import sign_in
from test_budget import budget_context, context  # noqa: F401

UTC = ZoneInfo("UTC")
TABLES = ("ledger_einvoice_refs", "ledger_capital", "ledger_expenses", "ledger_payments", "ledger_invoices", "ledger_subscriptions",
          "ledger_customers", "ledger_plans")
MONTH = "2026-10"


@pytest.fixture
def lctx(budget_context, monkeypatch):
    ctx = budget_context
    monkeypatch.setenv("ONE_HOUSE_ORG_ID", str(ctx["a"]))
    yield ctx
    with ctx["admin"].begin() as c:
        for table in TABLES:
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a,:b)"), ctx)


def as_role(ctx, role):
    """Sign in the second user with the given role in the ONE organization."""
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role=:r WHERE id=:id"), {"r": role, "id": ctx["member_viewer"]})
    return sign_in(ctx, "viewer")


def setup_books(client):
    """One plan, two customers (one linked to org B), a subscription and a manual invoice."""
    plan = client.post("/org/ledger/plans", json={"code": "STD", "name": "Gói chuẩn", "monthly_price_minor": 2_000_000})
    assert plan.status_code == 201, plan.text
    return plan.json()["id"]


def customer(client, name, org=None):
    response = client.post("/org/ledger/customers", json={"name": name, "client_org_id": str(org) if org else None})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def invoice(client, cust, amount, issue="2026-11-05", due="2026-11-12", issue_it=True):
    body = client.post("/org/ledger/invoices", json={"customer_id": cust, "description": "Dịch vụ", "amount_minor": amount,
                                                     "issue_date": issue, "due_date": due})
    assert body.status_code == 201, body.text
    inv = body.json()
    if issue_it:
        assert client.post(f"/org/ledger/invoices/{inv['id']}/issue").status_code == 200
    return inv


def summary(client, start="2026-11-01", end="2026-11-30"):
    response = client.get("/org/ledger/summary", params={"from": start, "to": end})
    assert response.status_code == 200, response.text
    return response.json()


def test_nc_038_03_ledger_only_for_the_one_organization(lctx, monkeypatch):
    client = sign_in(lctx)
    assert client.get("/org/ledger/plans").json() == []
    assert client.get("/me").json()["ledger"] is True
    monkeypatch.setenv("ONE_HOUSE_ORG_ID", str(lctx["b"]))
    assert client.get("/org/ledger/plans").status_code == 404
    assert client.get("/me").json()["ledger"] is False
    assert client.post("/org/ledger/plans", json={"code": "X", "name": "x", "monthly_price_minor": 1}).status_code == 404
    for value in ("", "not-a-uuid"):
        monkeypatch.setenv("ONE_HOUSE_ORG_ID", value)
        assert client.get("/org/ledger/summary", params={"from": "2026-11-01", "to": "2026-11-30"}).status_code == 404
    monkeypatch.setenv("ONE_HOUSE_ORG_ID", str(lctx["a"]))
    setup_books(client)
    # RLS: another organization's transaction sees none of the ONE organization's books and cannot write them.
    with tenant_transaction(engine(), TenantContext(lctx["b"])) as c:
        assert c.scalar(text("SELECT count(*) FROM ledger_plans")) == 0
    with pytest.raises(DBAPIError) as exc, tenant_transaction(engine(), TenantContext(lctx["b"])) as c:
        c.execute(text("""INSERT INTO ledger_plans(id, organization_id, code, name, monthly_price_minor, created_by)
          VALUES (:id, :a, 'B', 'b', 1, :u)"""), {"id": uuid4(), "a": lctx["a"], "u": lctx["owner"]})
    assert exc.value.orig.sqlstate == "42501"


def test_nc_038_04_read_admin_write_owner(lctx):
    owner = sign_in(lctx)
    setup_books(owner)
    owner.post("/auth/logout")
    for role, read in (("viewer", 403), ("operator", 403), ("admin", 200)):
        client = as_role(lctx, role)
        assert client.get("/org/ledger/plans").status_code == read, role
        assert client.post("/org/ledger/expenses", json={"category": "server", "amount_minor": 1, "spent_on": "2026-11-01",
                                                         "description": "VPS"}).status_code == 403, role
        client.post("/auth/logout")


def test_nc_038_05_profit_cash_capital_and_receivables(lctx):
    client = sign_in(lctx)
    plan = setup_books(client)
    # Not linked to a platform organization: billed in advance (linked customers are billed by new customers, ONE-104).
    c1, c2 = customer(client, "Thành Đức"), customer(client, "Khách lẻ")
    sub = client.post("/org/ledger/subscriptions", json={"customer_id": c1, "plan_id": plan, "start_month": "2026-11"})
    assert sub.status_code == 201 and sub.json()["monthly_price_minor"] == 2_000_000
    drafts = client.post("/org/ledger/invoices/from-subscriptions", json={"month": "2026-11", "issue_date": "2026-11-01"})
    assert drafts.status_code == 201 and len(drafts.json()["created"]) == 1
    # Idempotent per subscription and month.
    again = client.post("/org/ledger/invoices/from-subscriptions", json={"month": "2026-11", "issue_date": "2026-11-01"})
    assert again.json()["created"] == []
    first = drafts.json()["created"][0]
    assert first["number"] == "ONE-2026-0001"
    assert client.post(f"/org/ledger/invoices/{first['id']}/issue").status_code == 200
    second = invoice(client, c2, 500_000, issue="2026-11-10", due="2026-11-20")
    assert second["number"] == "ONE-2026-0002"
    invoice(client, c2, 300_000, issue="2026-12-02", due="2026-12-09")  # next period
    invoice(client, c2, 999_000, issue_it=False)  # draft: not revenue
    pay = client.post("/org/ledger/payments", json={"invoice_id": first["id"], "amount_minor": 1_500_000,
                                                    "received_on": "2026-11-15", "method": "bank"})
    assert pay.status_code == 201
    for body in ({"category": "server", "amount_minor": 400_000, "spent_on": "2026-11-03", "description": "VPS"},
                 {"category": "other", "amount_minor": 100_000, "spent_on": "2026-11-20", "description": "Tên miền"}):
        assert client.post("/org/ledger/expenses", json=body).status_code == 201
    wrong = client.post("/org/ledger/expenses", json={"category": "other", "amount_minor": 7_000_000, "spent_on": "2026-11-21",
                                                      "description": "Nhập nhầm"}).json()["id"]
    assert client.post(f"/org/ledger/expenses/{wrong}/void", json={"reason": "Nhập nhầm số"}).status_code == 200
    assert client.post("/org/ledger/capital", json={"kind": "contribution", "amount_minor": 50_000_000,
                                                    "occurred_on": "2026-11-01"}).status_code == 201
    assert client.post("/org/ledger/capital", json={"kind": "withdrawal", "amount_minor": 1_000_000,
                                                    "occurred_on": "2026-11-30"}).status_code == 201
    body = summary(client)
    assert body["pnl"] == {"revenue_minor": 2_500_000, "expenses_minor": {"ai": 0, "server": 400_000, "other": 100_000},
                           "expenses_total_minor": 500_000, "profit_minor": 2_000_000, "collected_minor": 1_500_000,
                           "invoices_issued": 2}
    pos = body["position"]
    assert (pos["receivables_minor"], pos["overdue_minor"], pos["overdue_invoices"]) == (1_000_000, 1_000_000, 2)
    assert (pos["mrr_minor"], pos["active_subscriptions"], pos["invoices_draft"]) == (2_000_000, 1, 1)
    assert pos["cash_minor"] == 50_000_000 - 1_000_000 + 1_500_000 - 500_000
    assert (pos["retained_earnings_minor"], pos["equity_minor"]) == (2_000_000, 51_000_000)
    assert [(c["name"], c["revenue_minor"], c["collected_minor"]) for c in body["customers"]] == [
        ("Thành Đức", 2_000_000, 1_500_000), ("Khách lẻ", 500_000, 0)]
    # Ending the subscription: no drafts after the end month, MRR drops.
    assert client.post(f"/org/ledger/subscriptions/{sub.json()['id']}/end", json={"end_month": "2026-11"}).status_code == 200
    assert client.post("/org/ledger/invoices/from-subscriptions",
                       json={"month": "2026-12", "issue_date": "2026-12-01"}).json()["created"] == []
    assert summary(client, "2026-12-01", "2026-12-31")["position"]["mrr_minor"] == 0
    # Nothing was sent or requested: books only.
    with lctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM approvals WHERE organization_id=:a"), lctx) == 0
        assert c.scalar(text("SELECT count(*) FROM outbound_actions WHERE organization_id=:a"), lctx) == 0
        actions = {r[0] for r in c.execute(text("SELECT action FROM audit_events WHERE organization_id=:a AND action LIKE 'ledger.%'"), lctx)}
    assert {"ledger.plan.create", "ledger.invoice.issue", "ledger.payment.create", "ledger.expense.void",
            "ledger.capital.create", "ledger.subscription.end"} <= actions


def test_nc_038_06_payments_never_exceed_the_invoice(lctx):
    client = sign_in(lctx)
    setup_books(client)
    cust = customer(client, "Khách")
    draft = invoice(client, cust, 1_000_000, issue_it=False)

    def pay(inv, amount):
        return client.post("/org/ledger/payments", json={"invoice_id": inv, "amount_minor": amount,
                                                         "received_on": "2026-11-15", "method": "cash"})
    assert pay(draft["id"], 1).status_code == 409  # drafts take no payment
    client.post(f"/org/ledger/invoices/{draft['id']}/issue")
    assert pay(draft["id"], 600_000).status_code == 201
    assert pay(draft["id"], 400_001).status_code == 409
    second = pay(draft["id"], 400_000)
    assert second.status_code == 201
    # An invoice with live payments cannot be voided; void the payment first.
    assert client.post(f"/org/ledger/invoices/{draft['id']}/void", json={"reason": "Sai"}).status_code == 409
    assert client.post(f"/org/ledger/payments/{second.json()['id']}/void", json={"reason": "Trùng"}).status_code == 200
    assert pay(draft["id"], 400_000).status_code == 201  # the voided payment frees its amount
    # Even the application role cannot bypass the trigger with SQL.
    with pytest.raises(DBAPIError) as exc, tenant_transaction(engine(), TenantContext(lctx["a"])) as c:
        c.execute(text("""INSERT INTO ledger_payments(id, organization_id, invoice_id, amount_minor, received_on, method, created_by)
          VALUES (:id, :a, :inv, 1, '2026-11-16', 'cash', :u)"""), {"id": uuid4(), "a": lctx["a"], "inv": draft["id"], "u": lctx["owner"]})
    assert exc.value.orig.sqlstate == "23514"


def test_nc_038_07_documents_cannot_be_edited_or_deleted(lctx):
    client = sign_in(lctx)
    setup_books(client)
    cust = customer(client, "Khách")
    inv = invoice(client, cust, 1_000_000)
    client.post("/org/ledger/expenses", json={"category": "server", "amount_minor": 5, "spent_on": "2026-11-01", "description": "x"})
    statements = (
        "UPDATE ledger_invoices SET amount_minor = 1",
        "UPDATE ledger_invoices SET status = 'draft', issued_at = NULL, issued_by = NULL",
        "UPDATE ledger_expenses SET amount_minor = 1",
        "UPDATE ledger_plans SET monthly_price_minor = 1",
        "UPDATE ledger_customers SET client_org_id = NULL",
        "DELETE FROM ledger_invoices",
        "DELETE FROM ledger_expenses",
        "TRUNCATE ledger_capital",
        ("INSERT INTO ledger_invoices(id, organization_id, number, customer_id, description, amount_minor, issue_date, due_date, "
         "created_by, status) VALUES (gen_random_uuid(), :a, 'ONE-2026-9999', :c, 'x', 1, '2026-11-01', '2026-11-01', :u, 'issued')"),
    )
    for sql in statements:
        with pytest.raises(DBAPIError) as exc, tenant_transaction(engine(), TenantContext(lctx["a"])) as c:
            c.execute(text(sql), {"a": lctx["a"], "c": cust, "u": lctx["owner"]})
        assert exc.value.orig.sqlstate == "42501", sql
    # Void needs a reason and is final.
    assert client.post(f"/org/ledger/invoices/{inv['id']}/void", json={"reason": "  "}).status_code == 422
    assert client.post(f"/org/ledger/invoices/{inv['id']}/void", json={"reason": "Sai khách"}).status_code == 200
    assert client.post(f"/org/ledger/invoices/{inv['id']}/void", json={"reason": "lại"}).status_code == 409
    assert client.post(f"/org/ledger/invoices/{inv['id']}/issue").status_code == 409
    with pytest.raises(DBAPIError) as exc, tenant_transaction(engine(), TenantContext(lctx["a"])) as c:
        c.execute(text("UPDATE ledger_invoices SET status='issued' WHERE id=:id"), {"id": inv["id"]})
    assert exc.value.orig.sqlstate == "42501"
    assert summary(client)["pnl"]["revenue_minor"] == 0


def _usage(ctx, org, run, amount, at):
    with ctx["admin"].begin() as c:
        call = uuid4()
        for kind in ("reserve", "actual", "release"):
            c.execute(text("""INSERT INTO usage_ledger(id,organization_id,task_run_id,call_id,provider,model,kind,amount_minor,created_at)
              VALUES (:id,:o,:run,:call,'fake','fake',:kind,:amount,:at)"""),
              {"id": uuid4(), "o": org, "run": run, "call": call, "kind": kind, "amount": amount, "at": at})


def _org_b_run(ctx):
    """A task run in organization B, so B can have AI usage of its own."""
    agent, task, run = uuid4(), uuid4(), uuid4()
    with ctx["admin"].begin() as c:
        c.execute(text("INSERT INTO memberships(id,organization_id,user_id,role,status) VALUES (:id,:b,:u,'owner','active')"),
                  {"id": uuid4(), "b": ctx["b"], "u": ctx["owner"]})
        c.execute(text("INSERT INTO agents(id,organization_id,role_key,status) VALUES (:id,:b,'test','active')"), {"id": agent, "b": ctx["b"]})
        c.execute(text("""INSERT INTO tasks(id,organization_id,title,input,state,assignee_type,agent_id,created_by,idempotency_key,request_hash)
          VALUES (:id,:b,'fake','{}','ready','agent',:agent,:u,:key,:hash)"""),
                  {"id": task, "b": ctx["b"], "u": ctx["owner"], "agent": agent, "key": str(uuid4()), "hash": "0" * 64})
        c.execute(text("UPDATE tasks SET state='running' WHERE id=:id"), {"id": task})
        c.execute(text("INSERT INTO task_runs(id,organization_id,task_id,attempt,worker_id,status,agent_id) VALUES (:id,:b,:t,1,:u,'running',:agent)"),
                  {"id": run, "b": ctx["b"], "t": task, "u": ctx["owner"], "agent": agent})
    return run


def test_nc_038_08_ai_cost_import_closed_month_once_audited_at_source(lctx, monkeypatch):
    client = sign_in(lctx)
    setup_books(client)
    b_run = _org_b_run(lctx)
    in_month = datetime(2026, 10, 15, 3, tzinfo=UTC)
    _usage(lctx, lctx["a"], lctx["run"], 1_000, in_month)
    _usage(lctx, lctx["b"], b_run, 25_000, in_month)
    _usage(lctx, lctx["b"], b_run, 9_999, datetime(2026, 11, 1, 3, tzinfo=UTC))  # next month (VN time)
    cust = customer(client, "Thành Đức", lctx["b"])
    # The current month is not closed yet.
    monkeypatch.setattr(ledger, "today", lambda: date(2026, 10, 31))
    assert client.post("/org/ledger/expenses/import-ai", json={"month": MONTH}).status_code == 409
    monkeypatch.setattr(ledger, "today", lambda: date(2026, 11, 1))
    first = client.post("/org/ledger/expenses/import-ai", json={"month": MONTH})
    assert first.status_code == 201, first.text
    got = {(i["source_org_id"], i["amount_minor"]) for i in first.json()["imported"]}
    assert got == {(str(lctx["a"]), 1_000), (str(lctx["b"]), 25_000)}
    again = client.post("/org/ledger/expenses/import-ai", json={"month": MONTH}).json()
    assert again["imported"] == [] and again["skipped"] == 2
    with lctx["admin"].connect() as c:
        reads = c.execute(text("""SELECT organization_id, actor_type, metadata->>'house_org', metadata->>'month' FROM audit_events
          WHERE action='ledger.ai_cost_read' AND organization_id IN (:a,:b)"""), lctx).all()
    assert sorted((str(r[0]), r[1], r[2], r[3]) for r in reads) == sorted(
        [(str(lctx["a"]), "system", str(lctx["a"]), MONTH), (str(lctx["b"]), "system", str(lctx["a"]), MONTH)])
    body = summary(client, "2026-10-01", "2026-10-31")
    assert body["pnl"]["expenses_minor"]["ai"] == 26_000
    assert [(c["customer_id"], c["ai_cost_minor"], c["margin_minor"]) for c in body["customers"]] == [(cust, 25_000, -25_000)]
    # Re-import after voiding the row of one source only.
    row = next(i["id"] for i in first.json()["imported"] if i["source_org_id"] == str(lctx["b"]))
    assert client.post(f"/org/ledger/expenses/{row}/void", json={"reason": "Nhập lại"}).status_code == 200
    assert [i["source_org_id"] for i in client.post("/org/ledger/expenses/import-ai", json={"month": MONTH}).json()["imported"]] == [str(lctx["b"])]
    # Organization B's own transaction never sees the ONE organization's books.
    with tenant_transaction(engine(), TenantContext(lctx["b"])) as c:
        assert c.scalar(text("SELECT count(*) FROM ledger_expenses")) == 0


@pytest.mark.parametrize(("path", "body"), [
    ("/org/ledger/plans", {"code": "bad code", "name": "x", "monthly_price_minor": 1}),
    ("/org/ledger/plans", {"code": "X", "name": "x", "monthly_price_minor": -1}),
    ("/org/ledger/plans", {"code": "X", "name": "x y", "monthly_price_minor": 1}),
    ("/org/ledger/expenses", {"category": "salary", "amount_minor": 1, "spent_on": "2026-11-01", "description": "x"}),
    ("/org/ledger/expenses", {"category": "server", "amount_minor": 0, "spent_on": "2026-11-01", "description": "x"}),
    ("/org/ledger/expenses", {"category": "server", "amount_minor": 1, "spent_on": "2026-11-01", "description": "x", "pay_now": True}),
    ("/org/ledger/capital", {"kind": "loan", "amount_minor": 1, "occurred_on": "2026-11-01"}),
    ("/org/ledger/expenses/import-ai", {"month": "2026-13"}),
    ("/org/ledger/invoices/from-subscriptions", {"month": "11/2026", "issue_date": "2026-11-01"}),
])
def test_nc_038_09_bad_input_refused(lctx, path, body):
    client = sign_in(lctx)
    assert client.post(path, json=body).status_code == 422
    with lctx["admin"].connect() as c:
        assert all(c.scalar(text(f"SELECT count(*) FROM {t} WHERE organization_id=:a"), lctx) == 0 for t in TABLES)


def test_nc_038_10_customer_cannot_link_the_one_organization(lctx):
    client = sign_in(lctx)
    assert client.post("/org/ledger/customers", json={"name": "ONE", "client_org_id": str(lctx["a"])}).status_code == 422
    customer(client, "B", lctx["b"])
    assert client.post("/org/ledger/customers", json={"name": "B lần hai", "client_org_id": str(lctx["b"])}).status_code == 409


def test_downgrade_refuses_to_drop_ledger(lctx, monkeypatch):
    client = sign_in(lctx)
    setup_books(client)
    env = os.environ | {"DATABASE_URL": os.environ["MIGRATION_DATABASE_URL"]}
    here = os.path.dirname(__file__)
    down = subprocess.run(["alembic", "downgrade", "021_sales_reports"], cwd=here, env=env, capture_output=True, text=True, check=False)
    assert down.returncode != 0 and "ledger data would be lost" in down.stderr
    with lctx["admin"].connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == "099_platform_owner_password"


def test_summary_range_limits():
    for start, end in ((date(2026, 1, 2), date(2026, 1, 1)), (date(2025, 1, 1), date(2026, 1, 2))):
        with pytest.raises(ValueError):
            ledger.validate_range(start, end)
    assert ledger.month_end(date(2026, 2, 1)) == date(2026, 2, 28)
    assert ledger.parse_month("2026-11") == date(2026, 11, 1)
    for bad in ("2026-1", "2026/11", "26-11-01", 202611):
        with pytest.raises(ValueError):
            ledger.parse_month(bad)
    assert ledger.next_invoice_number.__doc__ and timedelta  # keep imports used


def test_nc_039_01_concurrent_payments_never_exceed_the_invoice(lctx):
    """ONE-038 review L1: many requests paying one invoice at the same moment stay within its amount."""
    client = sign_in(lctx)
    setup_books(client)
    inv = invoice(client, customer(client, "Khách"), 1_000_000)
    workers = 12
    barrier = threading.Barrier(workers)

    def pay(_):
        try:
            with tenant_transaction(engine(), TenantContext(lctx["a"])) as c:
                barrier.wait(timeout=10)
                c.execute(text("""INSERT INTO ledger_payments(id, organization_id, invoice_id, amount_minor, received_on, method, created_by)
                  VALUES (:id, :a, :inv, 300000, '2026-11-15', 'cash', :u)"""),
                          {"id": uuid4(), "a": lctx["a"], "inv": inv["id"], "u": lctx["owner"]})
            return True
        except DBAPIError as exc:
            assert exc.orig.sqlstate == "23514"
            return False
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(pay, range(workers)))
    with lctx["admin"].connect() as c:
        total = c.scalar(text("SELECT sum(amount_minor) FROM ledger_payments WHERE invoice_id=:i AND status='recorded'"), {"i": inv["id"]})
    assert results.count(True) == 3 and total == 900_000


def test_nc_039_02_database_recomputes_imported_ai_cost(lctx):
    """ONE-038 review I1: the application role cannot record a made-up AI cost with plain SQL."""
    b_run = _org_b_run(lctx)
    _usage(lctx, lctx["b"], b_run, 25_000, datetime(2026, 10, 15, 3, tzinfo=UTC))

    def insert(amount, month="2026-10-01"):
        with tenant_transaction(engine(), TenantContext(lctx["a"])) as c:
            c.execute(text("""INSERT INTO ledger_expenses(id, organization_id, category, amount_minor, spent_on, description,
                source, source_org_id, period_month, created_by)
              VALUES (:id, :a, 'ai', :amount, '2026-10-31', 'AI', 'cost_report', :b, :m, :u)"""),
                      {"id": uuid4(), "a": lctx["a"], "b": lctx["b"], "m": month, "amount": amount, "u": lctx["owner"]})
            # The trigger reads under org B's context and gives the caller's context back.
            assert c.scalar(text("SELECT current_setting('app.organization_id', true)")) == str(lctx["a"])
            return c.scalar(text("SELECT count(*) FROM ledger_expenses WHERE source_org_id=:b"), lctx)

    current = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date().replace(day=1).isoformat()
    for amount, month in ((0, "2026-10-01"), (1, "2026-10-01"), (99_999_999, "2026-10-01"), (0, current)):
        with pytest.raises(DBAPIError) as exc:
            insert(amount, month)
        assert exc.value.orig.sqlstate == "23514"
    assert insert(25_000) == 1
    # A manual AI expense is still the owner's own entry and is not checked against usage.
    with tenant_transaction(engine(), TenantContext(lctx["a"])) as c:
        c.execute(text("""INSERT INTO ledger_expenses(id, organization_id, category, amount_minor, spent_on, description, created_by)
          VALUES (:id, :a, 'ai', 7, '2026-10-31', 'Thuê bao AI', :u)"""), {"id": uuid4(), "a": lctx["a"], "u": lctx["owner"]})

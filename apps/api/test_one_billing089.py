"""ONE-089: ONE's own billing round (monthly drafts + collection cases) in the ONE organization only."""
# ruff: noqa: F811
from datetime import date, timedelta

import cases
import ledger
import one_billing
import pytest
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_auth import sign_in
from test_budget import budget_context, context  # noqa: F401
from test_ledger import customer, invoice, lctx, setup_books  # noqa: F401


@pytest.fixture
def bctx(lctx):
    yield lctx
    with lctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("app_outbox", "collection_subjects", "case_events", "cases"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), lctx)


def run(ctx, on, fn=one_billing.bill_month):
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        return fn(c, ctx["a"], on)


def case(ctx, process, ref):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM cases WHERE process_key=:p AND subject_ref=:r"),
                         {"p": process, "r": str(ref)}).mappings().first()


def tick(ctx, case_id):
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE cases SET next_check_at = now() - interval '1 minute', version=version+1 WHERE id=:id"),
                  {"id": case_id})
    return cases.run_due(engine(), ctx["a"])


def subscribed(client, start="2026-10"):
    plan = setup_books(client)
    cust = customer(client, "Công ty Khách ONE")
    r = client.post("/org/ledger/subscriptions", json={"customer_id": cust, "plan_id": plan, "start_month": start})
    assert r.status_code == 201, r.text
    return cust


def drafts(ctx, month):
    with ctx["admin"].connect() as c:
        return c.execute(text("""SELECT id, status, amount_minor, due_date, created_by FROM ledger_invoices
          WHERE organization_id=:a AND period_month=:m"""), {"a": ctx["a"], "m": month}).mappings().all()


def test_nc_089_01_drafts_the_month_once_in_the_window(bctx):
    owner = sign_in(bctx)
    subscribed(owner)
    assert run(bctx, date(2026, 11, 6)) is None  # outside the first days of the month
    assert drafts(bctx, date(2026, 11, 1)) == []
    assert run(bctx, date(2026, 11, 2)) == 1
    rows = drafts(bctx, date(2026, 11, 1))
    assert len(rows) == 1 and rows[0]["status"] == "draft" and rows[0]["amount_minor"] == 2_000_000
    assert rows[0]["due_date"] == date(2026, 11, 2) + timedelta(days=ledger.DEFAULT_DUE_DAYS)
    assert rows[0]["created_by"] == bctx["owner"]
    row = case(bctx, "one_bill", "2026-11")
    assert row["status"] == "open" and row["assignee_id"] == bctx["owner"] and "2.000.000 đ" in row["title"]
    assert run(bctx, date(2026, 11, 3)) is None  # once a month
    # A draft the owner voids is not drafted again by the worker.
    assert owner.post(f"/org/ledger/invoices/{rows[0]['id']}/void", json={"reason": "tặng tháng"}).status_code == 200
    assert run(bctx, date(2026, 11, 4)) is None
    assert [r["status"] for r in drafts(bctx, date(2026, 11, 1))] == ["void"]
    with bctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM audit_events WHERE organization_id=:a AND action='ledger.invoice.auto_draft'"),
                        bctx) == 1


def test_nc_089_02_month_case_closes_when_no_draft_is_left(bctx):
    owner = sign_in(bctx)
    subscribed(owner)
    run(bctx, date(2026, 11, 1))
    row = case(bctx, "one_bill", "2026-11")
    tick(bctx, row["id"])
    assert case(bctx, "one_bill", "2026-11")["status"] == "open"
    inv = drafts(bctx, date(2026, 11, 1))[0]
    assert owner.post(f"/org/ledger/invoices/{inv['id']}/issue").status_code == 200
    tick(bctx, row["id"])
    done = case(bctx, "one_bill", "2026-11")
    assert done["status"] == "done" and done["outcome_code"] == "issued"


def test_nc_089_07_title_counts_drafts_the_owner_made_first(bctx):
    owner = sign_in(bctx)
    subscribed(owner)
    r = owner.post("/org/ledger/invoices/from-subscriptions", json={"month": "2026-11", "issue_date": "2026-11-01"})
    assert r.status_code == 201, r.text
    assert run(bctx, date(2026, 11, 2)) == 0
    row = case(bctx, "one_bill", "2026-11")
    assert row["status"] == "open" and "1 hóa đơn nháp, 2.000.000 đ" in row["title"]


def test_nc_089_08_button_does_not_redraft_a_voided_month(bctx):
    """The owner's button skips only live invoices: after a void it drafts again (by hand, on purpose)."""
    owner = sign_in(bctx)
    subscribed(owner)
    body = {"month": "2026-11", "issue_date": "2026-11-01"}
    first = owner.post("/org/ledger/invoices/from-subscriptions", json=body).json()["created"]
    assert len(first) == 1
    assert owner.post("/org/ledger/invoices/from-subscriptions", json=body).json()["created"] == []
    assert owner.post(f"/org/ledger/invoices/{first[0]['id']}/void", json={"reason": "sai"}).status_code == 200
    assert len(owner.post("/org/ledger/invoices/from-subscriptions", json=body).json()["created"]) == 1


def test_nc_089_03_empty_month_is_closed_at_once(bctx):
    sign_in(bctx)
    assert run(bctx, date(2026, 12, 1)) == 0
    row = case(bctx, "one_bill", "2026-12")
    assert row["status"] == "done" and "không có gói" in row["title"]


def test_nc_089_04_collection_case_for_overdue_issued_invoices(bctx):
    owner = sign_in(bctx)
    cust = customer(owner, "Công ty Nợ Phí")
    on = date(2026, 11, 20)
    late = invoice(owner, cust, 1_000_000, issue="2026-11-01", due="2026-11-10")
    recent = invoice(owner, cust, 500_000, issue="2026-11-10", due="2026-11-18")  # inside the grace days
    draft = invoice(owner, cust, 700_000, issue="2026-11-01", due="2026-11-05", issue_it=False)
    paid = invoice(owner, cust, 300_000, issue="2026-11-01", due="2026-11-05")
    r = owner.post("/org/ledger/payments", json={"invoice_id": paid["id"], "amount_minor": 300_000,
                                                 "received_on": "2026-11-06", "method": "bank"})
    assert r.status_code == 201, r.text
    r = owner.post("/org/ledger/payments", json={"invoice_id": late["id"], "amount_minor": 400_000,
                                                 "received_on": "2026-11-12", "method": "bank"})
    assert r.status_code == 201, r.text
    assert run(bctx, on, one_billing.open_overdue) == 1
    assert run(bctx, on, one_billing.open_overdue) == 0  # idempotent
    for inv in (recent, draft, paid):
        assert case(bctx, "one_collect", inv["id"]) is None
    row = case(bctx, "one_collect", late["id"])
    assert row["step_key"] == "remind1" and row["department"] == "finance"
    assert "600.000 đ" in row["title"] and late["number"] in row["title"] and "Công ty Nợ Phí" in row["title"]
    assert row["assignee_id"] == bctx["owner"]  # no finance staff: the owner
    # Paying the rest closes the case on the next check.
    r = owner.post("/org/ledger/payments", json={"invoice_id": late["id"], "amount_minor": 600_000,
                                                 "received_on": "2026-11-21", "method": "bank"})
    assert r.status_code == 201, r.text
    tick(bctx, row["id"])
    done = case(bctx, "one_collect", late["id"])
    assert done["status"] == "done" and done["outcome_code"] == "paid" and done["outcome_amount_minor"] == 1_000_000
    # A collection case is opened once per invoice, even after it closed.
    assert run(bctx, on, one_billing.open_overdue) == 0


def test_nc_089_05_collection_moves_on_time_and_voiding_closes(bctx):
    owner = sign_in(bctx)
    cust = customer(owner, "Công ty Chậm")
    late = invoice(owner, cust, 1_000_000, issue="2026-11-01", due="2026-11-05")
    run(bctx, date(2026, 11, 20), one_billing.open_overdue)
    row = case(bctx, "one_collect", late["id"])
    assert owner.post(f"/org/cases/{row['id']}/advance", json={"to_step": "wait1"}).status_code == 200
    row = case(bctx, "one_collect", late["id"])
    tick(bctx, row["id"])
    assert case(bctx, "one_collect", late["id"])["step_key"] == "wait1"  # 4 days not passed
    with bctx["admin"].begin() as c:
        c.execute(text("UPDATE cases SET step_started_at = step_started_at - interval '5 days', version=version+1 WHERE id=:id"),
                  {"id": row["id"]})
    tick(bctx, row["id"])
    assert case(bctx, "one_collect", late["id"])["step_key"] == "remind2"
    assert owner.post(f"/org/ledger/invoices/{late['id']}/void", json={"reason": "xuất nhầm"}).status_code == 200
    tick(bctx, row["id"])
    done = case(bctx, "one_collect", late["id"])
    assert done["status"] == "done" and done["outcome_code"] == "not_needed"


def test_nc_089_06_worker_pass_only_in_the_one_organization(bctx, monkeypatch):
    """run() does nothing outside the ONE organization (review #202 L1)."""
    owner = sign_in(bctx)
    subscribed(owner)
    with tenant_transaction(engine(), TenantContext(bctx["b"])) as c:
        assert one_billing.run(c, bctx["b"], date(2026, 11, 1)) == {"drafted": None, "collect_opened": 0}
    monkeypatch.setenv("ONE_HOUSE_ORG_ID", str(bctx["b"]))
    assert run(bctx, date(2026, 11, 1), one_billing.run) == {"drafted": None, "collect_opened": 0}
    with bctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM cases WHERE organization_id IN (:a, :b)"), bctx) == 0
    assert drafts(bctx, date(2026, 11, 1)) == []
    monkeypatch.setenv("ONE_HOUSE_ORG_ID", str(bctx["a"]))
    assert drafts(bctx, date(2026, 11, 1)) == []
    assert run(bctx, date(2026, 11, 1), one_billing.run) == {"drafted": 1, "collect_opened": 0}

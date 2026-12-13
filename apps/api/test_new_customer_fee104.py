"""ONE-104: fee per approved new customer, no monthly fee without one (house = org B, client = org A)."""
# ruff: noqa: F811
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import cases
import ledger
import new_customer_fee
import one_billing
import pytest
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_auth import sign_in
from test_budget import budget_context, context  # noqa: F401
from test_ledger import lctx  # noqa: F401

PRICE = 2_000_000


@pytest.fixture
def fctx(lctx, monkeypatch):
    ctx = lctx
    house, client = ctx["b"], ctx["a"]
    monkeypatch.setenv("ONE_HOUSE_ORG_ID", str(house))
    ctx["house"], ctx["client_org"] = house, client
    ctx["house_owner"] = uuid4()
    ids = {"plan": uuid4(), "cust": uuid4(), "sub": uuid4()}
    with ctx["admin"].begin() as c:
        c.execute(text("INSERT INTO users(id,email,display_name,status) VALUES (:u,:e,'House','active')"),
                  {"u": ctx["house_owner"], "e": f"house-{uuid4().hex[:8]}@example.test"})
        c.execute(text("""INSERT INTO memberships(id,organization_id,user_id,role,status)
          VALUES (:id,:b,:u,'owner','active')"""), {"id": uuid4(), "b": house, "u": ctx["house_owner"]})
        c.execute(text("""INSERT INTO ledger_plans(id,organization_id,code,name,monthly_price_minor,created_by)
          VALUES (:plan,:b,'TANGTRUONG','Tăng trưởng',:p,:u)"""), ids | {"b": house, "p": PRICE, "u": ctx["house_owner"]})
        c.execute(text("""INSERT INTO ledger_customers(id,organization_id,name,client_org_id,created_by)
          VALUES (:cust,:b,'Công ty Khách',:a,:u)"""), ids | {"b": house, "a": client, "u": ctx["house_owner"]})
        c.execute(text("""INSERT INTO ledger_subscriptions(id,organization_id,customer_id,plan_id,monthly_price_minor,
            start_month,created_by) VALUES (:sub,:b,:cust,:plan,:p,'2026-01-01',:u)"""),
                  ids | {"b": house, "p": PRICE, "u": ctx["house_owner"]})
    ctx.update(ids)
    yield ctx
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("ledger_new_customer_months", "new_customer_reviews", "app_outbox", "collection_subjects", "case_events", "cases", "inquiries",
                      "audit_events", "ledger_invoices", "ledger_subscriptions", "ledger_customers", "ledger_plans"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), ctx)
        c.execute(text("DELETE FROM memberships WHERE user_id=:u"), {"u": ctx["house_owner"]})
        c.execute(text("DELETE FROM users WHERE id=:u"), {"u": ctx["house_owner"]})


def counted(ctx, month, n, org=None):
    """n inquiries ONE counted as new customers with a first order in `month` (synthetic rows)."""
    out = []
    with ctx["admin"].begin() as c:
        for k in range(n):
            iid = uuid4()
            at = datetime(month.year, month.month, 10 + k, 3, tzinfo=UTC)
            c.execute(text("""INSERT INTO inquiries(id, organization_id, name, phone, source, created_by, received_at,
                matched_at, matched_by, customer_id, customer_name, first_order_id, first_order_at, first_order_minor,
                customer_was_new, counted_new)
              VALUES (:id, :org, :name, '0912345678', 'google_maps', :u, :recv, :at, 'phone', :cust, 'KH', :ord, :at,
                1500000, true, true)"""),
                      {"id": iid, "org": org or ctx["client_org"], "name": f"Khách {k}", "u": ctx["owner"],
                       "recv": at - timedelta(days=1), "at": at, "cust": uuid4(), "ord": uuid4()})
            out.append(str(iid))
    return out


def months_back(n):
    month = ledger.today().replace(day=1)
    for _ in range(n):
        month = new_customer_fee.previous_month(month)
    return month


def rows(ctx, sql, **params):
    with ctx["admin"].connect() as c:
        return c.execute(text(sql), ctx | params).mappings().all()


def test_nc_104_01_owner_approves_the_list_once(fctx):
    month = months_back(2)
    ids = counted(fctx, month, 3)
    counted(fctx, new_customer_fee.next_month(month), 1)  # another month: not in the list
    owner = sign_in(fctx)
    ref = month.isoformat()[:7]
    got = owner.get(f"/org/new-customer-reviews?month={ref}").json()
    assert got["ready"] and got["review"] is None and got["fee_each_minor"] == 300_000
    assert sorted(c["id"] for c in got["customers"]) == sorted(ids)
    assert owner.get("/org/new-customer-reviews?month=2020-01").status_code == 422
    body = {"month": ref, "excluded_ids": [ids[0]]}
    assert owner.post("/org/new-customer-reviews", json=body).status_code == 422  # leaving one out needs a note
    bad = {"month": ref, "excluded_ids": [str(uuid4())], "note": "x"}
    assert owner.post("/org/new-customer-reviews", json=bad).status_code == 422
    r = owner.post("/org/new-customer-reviews", json=body | {"note": "khách cũ đổi số"})
    assert r.status_code == 201, r.text
    review = r.json()["review"]
    assert (review["counted"], review["excluded"], review["approved"]) == (3, 1, 2)
    assert [c["excluded"] for c in r.json()["customers"] if c["id"] == ids[0]] == [True]
    assert owner.post("/org/new-customer-reviews", json={"month": ref}).status_code == 409
    audit = rows(fctx, """SELECT metadata FROM audit_events WHERE organization_id=:a
      AND action='new_customer_review.approve'""")
    assert len(audit) == 1 and audit[0]["metadata"] == {"month": ref, "counted": 3, "excluded": 1}
    # Written once: one_app cannot change or delete it.
    with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(fctx["client_org"])) as c:
        c.execute(text("UPDATE new_customer_reviews SET approved = 3"))
    with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(fctx["client_org"])) as c:
        c.execute(text("DELETE FROM new_customer_reviews"))


def test_nc_104_02_only_the_owner_approves_and_not_before_the_month_settles(fctx, monkeypatch):
    month = months_back(1)
    from test_ledger import as_role
    admin = as_role(fctx, "admin")
    ref = month.isoformat()[:7]
    assert admin.get(f"/org/new-customer-reviews?month={ref}").status_code == 200
    assert admin.post("/org/new-customer-reviews", json={"month": ref}).status_code == 403
    owner = sign_in(fctx)
    monkeypatch.setattr(ledger, "today", lambda: new_customer_fee.next_month(month) + timedelta(days=1))
    got = owner.get(f"/org/new-customer-reviews?month={ref}").json()
    assert got["ready"] is False
    assert owner.post("/org/new-customer-reviews", json={"month": ref}).status_code == 422


def fee_round(ctx, on):
    return one_billing.fee_round(engine(), ctx["house"], on)


def test_nc_104_03_month_billed_in_arrears_after_approval(fctx):
    month = date(2026, 12, 1)
    ids = counted(fctx, month, 3)
    assert fee_round(fctx, date(2027, 1, 2)) == {"recorded": 0, "waiting": 0}  # not settled yet
    assert fee_round(fctx, date(2027, 1, 3)) == {"recorded": 0, "waiting": 1}
    assert fee_round(fctx, date(2027, 1, 4)) == {"recorded": 0, "waiting": 1}
    ask = rows(fctx, "SELECT * FROM cases WHERE organization_id=:a AND process_key='new_customer_review'")
    assert len(ask) == 1 and ask[0]["subject_ref"] == "2026-12" and ask[0]["assignee_id"] == fctx["owner"]
    assert "3 khách mới" in ask[0]["title"]
    with tenant_transaction(engine(), TenantContext(fctx["client_org"])) as c:
        new_customer_fee.approve(c, fctx["client_org"], fctx["owner"], month, [ids[0]], "trùng", date(2027, 1, 4))
    assert fee_round(fctx, date(2027, 1, 5)) == {"recorded": 1, "waiting": 0}
    inv = rows(fctx, "SELECT * FROM ledger_invoices WHERE organization_id=:b")
    assert len(inv) == 1 and inv[0]["amount_minor"] == PRICE + 2 * 300_000 and inv[0]["status"] == "draft"
    assert inv[0]["period_month"] == month and inv[0]["subscription_id"] == fctx["sub"]
    assert "2 khách mới" in inv[0]["description"] and inv[0]["created_by"] == fctx["house_owner"]
    rec = rows(fctx, "SELECT * FROM ledger_new_customer_months WHERE organization_id=:b")
    assert len(rec) == 1 and (rec[0]["counted"], rec[0]["excluded"], rec[0]["approved"]) == (3, 1, 2)
    assert rec[0]["invoice_id"] == inv[0]["id"] and rec[0]["fee_each_minor"] == 300_000
    bill = rows(fctx, "SELECT * FROM cases WHERE organization_id=:b AND process_key='one_fee_bill'")
    assert len(bill) == 1 and bill[0]["subject_ref"] == str(inv[0]["id"])
    assert fee_round(fctx, date(2027, 1, 6)) == {"recorded": 0, "waiting": 0}  # once
    # The client's case closes by itself; ONE's read is in the client's audit, with numbers only.
    with fctx["admin"].begin() as c:
        c.execute(text("UPDATE cases SET next_check_at = now() - interval '1 minute', version=version+1 WHERE id=:id"),
                  {"id": ask[0]["id"]})
    cases.run_due(engine(), fctx["client_org"])
    assert rows(fctx, "SELECT status FROM cases WHERE id=:id", id=ask[0]["id"])[0]["status"] == "done"
    reads = rows(fctx, """SELECT metadata FROM audit_events WHERE organization_id=:a
      AND action='ledger.new_customers_read' ORDER BY created_at""")
    assert [r["metadata"]["approved"] for r in reads] == [None, None, 2]
    # ONE's issue case closes once the invoice is issued.
    with tenant_transaction(engine(), TenantContext(fctx["house"])) as c:
        c.execute(text("UPDATE ledger_invoices SET status='issued', issued_at=now(), issued_by=:u WHERE id=:id"),
                  {"u": fctx["house_owner"], "id": inv[0]["id"]})
    with fctx["admin"].begin() as c:
        c.execute(text("UPDATE cases SET next_check_at = now() - interval '1 minute', version=version+1 WHERE id=:id"),
                  {"id": bill[0]["id"]})
    cases.run_due(engine(), fctx["house"])
    assert rows(fctx, "SELECT status FROM cases WHERE id=:id", id=bill[0]["id"])[0]["status"] == "done"


def test_nc_104_04_no_new_customer_no_monthly_fee(fctx):
    month = date(2026, 12, 1)
    counted(fctx, date(2026, 11, 1), 2)  # an earlier month does not count for December
    assert fee_round(fctx, date(2027, 1, 3)) == {"recorded": 1, "waiting": 0}
    assert rows(fctx, "SELECT * FROM ledger_invoices WHERE organization_id=:b") == []
    rec = rows(fctx, "SELECT * FROM ledger_new_customer_months WHERE organization_id=:b")
    assert len(rec) == 1 and rec[0]["approved"] == 0 and rec[0]["invoice_id"] is None and rec[0]["period_month"] == month
    assert rows(fctx, "SELECT * FROM cases WHERE organization_id IN (:a, :b)") == []
    waived = rows(fctx, """SELECT metadata FROM audit_events WHERE organization_id=:b
      AND action='ledger.new_customer_month'""")
    assert waived[0]["metadata"]["waived"] is True


def test_nc_104_05_monthly_drafts_skip_subscriptions_billed_by_new_customers(fctx):
    with tenant_transaction(engine(), TenantContext(fctx["house"])) as c:
        ledger.lock(c, fctx["house"], "invoices")
        made = ledger.draft_from_subscriptions(c, fctx["house"], fctx["house_owner"], date(2027, 1, 1),
                                               date(2027, 1, 1), date(2027, 1, 8))
    assert made == []
    # An unlinked customer of the same plan is still billed in advance.
    with fctx["admin"].begin() as c:
        cust, sub = uuid4(), uuid4()
        c.execute(text("""INSERT INTO ledger_customers(id,organization_id,name,created_by)
          VALUES (:c,:b,'Khách ngoài',:u)"""), {"c": cust, "b": fctx["house"], "u": fctx["house_owner"]})
        c.execute(text("""INSERT INTO ledger_subscriptions(id,organization_id,customer_id,plan_id,monthly_price_minor,
            start_month,created_by) VALUES (:s,:b,:c,:p,1000000,'2026-01-01',:u)"""),
                  {"s": sub, "c": cust, "b": fctx["house"], "p": fctx["plan"], "u": fctx["house_owner"]})
    with tenant_transaction(engine(), TenantContext(fctx["house"])) as c:
        made = ledger.draft_from_subscriptions(c, fctx["house"], fctx["house_owner"], date(2027, 1, 1),
                                               date(2027, 1, 1), date(2027, 1, 8))
    assert len(made) == 1


def test_nc_104_06_invoiced_by_hand_or_unpaid_plans_are_left_alone(fctx):
    counted(fctx, date(2026, 12, 1), 1)
    with tenant_transaction(engine(), TenantContext(fctx["house"])) as c:
        ledger.insert_invoice(c, fctx["house"], fctx["house_owner"], fctx["cust"], "tay", PRICE, date(2027, 1, 1),
                              date(2027, 1, 8), fctx["sub"], date(2026, 12, 1))
    with tenant_transaction(engine(), TenantContext(fctx["client_org"])) as c:
        new_customer_fee.approve(c, fctx["client_org"], fctx["owner"], date(2026, 12, 1), [], "", date(2027, 1, 3))
    fee_round(fctx, date(2027, 1, 3))
    assert len(rows(fctx, "SELECT * FROM ledger_invoices WHERE organization_id=:b")) == 1
    assert rows(fctx, "SELECT * FROM ledger_new_customer_months WHERE organization_id=:b") == []
    # A free subscription (trial) is never billed by new customers.
    with fctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE ledger_subscriptions SET monthly_price_minor = 0 WHERE id=:sub"), fctx)
    assert fee_round(fctx, date(2027, 1, 4)) == {"recorded": 0, "waiting": 0}


def test_nc_104_07_house_report_and_other_organizations(fctx, monkeypatch):
    counted(fctx, date(2026, 12, 1), 1)
    monkeypatch.setattr(ledger, "today", lambda: date(2027, 1, 3))
    client = sign_in(fctx)
    assert client.get("/org/ledger/new-customer-months").status_code == 404  # org A is not ONE
    fee_round(fctx, date(2027, 1, 3))
    with tenant_transaction(engine(), TenantContext(fctx["house"])) as c:
        waiting = one_billing.fee_due(c, date(2027, 1, 3))
    assert [w["subscription_id"] for w in waiting] == [fctx["sub"]]
    monkeypatch.setenv("ONE_HOUSE_ORG_ID", str(fctx["client_org"]))
    report = client.get("/org/ledger/new-customer-months?month=2026-12")
    assert report.status_code == 200 and report.json()["waiting"] == [] and report.json()["months"] == []


def test_nc_104_08_two_subscriptions_pay_the_fee_once(fctx):
    """Review #231 M1: a customer with two subscriptions in a month (upgrade, add-on) pays each plan, the fee once."""
    with fctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO ledger_subscriptions(id,organization_id,customer_id,plan_id,monthly_price_minor,
            start_month,created_by) VALUES (:s,:b,:cust,:plan,500000,'2026-12-01',:u)"""),
                  {"s": uuid4(), "b": fctx["house"], "cust": fctx["cust"], "plan": fctx["plan"], "u": fctx["house_owner"]})
    month = date(2026, 12, 1)
    counted(fctx, month, 2)
    with tenant_transaction(engine(), TenantContext(fctx["client_org"])) as c:
        new_customer_fee.approve(c, fctx["client_org"], fctx["owner"], month, [], "", date(2027, 1, 3))
    assert fee_round(fctx, date(2027, 1, 3)) == {"recorded": 2, "waiting": 0}
    inv = rows(fctx, "SELECT amount_minor FROM ledger_invoices WHERE organization_id=:b ORDER BY amount_minor")
    assert [r["amount_minor"] for r in inv] == [500_000, PRICE + 2 * 300_000]
    rec = rows(fctx, "SELECT fee_count FROM ledger_new_customer_months WHERE organization_id=:b ORDER BY fee_count")
    assert [r["fee_count"] for r in rec] == [0, 2]
    # The database refuses a second fee for the same customer and month.
    other = rows(fctx, "SELECT * FROM ledger_new_customer_months WHERE organization_id=:b AND fee_count = 0")[0]
    with pytest.raises(DBAPIError), fctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO ledger_new_customer_months(id, organization_id, customer_id, subscription_id,
            period_month, counted, excluded, approved, fee_count, fee_each_minor, plan_minor, invoice_id, approved_at)
          VALUES (:id, :b, :c, :s, '2026-12-01', 2, 0, 2, 2, 300000, 0, :inv, now())"""),
                  {"id": uuid4(), "b": fctx["house"], "c": fctx["cust"], "s": other["subscription_id"],
                   "inv": other["invoice_id"]})


def test_nc_104_09_late_approval_is_still_billed(fctx):
    """Review #231 M2: a month approved after the next month closed is still billed and shown as waiting until then."""
    dec, jan = date(2026, 12, 1), date(2027, 1, 1)
    counted(fctx, dec, 1)
    counted(fctx, jan, 1)
    assert fee_round(fctx, date(2027, 2, 10)) == {"recorded": 0, "waiting": 2}
    with tenant_transaction(engine(), TenantContext(fctx["house"])) as c:
        assert [w["month"] for w in one_billing.fee_due(c, date(2027, 2, 10))] == [dec, jan]
    with tenant_transaction(engine(), TenantContext(fctx["client_org"])) as c:
        new_customer_fee.approve(c, fctx["client_org"], fctx["owner"], dec, [], "", date(2027, 2, 11))
    assert fee_round(fctx, date(2027, 2, 11)) == {"recorded": 1, "waiting": 1}
    inv = rows(fctx, "SELECT period_month, amount_minor FROM ledger_invoices WHERE organization_id=:b")
    assert [(r["period_month"], r["amount_minor"]) for r in inv] == [(dec, PRICE + 300_000)]
    # Months before the new way of billing (FEE_FROM) are never billed by this round.
    with tenant_transaction(engine(), TenantContext(fctx["house"])) as c:
        assert [w["month"] for w in one_billing.fee_due(c, date(2027, 2, 11))] == [jan]
        assert one_billing.fee_due(c, date(2026, 12, 20)) == []


def test_nc_105_01_not_approved_in_7_days_one_approves_the_whole_list(fctx, monkeypatch):
    """Founder 11/12/2026: no approval within 7 days of the case -> ONE approves all, closes the case, bills."""
    month = date(2026, 12, 1)
    counted(fctx, month, 2)
    assert fee_round(fctx, date(2027, 1, 3)) == {"recorded": 0, "waiting": 1}
    ask = rows(fctx, "SELECT * FROM cases WHERE organization_id=:a AND process_key='new_customer_review'")[0]
    assert "7 ngày" in ask["title"]
    with fctx["admin"].begin() as c:  # 6 days: still waiting
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE cases SET created_at = now() - interval '6 days' WHERE id=:id"), {"id": ask["id"]})
    assert fee_round(fctx, date(2027, 1, 9)) == {"recorded": 0, "waiting": 1}
    with fctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE cases SET created_at = now() - interval '7 days 1 minute' WHERE id=:id"), {"id": ask["id"]})
    assert fee_round(fctx, date(2027, 1, 10)) == {"recorded": 1, "waiting": 0}
    review = rows(fctx, "SELECT * FROM new_customer_reviews WHERE organization_id=:a")
    assert len(review) == 1 and review[0]["auto_approved"] and review[0]["approved_by"] is None
    assert (review[0]["counted"], review[0]["approved"]) == (2, 2)
    inv = rows(fctx, "SELECT amount_minor FROM ledger_invoices WHERE organization_id=:b")
    assert [r["amount_minor"] for r in inv] == [PRICE + 2 * 300_000]
    closed = rows(fctx, "SELECT status, outcome_code FROM cases WHERE id=:id", id=ask["id"])[0]
    assert (closed["status"], closed["outcome_code"]) == ("done", "approved")
    note = rows(fctx, "SELECT note FROM case_events WHERE case_id=:id ORDER BY created_at DESC LIMIT 1", id=ask["id"])
    assert "tự duyệt" in note[0]["note"]
    audit = rows(fctx, """SELECT metadata FROM audit_events WHERE organization_id=:a
      AND action='new_customer_review.auto_approve'""")
    assert audit[0]["metadata"] == {"month": "2026-12", "counted": 2, "days": 7}
    monkeypatch.setattr(ledger, "today", lambda: date(2027, 1, 10))
    owner = sign_in(fctx)
    got = owner.get("/org/new-customer-reviews?month=2026-12")
    assert got.status_code == 200 and got.json()["review"]["auto_approved"] is True
    # The database keeps an automatic approval free of exclusions and of a person.
    with pytest.raises(DBAPIError), fctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO new_customer_reviews(id, organization_id, month, counted, approved, auto_approved,
            approved_by) VALUES (:id, :a, '2026-11-01', 0, 0, true, :u)"""), {"id": uuid4(), "a": fctx["client_org"],
                                                                            "u": fctx["owner"]})


def test_nc_105_02_month_invoiced_by_hand_keeps_its_fee_off_other_plans(fctx):
    """Review #231 L1 + I1: a plan invoiced by hand is skipped and the fee does not move onto the other plan."""
    second = uuid4()
    with fctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO ledger_subscriptions(id,organization_id,customer_id,plan_id,monthly_price_minor,
            start_month,created_by) VALUES (:s,:b,:cust,:plan,500000,'2026-12-01',:u)"""),
                  {"s": second, "b": fctx["house"], "cust": fctx["cust"], "plan": fctx["plan"], "u": fctx["house_owner"]})
    month = date(2026, 12, 1)
    counted(fctx, month, 1)
    with tenant_transaction(engine(), TenantContext(fctx["house"])) as c:
        ledger.insert_invoice(c, fctx["house"], fctx["house_owner"], fctx["cust"], "tay", PRICE, date(2027, 1, 2),
                              date(2027, 1, 9), fctx["sub"], month)
    with tenant_transaction(engine(), TenantContext(fctx["client_org"])) as c:
        new_customer_fee.approve(c, fctx["client_org"], fctx["owner"], month, [], "", date(2027, 1, 3))
    assert fee_round(fctx, date(2027, 1, 3)) == {"recorded": 1, "waiting": 0}
    rec = rows(fctx, "SELECT subscription_id, fee_count FROM ledger_new_customer_months WHERE organization_id=:b")
    assert [(r["subscription_id"], r["fee_count"]) for r in rec] == [(second, 0)]
    inv = rows(fctx, "SELECT description, amount_minor FROM ledger_invoices WHERE organization_id=:b ORDER BY amount_minor")
    assert [r["amount_minor"] for r in inv] == [500_000, PRICE] and "khách mới" not in inv[0]["description"]
    with tenant_transaction(engine(), TenantContext(fctx["house"])) as c:
        assert one_billing.fee_due(c, date(2027, 1, 4)) == []  # the plan invoiced by hand is not waiting


def test_nc_105_03_voided_invoice_keeps_the_month_settled(fctx):
    """Review #231 I2 (decided): voiding the drafted invoice does not redraft it; the owner invoices by hand."""
    month = date(2026, 12, 1)
    counted(fctx, month, 1)
    with tenant_transaction(engine(), TenantContext(fctx["client_org"])) as c:
        new_customer_fee.approve(c, fctx["client_org"], fctx["owner"], month, [], "", date(2027, 1, 3))
    fee_round(fctx, date(2027, 1, 3))
    inv = rows(fctx, "SELECT id FROM ledger_invoices WHERE organization_id=:b")[0]
    with tenant_transaction(engine(), TenantContext(fctx["house"])) as c:
        c.execute(text("""UPDATE ledger_invoices SET status='void', voided_at=now(), voided_by=:u, void_reason='giảm'
          WHERE id=:id"""), {"u": fctx["house_owner"], "id": inv["id"]})
    assert fee_round(fctx, date(2027, 1, 4)) == {"recorded": 0, "waiting": 0}
    assert len(rows(fctx, "SELECT id FROM ledger_invoices WHERE organization_id=:b")) == 1

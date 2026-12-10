"""ONE-091: the morning brief of the ONE organization shows ONE's own business (plan O6)."""
# ruff: noqa: F811
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import text
from test_auth import sign_in
from test_budget import budget_context, context  # noqa: F401
from test_ledger import customer, invoice, lctx, setup_books  # noqa: F401
from test_one_lead_cases090 import kctx, lead  # noqa: F401
from test_one_leads057 import octx  # noqa: F401

VN = ZoneInfo("Asia/Ho_Chi_Minh")


def test_nc_091_01_brief_has_one_figures_only_in_the_one_organization(kctx, monkeypatch):
    owner = sign_in(kctx)
    today = datetime.now(VN).date()
    month = today.strftime("%Y-%m")
    plan = setup_books(owner)
    paying = customer(owner, "Khách Trả Phí")
    free = customer(owner, "Khách Dùng Thử")
    for cust, price in ((paying, None), (free, 0)):
        body = {"customer_id": cust, "plan_id": plan, "start_month": month}
        if price is not None:
            body["monthly_price_minor"] = price
        assert owner.post("/org/ledger/subscriptions", json=body).status_code == 201
    past = (today - timedelta(days=20)).isoformat()
    due = (today - timedelta(days=5)).isoformat()
    late = invoice(owner, paying, 1_500_000, issue=past, due=due)
    r = owner.post("/org/ledger/payments", json={"invoice_id": late["id"], "amount_minor": 500_000,
                                                 "received_on": due, "method": "bank"})
    assert r.status_code == 201, r.text
    settled = invoice(owner, paying, 300_000, issue=past, due=due)  # overdue but paid in full: not counted
    r = owner.post("/org/ledger/payments", json={"invoice_id": settled["id"], "amount_minor": 300_000,
                                                 "received_on": due, "method": "bank"})
    assert r.status_code == 201, r.text
    invoice(owner, paying, 700_000, issue=today.isoformat(), due=today.isoformat(), issue_it=False)
    old = lead(owner)
    lead(owner, "Shop Mới", "moi@example.invalid")
    with kctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE one_leads SET received_at = now() - interval '2 days' WHERE id=:id"), {"id": old})
    b = owner.get("/org/briefs/live/morning").json()["brief"]
    one = b["one"]
    assert one["mrr_minor"] == 2_000_000 and one["paying"] == 1 and one["free"] == 1
    assert one["drafts"] == 1 and one["drafts_minor"] == 700_000
    assert one["overdue"] == 1 and one["overdue_minor"] == 1_000_000
    assert one["leads_open"] == 2 and one["leads_new_late"] == 1 and one["leads_last_7_days"] == 2
    keys = [a["key"] for a in b["next_actions"]]
    assert keys[:3] == ["one_leads_late", "one_overdue", "one_drafts"]
    assert "Khách Trả Phí" not in str(one) and "@" not in str(one)
    # Any other organization: no ONE section, no ONE actions.
    monkeypatch.setenv("ONE_HOUSE_ORG_ID", str(kctx["b"]))
    b = owner.get("/org/briefs/live/morning").json()["brief"]
    assert b["one"] is None and not any(a["key"].startswith("one_") for a in b["next_actions"])
    monkeypatch.setenv("ONE_HOUSE_ORG_ID", str(kctx["a"]))

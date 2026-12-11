"""ONE's own billing round (ONE-089; plan "Quy trình của chính công ty ONE", O2). Runs only in the ONE organization.

Two case processes on top of the ONE ledger (ONE-038):

* "Phát hành hóa đơn tháng" (one_bill): in the first BILL_WINDOW days of a month (Vietnam date), the worker drafts
  one invoice per paid subscription active that month (same rule as the owner's "from subscriptions" button) and
  opens one case for the owner to issue them. The case closes by itself once no draft of that month is left. A month
  gets this case once: drafts the owner voids are not drafted again. Subscriptions added later are drafted by hand.
* "Thu tiền khách ONE" (one_collect): an issued invoice still not paid GRACE days after its due date gets one case:
  remind1 -> wait1 (4 days) -> remind2 -> wait2 (7 days) -> owner (extend, pause service or write off). At every step
  a check reads the ledger: paid in full (payments recorded by hand or matched from the bank feed) -> "paid"; voided
  -> "not_needed".

Nothing here sends a message, issues an invoice, records a payment or suspends a customer: people do that, the
owner approves. An invoice gets one collection case ever.
"""
import logging
from datetime import timedelta
from uuid import uuid4

import audit
import cases
import ledger
import new_customer_fee
import processes
from processes import DONE, CheckResult, Process, Step
from sqlalchemy import text

BILL_KEY = "one_bill"
BILL_SUBJECT = "ledger_month"
COLLECT_KEY = "one_collect"
COLLECT_SUBJECT = "ledger_invoice"
BILL_WINDOW = 5  # days at the start of a month in which the drafts are made
GRACE = timedelta(days=3)
WAIT1 = timedelta(days=4)
WAIT2 = timedelta(days=7)
OPEN_PER_PASS = 50
LOGGER = logging.getLogger("one.billing")
COLLECT_OUTCOMES = ("paid", "extended", "paused", "write_off", "not_needed")
H = timedelta(hours=1)


def _vnd(minor):
    return f"{int(minor):,}".replace(",", ".") + " đ"


def _owner(conn, org):
    return conn.scalar(text("""SELECT user_id FROM memberships WHERE organization_id=:org AND role='owner'
      AND status='active' AND deleted_at IS NULL ORDER BY created_at, user_id LIMIT 1"""), {"org": org})


# --- Phát hành hóa đơn tháng -------------------------------------------------------------------------------------

def drafts_left(conn, row):
    """Close the month's case once none of its drafts is left (all issued or voided)."""
    left = conn.scalar(text("""SELECT count(*) FROM ledger_invoices WHERE status = 'draft'
      AND period_month = CAST(:m AS date)"""), {"m": row["subject_ref"] + "-01"})
    if left == 0:
        return CheckResult(DONE, "Không còn hóa đơn nháp của tháng này.", "issued")
    return None


BILL = processes.register(Process(
    key=BILL_KEY, version=1, title="Phát hành hóa đơn tháng", outcomes=("issued",),
    steps=(
        Step("issue", "Xem và phát hành hóa đơn tháng (xuất hóa đơn ngoài ONE rồi bấm Đã phát hành)", "finance",
             "C", timedelta(days=3), (DONE,), check=drafts_left, check_every=H, assign_to="owner"),
    ),
))


def bill_month(conn, org, on):
    """Draft the month's invoices and open the owner's case, once per month, inside BILL_WINDOW.
    Returns the number of drafts made, or None when nothing was due. Call in the ONE organization's transaction."""
    if on.day > BILL_WINDOW:
        return None
    month = on.replace(day=1)
    ref = month.isoformat()[:7]
    ledger.lock(conn, org, "invoices")
    if conn.scalar(text("SELECT 1 FROM cases WHERE process_key=:p AND subject_type=:s AND subject_ref=:r"),
                   {"p": BILL_KEY, "s": BILL_SUBJECT, "r": ref}) is not None:
        return None
    owner = _owner(conn, org)
    if owner is None:
        return None
    created = ledger.draft_from_subscriptions(conn, org, owner, month, on, on + timedelta(days=ledger.DEFAULT_DUE_DAYS))
    count, total = conn.execute(text("""SELECT count(*), coalesce(sum(amount_minor), 0) FROM ledger_invoices
      WHERE status = 'draft' AND period_month = :m"""), {"m": month}).one()
    if count == 0:
        # Nothing to issue: still mark the month as done so it is not looked at again.
        title = f"Hóa đơn tháng {month.strftime('%m/%Y')}: không có gói nào cần thu"
    else:
        title = f"Phát hành hóa đơn tháng {month.strftime('%m/%Y')}: {count} hóa đơn nháp, {_vnd(total)}"
    case_id, _new = cases.open_case(conn, org, BILL, title=title[:200], assignee_type="user", assignee_id=owner,
                                    subject_type=BILL_SUBJECT, subject_ref=ref)
    audit.record(conn, org, "ledger.invoice.auto_draft", actor_type="system", target_type="case", target_id=case_id,
                 metadata={"month": ref, "created": len(created)})
    if count == 0:
        row = conn.execute(text("SELECT * FROM cases WHERE id=:id"), {"id": case_id}).mappings().first()
        cases.advance(conn, org, row, DONE, actor_type="system", note="Không có hóa đơn nào.", outcome_code="issued")
    return len(created)


# --- Phí theo khách mới (ONE-104) ------------------------------------------------------------------------------

FEE_KEY = "one_fee_bill"
FEE_SUBJECT = "ledger_invoice"


def fee_drafted(conn, row):
    status = conn.scalar(text("SELECT status FROM ledger_invoices WHERE id = CAST(:id AS uuid)"),
                         {"id": row["subject_ref"]})
    if status != "draft":
        return CheckResult(DONE, "Hóa đơn đã phát hành hoặc đã hủy.", "issued")
    return None


FEE_BILL = processes.register(Process(
    key=FEE_KEY, version=1, title="Phát hành hóa đơn gói + phí khách mới", outcomes=("issued",),
    steps=(
        Step("issue", "Xem và phát hành hóa đơn (gói tháng trước + phí khách mới khách đã duyệt)", "finance", "C",
             timedelta(days=3), (DONE,), check=fee_drafted, check_every=H, assign_to="owner"),
    ),
))


def last_fee_month(on):
    """The latest month whose new customers are settled on `on`."""
    month = new_customer_fee.previous_month(on)
    return month if new_customer_fee.ready(month, on) else new_customer_fee.previous_month(month)


def fee_due(conn, on):
    """(subscription, month) pairs billed by new customers and not settled yet: paid subscriptions of customers linked
    to a platform organization, every settled month from FEE_FROM (at most MAX_BACK months back) that has neither a
    recorded month nor an invoice made by hand. Oldest first."""
    last = last_fee_month(on)
    first = max(new_customer_fee.FEE_FROM, ledger.months_before(last, new_customer_fee.MAX_BACK - 1))
    if last < first:
        return []
    return conn.execute(text("""SELECT s.id AS subscription_id, s.customer_id, s.monthly_price_minor, c.client_org_id,
        c.name AS customer_name, p.name AS plan_name, CAST(m.month AS date) AS month
      FROM ledger_subscriptions s
      JOIN ledger_customers c ON c.organization_id = s.organization_id AND c.id = s.customer_id
      JOIN ledger_plans p ON p.organization_id = s.organization_id AND p.id = s.plan_id
      CROSS JOIN LATERAL generate_series(greatest(s.start_month, CAST(:first AS date)),
        least(coalesce(s.end_month, CAST(:last AS date)), CAST(:last AS date)), interval '1 month') AS m(month)
      WHERE s.monthly_price_minor > 0 AND c.client_org_id IS NOT NULL
        AND NOT EXISTS (SELECT 1 FROM ledger_new_customer_months n WHERE n.organization_id = s.organization_id
          AND n.subscription_id = s.id AND n.period_month = CAST(m.month AS date))
        AND NOT EXISTS (SELECT 1 FROM ledger_invoices i WHERE i.organization_id = s.organization_id
          AND i.subscription_id = s.id AND i.period_month = CAST(m.month AS date) AND i.status <> 'void')
      ORDER BY m.month, s.customer_id, s.created_at, s.id"""), {"first": first, "last": last}).mappings().all()


def record_fee_month(conn, org, sub, month, numbers, on):
    """Write the month's numbers once and draft its arrears invoice (none when nobody was approved). The fee goes on
    the first subscription of the customer recorded for the month; its other subscriptions carry the plan price only.
    A voided invoice keeps its month settled: the owner decided, and invoices by hand if needed (review #231 I2).
    Returns the invoice id or None. Call in the ONE organization's transaction."""
    ledger.lock(conn, org, "invoices")
    if conn.scalar(text("""SELECT 1 FROM ledger_new_customer_months WHERE subscription_id = :s AND period_month = :m"""),
                   {"s": sub["subscription_id"], "m": month}) is not None:
        return None
    if conn.scalar(text("""SELECT 1 FROM ledger_invoices WHERE subscription_id = :s AND period_month = :m
        AND status <> 'void'"""), {"s": sub["subscription_id"], "m": month}) is not None:
        return None  # invoiced by hand already: the owner settles that month
    fee = new_customer_fee.FEE_MINOR
    charged = conn.scalar(text("""SELECT 1 FROM ledger_new_customer_months WHERE customer_id = :c AND period_month = :m
      AND fee_count > 0"""), {"c": sub["customer_id"], "m": month}) is not None
    # Another plan of the customer invoiced by hand for the month: the owner settles that month's fee by hand too
    # (review #231 I1), so it does not move onto this plan.
    by_hand = conn.scalar(text("""SELECT 1 FROM ledger_invoices i WHERE i.customer_id = :c AND i.period_month = :m
      AND i.status <> 'void' AND NOT EXISTS (SELECT 1 FROM ledger_new_customer_months n
        WHERE n.organization_id = i.organization_id AND n.invoice_id = i.id)"""),
      {"c": sub["customer_id"], "m": month}) is not None
    charged = charged or by_hand
    fee_count = 0 if charged else numbers["approved"]
    invoice_id = None
    ref = month.strftime("%m/%Y")
    owner = _owner(conn, org)
    total = int(sub["monthly_price_minor"]) + fee_count * fee
    if numbers["approved"] > 0:
        if owner is None:
            return None
        description = f"{sub['plan_name']} tháng {ref}"
        if fee_count:
            description += f" + {fee_count} khách mới × {_vnd(fee)}"
        invoice_id, _number = ledger.insert_invoice(conn, org, owner, sub["customer_id"], description[:300], total, on,
                                                    on + timedelta(days=ledger.DEFAULT_DUE_DAYS),
                                                    sub["subscription_id"], month)
    conn.execute(text("""INSERT INTO ledger_new_customer_months(id, organization_id, customer_id, subscription_id,
        period_month, counted, excluded, approved, fee_count, fee_each_minor, plan_minor, invoice_id, approved_at)
      VALUES (:id, :org, :cust, :sub, :m, :counted, :excluded, :approved, :fee_count, :fee, :plan, :inv, :at)"""),
      {"id": uuid4(), "org": org, "cust": sub["customer_id"], "sub": sub["subscription_id"], "m": month,
       "counted": numbers["counted"], "excluded": numbers["excluded"], "approved": numbers["approved"],
       "fee_count": fee_count, "fee": fee, "plan": int(sub["monthly_price_minor"]), "inv": invoice_id,
       "at": numbers["approved_at"]})
    audit.record(conn, org, "ledger.new_customer_month", actor_type="system", target_type="ledger_subscription",
                 target_id=sub["subscription_id"],
                 metadata={"month": month.isoformat()[:7], "approved": numbers["approved"], "fee_count": fee_count,
                           "excluded": numbers["excluded"], "invoice_id": invoice_id, "waived": invoice_id is None})
    if invoice_id is not None:
        name = " ".join(str(sub["customer_name"]).split())[:80]
        title = f"Phát hành hóa đơn {name} tháng {ref}: {fee_count} khách mới tính phí, {_vnd(total)}"
        cases.open_case(conn, org, FEE_BILL, title=title[:200], assignee_type="user", assignee_id=owner,
                        subject_type=FEE_SUBJECT, subject_ref=str(invoice_id))
    return invoice_id


def fee_round(engine, house, on):
    """Settle every settled month not settled yet for the subscriptions billed by new customers: read each client's
    approved numbers once per month, then draft the invoices (or waive the month). Months a client has not approved
    yet are retried on the next pass. Returns {"recorded", "waiting"} (subscription × month)."""
    with ledger.tenant_transaction(engine, ledger.TenantContext(house)) as conn:
        due = [dict(r) for r in fee_due(conn, on)]
    recorded = waiting = 0
    reads = {}
    for sub in due:
        key = (sub["client_org_id"], sub["month"])
        try:  # one client's failure must not hold back the others
            if key not in reads:
                reads[key] = new_customer_fee.read_for_house(engine, sub["client_org_id"], house, sub["month"], on)
            numbers = reads[key]
            if numbers is None:
                waiting += 1
                continue
            with ledger.tenant_transaction(engine, ledger.TenantContext(house)) as conn:
                record_fee_month(conn, house, sub, sub["month"], numbers, on)
            recorded += 1
        except Exception:  # noqa: BLE001
            LOGGER.error("new customer fee failed for subscription %s", sub["subscription_id"])
    return {"recorded": recorded, "waiting": waiting}


# --- Thu tiền khách ONE ------------------------------------------------------------------------------------------

def settled(conn, row):
    inv = conn.execute(text("""SELECT i.status, i.amount_minor,
        coalesce((SELECT sum(p.amount_minor) FROM ledger_payments p WHERE p.organization_id = i.organization_id
          AND p.invoice_id = i.id AND p.status = 'recorded'), 0) AS paid
      FROM ledger_invoices i WHERE i.id = CAST(:id AS uuid)"""), {"id": row["subject_ref"]}).mappings().first()
    if inv is None or inv["status"] == "void":
        return CheckResult(DONE, "Hóa đơn đã hủy.", "not_needed")
    if inv["paid"] >= inv["amount_minor"]:
        return CheckResult(DONE, "Sổ cái ghi đã thu đủ.", "paid", int(inv["paid"]))
    return None


def _waited(conn, row, wait, then):
    result = settled(conn, row)
    if result is not None:
        return result
    now = conn.scalar(text("SELECT clock_timestamp()"))
    return CheckResult(then, "Hết thời gian chờ, khách chưa trả đủ.") if now >= row["step_started_at"] + wait else None


def after_wait1(conn, row):
    return _waited(conn, row, WAIT1, "remind2")


def after_wait2(conn, row):
    return _waited(conn, row, WAIT2, "owner")


COLLECT = processes.register(Process(
    key=COLLECT_KEY, version=1, title="Thu tiền khách ONE", outcomes=COLLECT_OUTCOMES,
    steps=(
        Step("remind1", "Nhắc khách trả phí (kèm số hóa đơn, số tiền, nội dung chuyển khoản)", "finance", "person",
             timedelta(hours=24), ("wait1",), check=settled, check_every=H),
        Step("wait1", "Chờ khách trả (4 ngày)", "finance", "A", None, ("remind2",), check=after_wait1, check_every=H),
        Step("remind2", "Nhắc lần 2, hỏi khách có vướng gì không", "customer_care", "person", timedelta(hours=24),
             ("wait2",), check=settled, check_every=H, assign_to="department"),
        Step("wait2", "Chờ khách trả (7 ngày)", "finance", "A", None, ("owner",), check=after_wait2, check_every=H),
        Step("owner", "Chủ quyết: gia hạn, tạm ngưng dịch vụ hay xóa nợ", "owner", "C", timedelta(hours=72),
             ("remind2", DONE), check=settled, check_every=H, assign_to="owner"),
    ),
))


def open_overdue(conn, org, on, limit=OPEN_PER_PASS):
    """Open a case for each issued invoice unpaid GRACE days after its due date that never had one."""
    rows = conn.execute(text("""SELECT i.id, i.number, i.due_date, c.name,
        i.amount_minor - coalesce((SELECT sum(p.amount_minor) FROM ledger_payments p
          WHERE p.organization_id = i.organization_id AND p.invoice_id = i.id AND p.status = 'recorded'), 0) AS open
      FROM ledger_invoices i
      JOIN ledger_customers c ON c.organization_id = i.organization_id AND c.id = i.customer_id
      WHERE i.status = 'issued' AND i.due_date <= :cutoff
        AND NOT EXISTS (SELECT 1 FROM cases k WHERE k.process_key = :p AND k.subject_type = :s
          AND k.subject_ref = i.id::text)
      ORDER BY i.due_date, i.number LIMIT :limit"""),
      {"cutoff": on - GRACE, "p": COLLECT_KEY, "s": COLLECT_SUBJECT, "limit": limit}).mappings().all()
    opened = 0
    for r in rows:
        if r["open"] <= 0:
            continue
        name = " ".join(str(r["name"]).split())[:80]
        title = f"Thu tiền {name}: {r['number']} còn {_vnd(r['open'])} (hạn {r['due_date'].strftime('%d/%m/%Y')})"
        who = cases.suggest_assignee(conn, org, "finance") or _owner(conn, org)
        _id, created = cases.open_case(conn, org, COLLECT, title=title[:200], assignee_type="user" if who else None,
                                       assignee_id=who, subject_type=COLLECT_SUBJECT, subject_ref=str(r["id"]))
        opened += int(created)
    return opened


def run(conn, org, on=None):
    """One worker pass in the ONE organization's transaction; any other organization is left alone."""
    if org is None or org != ledger.house_org_id():
        return {"drafted": None, "collect_opened": 0}
    on = on or ledger.today()
    drafted = bill_month(conn, org, on)
    return {"drafted": drafted, "collect_opened": open_overdue(conn, org, on)}


def brief_facts(conn, day):
    """Figures of ONE itself for the morning brief (ONE-091, plan O6), computed by code from the ledger and the
    lead list of the ONE organization. Amounts in VND; no names or contact details."""
    month = day.replace(day=1)
    subs = conn.execute(text("""SELECT coalesce(sum(monthly_price_minor), 0) AS mrr,
        count(*) FILTER (WHERE monthly_price_minor > 0) AS paying, count(*) FILTER (WHERE monthly_price_minor = 0) AS free
      FROM ledger_subscriptions WHERE start_month <= :m AND (end_month IS NULL OR end_month >= :m)"""),
      {"m": month}).mappings().one()
    inv = conn.execute(text("""SELECT
        count(*) FILTER (WHERE i.status = 'draft') AS drafts,
        coalesce(sum(i.amount_minor) FILTER (WHERE i.status = 'draft'), 0) AS drafts_minor,
        count(*) FILTER (WHERE i.status = 'issued' AND i.due_date < :day AND i.amount_minor > p.paid) AS overdue,
        coalesce(sum(i.amount_minor - p.paid) FILTER (WHERE i.status = 'issued' AND i.due_date < :day
          AND i.amount_minor > p.paid), 0) AS overdue_minor,
        coalesce(sum(p.paid) FILTER (WHERE i.period_month = :m), 0) AS collected_month
      FROM ledger_invoices i
      CROSS JOIN LATERAL (SELECT coalesce(sum(amount_minor), 0) AS paid FROM ledger_payments x
        WHERE x.organization_id = i.organization_id AND x.invoice_id = i.id AND x.status = 'recorded') p"""),
      {"day": day, "m": month}).mappings().one()
    leads = conn.execute(text("""SELECT
        count(*) FILTER (WHERE stage IN ('new', 'contacted', 'qualified', 'proposal')) AS open,
        count(*) FILTER (WHERE stage = 'new' AND received_at < now() - interval '24 hours') AS new_late,
        count(*) FILTER (WHERE received_at >= CAST(:day AS date) - 7) AS last_7_days,
        count(*) FILTER (WHERE stage = 'won' AND stage_at >= CAST(:m AS date)) AS won_month
      FROM one_leads WHERE erased_at IS NULL"""), {"day": day, "m": month}).mappings().one()
    return {"month": month.isoformat()[:7], "mrr_minor": int(subs["mrr"]), "paying": int(subs["paying"]),
            "free": int(subs["free"])} | {k: int(v) for k, v in inv.items()} | {
            f"leads_{k}": int(v) for k, v in leads.items()}

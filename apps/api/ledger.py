"""ONE's own company ledger (ONE-038, ADR-0004). Call with a transaction of the ONE organization.

Records only: nothing here sends an invoice, moves money, or requests an approval. Every figure in
the summary is computed by code from non-void documents; amounts are whole VND (minor units).
"""
import os
from datetime import date, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import audit
import cost_report
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

TIMEZONE = "Asia/Ho_Chi_Minh"
MAX_DAYS = 366
MIN_DATE = date(2000, 1, 1)
MAX_DATE = date(2100, 12, 31)
MAX_AMOUNT = 1_000_000_000_000
MAX_LIST = 500
TOP_CUSTOMERS = 20
DEFAULT_DUE_DAYS = 7


def house_org_id():
    """The ONE organization from deployment config (ADR-0004 D1), or None when the ledger is off."""
    value = os.environ.get("ONE_HOUSE_ORG_ID", "").strip()
    try:
        return UUID(value) if value else None
    except ValueError:
        return None


def today():
    return datetime.now(ZoneInfo(TIMEZONE)).date()


def parse_month(value):
    """'YYYY-MM' -> first day of that month, or ValueError."""
    if not isinstance(value, str) or len(value) != 7 or value[4] != "-":
        raise ValueError("month must be YYYY-MM")
    month = date.fromisoformat(value + "-01")
    if month < MIN_DATE or month > MAX_DATE:
        raise ValueError("month out of range")
    return month


def months_before(month, n):
    """The first day of the month n months before `month` (a first day)."""
    index = month.year * 12 + month.month - 1 - n
    return date(index // 12, index % 12 + 1, 1)


def month_end(month):
    return (month.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


def validate_range(start, end):
    if not isinstance(start, date) or not isinstance(end, date) or start > end:
        raise ValueError("invalid range")
    if start < MIN_DATE or end > MAX_DATE:
        raise ValueError("date out of range")
    if (end - start).days + 1 > MAX_DAYS:
        raise ValueError("range too long")


def clean_text(value, required=True):
    """Trim; refuse empty required text and control characters (except tab)."""
    value = value.strip()
    if required and not value:
        raise ValueError("required")
    if any(ord(ch) < 32 and ch != "\t" for ch in value) or "\u2028" in value or "\u2029" in value:
        raise ValueError("control characters are not allowed")
    return value


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("name", "description", "reason", check_fields=False)
    @classmethod
    def required_text(cls, value):
        return clean_text(value)

    @field_validator("note", "reference", check_fields=False)
    @classmethod
    def optional_text(cls, value):
        return clean_text(value, required=False)


AMOUNT = {"ge": 1, "le": MAX_AMOUNT}
DAY = {"ge": MIN_DATE, "le": MAX_DATE}


class PlanCreate(_Body):
    code: str = Field(pattern=r"^[A-Z0-9][A-Z0-9_-]{0,49}$")
    name: str = Field(min_length=1, max_length=200)
    monthly_price_minor: int = Field(ge=0, le=MAX_AMOUNT)


class PlanActive(_Body):
    active: bool


class CustomerCreate(_Body):
    name: str = Field(min_length=1, max_length=200)
    client_org_id: UUID | None = None
    note: str = Field(default="", max_length=500)


class SubscriptionCreate(_Body):
    customer_id: UUID
    plan_id: UUID
    start_month: str = Field(min_length=7, max_length=7)
    monthly_price_minor: int | None = Field(default=None, ge=0, le=MAX_AMOUNT)


class SubscriptionEnd(_Body):
    end_month: str = Field(min_length=7, max_length=7)


class InvoiceCreate(_Body):
    customer_id: UUID
    description: str = Field(min_length=1, max_length=300)
    amount_minor: int = Field(**AMOUNT)
    issue_date: date = Field(**DAY)
    due_date: date = Field(**DAY)


class InvoicesFromSubscriptions(_Body):
    month: str = Field(min_length=7, max_length=7)
    issue_date: date = Field(**DAY)
    due_days: int = Field(default=DEFAULT_DUE_DAYS, ge=0, le=90)


class VoidRequest(_Body):
    reason: str = Field(min_length=1, max_length=300)


class PaymentCreate(_Body):
    invoice_id: UUID
    amount_minor: int = Field(**AMOUNT)
    received_on: date = Field(**DAY)
    method: Literal["bank", "cash", "other"]
    reference: str = Field(default="", max_length=100)


class ExpenseCreate(_Body):
    category: Literal["ai", "server", "other"]
    amount_minor: int = Field(**AMOUNT)
    spent_on: date = Field(**DAY)
    description: str = Field(min_length=1, max_length=300)


class AiCostImport(_Body):
    month: str = Field(min_length=7, max_length=7)


class CapitalCreate(_Body):
    kind: Literal["contribution", "withdrawal"]
    amount_minor: int = Field(**AMOUNT)
    occurred_on: date = Field(**DAY)
    note: str = Field(default="", max_length=300)


def next_invoice_number(conn, org, issue_date):
    """ONE-YYYY-NNNN, increasing within the year. Caller holds the per-organization invoice lock."""
    year = issue_date.year
    last = conn.scalar(text("""SELECT max(CAST(split_part(number, '-', 3) AS integer)) FROM ledger_invoices
      WHERE number LIKE :prefix"""), {"prefix": f"ONE-{year}-%"})
    return f"ONE-{year}-{(last or 0) + 1:04d}"


def insert_invoice(conn, org, user_id, customer_id, description, amount, issue_date, due_date, sub_id=None,
                   month=None):
    """Insert a draft invoice with the next number. Caller holds lock(conn, org, "invoices")."""
    number = next_invoice_number(conn, org, issue_date)
    invoice_id = uuid4()
    conn.execute(text("""INSERT INTO ledger_invoices(id, organization_id, number, customer_id, subscription_id,
        period_month, description, amount_minor, issue_date, due_date, created_by)
      VALUES (:id, :org, :number, :cust, :sub, :month, :desc, :amount, :issue, :due, :user)"""),
                 {"id": invoice_id, "org": org, "number": number, "cust": customer_id, "sub": sub_id, "month": month,
                  "desc": description, "amount": amount, "issue": issue_date, "due": due_date, "user": user_id})
    return invoice_id, number


def draft_from_subscriptions(conn, org, user_id, month, issue_date, due_date):
    """One draft invoice per paid subscription active in `month` that has no live invoice for it yet.
    Subscriptions of customers linked to a platform organization are billed in arrears from the approved new
    customers instead (ONE-104, one_billing.fee_round). Returns [{"id", "number"}]. Caller holds lock(conn, org, "invoices")."""
    subs = conn.execute(text("""SELECT s.id, s.customer_id, s.monthly_price_minor, p.name AS plan_name
      FROM ledger_subscriptions s
      JOIN ledger_plans p ON p.organization_id = s.organization_id AND p.id = s.plan_id
      JOIN ledger_customers c ON c.organization_id = s.organization_id AND c.id = s.customer_id
      WHERE s.start_month <= :m AND (s.end_month IS NULL OR s.end_month >= :m) AND s.monthly_price_minor > 0
        AND c.client_org_id IS NULL
        AND NOT EXISTS (SELECT 1 FROM ledger_invoices i WHERE i.organization_id = s.organization_id
          AND i.subscription_id = s.id AND i.period_month = :m AND i.status <> 'void')
      ORDER BY s.created_at, s.id"""), {"m": month}).mappings().all()
    created = []
    for sub in subs:
        invoice_id, number = insert_invoice(
            conn, org, user_id, sub["customer_id"], f"{sub['plan_name']} - {month.isoformat()[:7]}"[:300],
            sub["monthly_price_minor"], issue_date, due_date, sub["id"], month)
        created.append({"id": invoice_id, "number": number})
    return created


def lock(conn, org, name):
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": f"ledger:{name}:{org}"})


def read_ai_cost(engine, source_org, house_org, month):
    """Total actual AI cost of one platform organization for a closed month (ADR-0004 D4).

    Runs in that organization's own transaction (RLS), records who read it there, and returns one
    number; never task, agent or model details.
    """
    with tenant_transaction(engine, TenantContext(source_org)) as conn:
        audit.record(conn, source_org, "ledger.ai_cost_read", actor_type="system", target_type="organization",
                     target_id=source_org, metadata={"house_org": str(house_org), "month": month.isoformat()[:7]})
        report = cost_report.build_report(conn, source_org, month, month_end(month), "day")
    return int(report["totals"]["actual_minor"])


_LIVE_INVOICE = "i.status = 'issued'"


def summary(conn, start, end):
    """Profit and loss for [start, end] and the position at the end of the period. All from code."""
    validate_range(start, end)
    conn.execute(text("SET LOCAL transaction_read_only = on"))
    p = {"start": start, "end": end, "month": end.replace(day=1)}
    pnl = conn.execute(text(f"""SELECT
        (SELECT coalesce(sum(amount_minor), 0) FROM ledger_invoices i
          WHERE {_LIVE_INVOICE} AND issue_date BETWEEN :start AND :end)::bigint AS revenue_minor,
        (SELECT count(*) FROM ledger_invoices i WHERE {_LIVE_INVOICE} AND issue_date BETWEEN :start AND :end)::bigint
          AS invoices_issued,
        (SELECT coalesce(sum(amount_minor), 0) FROM ledger_payments
          WHERE status = 'recorded' AND received_on BETWEEN :start AND :end)::bigint AS collected_minor,
        (SELECT count(*) FROM ledger_invoices WHERE status = 'draft')::bigint AS invoices_draft
      """), p).mappings().one()
    expenses = {cat: 0 for cat in ("ai", "server", "other")}
    for cat, amount in conn.execute(text("""SELECT category, coalesce(sum(amount_minor), 0)::bigint FROM ledger_expenses
        WHERE status = 'recorded' AND spent_on BETWEEN :start AND :end GROUP BY category"""), p):
        expenses[cat] = int(amount)
    position = conn.execute(text(f"""WITH paid AS (
        SELECT invoice_id, sum(amount_minor) AS paid FROM ledger_payments
        WHERE status = 'recorded' AND received_on <= :end GROUP BY invoice_id),
      open AS (
        SELECT i.id, i.due_date, i.amount_minor - coalesce(p.paid, 0) AS balance
        FROM ledger_invoices i LEFT JOIN paid p ON p.invoice_id = i.id
        WHERE {_LIVE_INVOICE} AND i.issue_date <= :end)
      SELECT
        (SELECT coalesce(sum(balance), 0) FROM open WHERE balance > 0)::bigint AS receivables_minor,
        (SELECT coalesce(sum(balance), 0) FROM open WHERE balance > 0 AND due_date < :end)::bigint AS overdue_minor,
        (SELECT count(*) FROM open WHERE balance > 0 AND due_date < :end)::bigint AS overdue_invoices,
        (SELECT coalesce(sum(amount_minor), 0) FROM ledger_invoices i
          WHERE {_LIVE_INVOICE} AND issue_date <= :end)::bigint AS revenue_to_date_minor,
        (SELECT coalesce(sum(amount_minor), 0) FROM ledger_payments
          WHERE status = 'recorded' AND received_on <= :end)::bigint AS collected_to_date_minor,
        (SELECT coalesce(sum(amount_minor), 0) FROM ledger_expenses
          WHERE status = 'recorded' AND spent_on <= :end)::bigint AS expenses_to_date_minor,
        (SELECT coalesce(sum(amount_minor), 0) FROM ledger_capital
          WHERE status = 'recorded' AND kind = 'contribution' AND occurred_on <= :end)::bigint AS contributed_minor,
        (SELECT coalesce(sum(amount_minor), 0) FROM ledger_capital
          WHERE status = 'recorded' AND kind = 'withdrawal' AND occurred_on <= :end)::bigint AS withdrawn_minor,
        (SELECT coalesce(sum(monthly_price_minor), 0) FROM ledger_subscriptions
          WHERE start_month <= :month AND (end_month IS NULL OR end_month >= :month))::bigint AS mrr_minor,
        (SELECT count(*) FROM ledger_subscriptions
          WHERE start_month <= :month AND (end_month IS NULL OR end_month >= :month))::bigint AS active_subscriptions
      """), p).mappings().one()
    position = {k: int(v) for k, v in position.items()}
    customers = conn.execute(text(f"""WITH rev AS (
        SELECT customer_id, sum(amount_minor) AS revenue FROM ledger_invoices i
        WHERE {_LIVE_INVOICE} AND issue_date BETWEEN :start AND :end GROUP BY customer_id),
      col AS (
        SELECT i.customer_id, sum(p.amount_minor) AS collected FROM ledger_payments p
        JOIN ledger_invoices i ON i.organization_id = p.organization_id AND i.id = p.invoice_id
        WHERE p.status = 'recorded' AND p.received_on BETWEEN :start AND :end GROUP BY i.customer_id),
      ai AS (
        SELECT source_org_id, sum(amount_minor) AS ai_cost FROM ledger_expenses
        WHERE status = 'recorded' AND source = 'cost_report' AND spent_on BETWEEN :start AND :end
        GROUP BY source_org_id)
      SELECT c.id, c.name, c.client_org_id, coalesce(rev.revenue, 0)::bigint AS revenue_minor,
        coalesce(col.collected, 0)::bigint AS collected_minor, coalesce(ai.ai_cost, 0)::bigint AS ai_cost_minor
      FROM ledger_customers c
      LEFT JOIN rev ON rev.customer_id = c.id LEFT JOIN col ON col.customer_id = c.id
      LEFT JOIN ai ON ai.source_org_id = c.client_org_id
      WHERE rev.revenue IS NOT NULL OR col.collected IS NOT NULL OR ai.ai_cost IS NOT NULL
      ORDER BY coalesce(rev.revenue, 0) DESC, c.id LIMIT :limit"""), p | {"limit": TOP_CUSTOMERS + 1}).mappings().all()
    expenses_total = sum(expenses.values())
    retained = position["revenue_to_date_minor"] - position["expenses_to_date_minor"]
    capital_net = position["contributed_minor"] - position["withdrawn_minor"]
    return {
        "currency": "VND", "timezone": TIMEZONE, "from": start, "to": end,
        "pnl": {"revenue_minor": int(pnl["revenue_minor"]), "expenses_minor": expenses,
                "expenses_total_minor": expenses_total, "profit_minor": int(pnl["revenue_minor"]) - expenses_total,
                "collected_minor": int(pnl["collected_minor"]), "invoices_issued": int(pnl["invoices_issued"])},
        "position": {
            "receivables_minor": position["receivables_minor"], "overdue_minor": position["overdue_minor"],
            "overdue_invoices": position["overdue_invoices"], "invoices_draft": int(pnl["invoices_draft"]),
            "mrr_minor": position["mrr_minor"], "active_subscriptions": position["active_subscriptions"],
            "contributed_minor": position["contributed_minor"], "withdrawn_minor": position["withdrawn_minor"],
            "cash_minor": capital_net + position["collected_to_date_minor"] - position["expenses_to_date_minor"],
            "retained_earnings_minor": retained, "equity_minor": capital_net + retained,
        },
        "customers": [
            {"customer_id": r["id"], "name": r["name"], "client_org_id": r["client_org_id"],
             "revenue_minor": int(r["revenue_minor"]), "collected_minor": int(r["collected_minor"]),
             "ai_cost_minor": int(r["ai_cost_minor"]),
             "margin_minor": int(r["revenue_minor"]) - int(r["ai_cost_minor"])}
            for r in customers[:TOP_CUSTOMERS]],
        "customers_truncated": len(customers) > TOP_CUSTOMERS,
    }


def ai_cost_missing_sources(conn, house, month):
    """Sources (ONE itself and linked customers) whose AI cost for `month` is not recorded yet."""
    return int(conn.scalar(text("""SELECT count(*) FROM (
        SELECT CAST(:house AS uuid) AS org UNION SELECT client_org_id FROM ledger_customers WHERE client_org_id IS NOT NULL) s
      WHERE NOT EXISTS (SELECT 1 FROM ledger_expenses e WHERE e.source = 'cost_report' AND e.status = 'recorded'
        AND e.period_month = :m AND e.source_org_id = s.org)"""), {"house": str(house), "m": month}))


def load_agent_facts(engine, tenant, start, end, as_of=None):
    """Numbers of ONE's own books for Finance/Auditor (ADR-0004 D6), or {} outside the ONE organization.

    Numbers only: no customer names or descriptions reach the model.
    """
    house = house_org_id()
    if house is None or tenant.organization_id != house:
        return {}
    as_of = as_of or today()
    last_closed = (as_of.replace(day=1) - timedelta(days=1)).replace(day=1)
    with tenant_transaction(engine, tenant) as conn:
        data = summary(conn, start, end)
        missing = ai_cost_missing_sources(conn, house, last_closed)
        customers = int(conn.scalar(text("SELECT count(*) FROM ledger_customers")))
    pnl, pos = data["pnl"], data["position"]
    facts = {"ledger.revenue_minor": pnl["revenue_minor"], "ledger.expenses_total_minor": pnl["expenses_total_minor"],
             "ledger.profit_minor": pnl["profit_minor"], "ledger.collected_minor": pnl["collected_minor"],
             "ledger.invoices_issued": pnl["invoices_issued"], "ledger.customers": customers,
             "ledger.ai_cost_missing_sources": missing}
    for category, amount in pnl["expenses_minor"].items():
        facts[f"ledger.expenses.{category}_minor"] = amount
    for key, value in pos.items():
        facts[f"ledger.{key}"] = value
    return facts

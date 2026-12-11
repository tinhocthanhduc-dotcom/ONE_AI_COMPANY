"""HTTP API of ONE's own ledger (ONE-038, ADR-0004). Only the ONE organization sees it; others get 404.

Read: admin and above. Write: owner. Records only: no route sends, pays or requests an approval.
"""
from datetime import date, timedelta
from typing import Annotated
from uuid import UUID, uuid4

import audit
import ledger
from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from tenant import TenantContext, tenant_transaction

router = APIRouter(prefix="/org/ledger")


def access(role):
    # Same marker main.access sets; the security middleware enforces it before the route runs.
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _engine():
    from main import engine  # imported late: main includes this router
    return engine()


def _house(request):
    """(organization id, session) for the ONE organization, else 404 (the feature is not disclosed)."""
    s = request.state.session
    house = ledger.house_org_id()
    if house is None or s["organization_id"] != house:
        raise HTTPException(404, "Not found")
    return house, s


def _tx(org):
    return tenant_transaction(_engine(), TenantContext(org))


def _month(value):
    try:
        return ledger.parse_month(value)
    except ValueError:
        raise HTTPException(422, "Invalid month") from None


def _write(fn):
    """Map constraint and trigger refusals to 409 instead of a 500."""
    try:
        return fn()
    except IntegrityError:
        raise HTTPException(409, "Conflict") from None
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) in ("23514", "42501"):
            raise HTTPException(409, "Conflict") from None
        raise


def _log(c, org, s, request, action, target_type, target_id, **metadata):
    audit.record(c, org, f"ledger.{action}", actor_id=s["user_id"], target_type=target_type, target_id=target_id,
                 request=request, metadata=metadata)


def _rows(c, sql, params=None):
    return [dict(r) for r in c.execute(text(sql + " LIMIT :limit"), (params or {}) | {"limit": ledger.MAX_LIST}).mappings()]


@router.get("/summary")
@access("admin")
def get_summary(request: Request, start: Annotated[date, Query(alias="from")], end: Annotated[date, Query(alias="to")]):
    org, _s = _house(request)
    try:
        ledger.validate_range(start, end)
    except ValueError:
        raise HTTPException(422, "Invalid filter") from None
    with _tx(org) as c:
        return ledger.summary(c, start, end)


# Plans -----------------------------------------------------------------------------------------

@router.get("/plans")
@access("admin")
def list_plans(request: Request):
    org, _s = _house(request)
    with _tx(org) as c:
        return _rows(c, "SELECT id, code, name, monthly_price_minor, currency, active, created_at FROM ledger_plans ORDER BY code")


@router.post("/plans", status_code=201)
@access("owner")
def create_plan(data: ledger.PlanCreate, request: Request):
    org, s = _house(request)
    plan_id = uuid4()

    def run():
        with _tx(org) as c:
            c.execute(text("""INSERT INTO ledger_plans(id, organization_id, code, name, monthly_price_minor, created_by)
              VALUES (:id, :org, :code, :name, :price, :user)"""),
                      {"id": plan_id, "org": org, "code": data.code, "name": data.name,
                       "price": data.monthly_price_minor, "user": s["user_id"]})
            _log(c, org, s, request, "plan.create", "ledger_plan", plan_id, monthly_price_minor=data.monthly_price_minor)
    _write(run)
    return {"id": plan_id}


@router.post("/plans/{plan_id}/active")
@access("owner")
def set_plan_active(plan_id: UUID, data: ledger.PlanActive, request: Request):
    org, s = _house(request)
    with _tx(org) as c:
        if c.execute(text("UPDATE ledger_plans SET active=:a WHERE id=:id RETURNING id"), {"a": data.active, "id": plan_id}).first() is None:
            raise HTTPException(404, "Not found")
        _log(c, org, s, request, "plan.active", "ledger_plan", plan_id, active=data.active)
    return {"id": plan_id, "active": data.active}


# Customers -------------------------------------------------------------------------------------

@router.get("/customers")
@access("admin")
def list_customers(request: Request):
    org, _s = _house(request)
    with _tx(org) as c:
        return _rows(c, "SELECT id, name, client_org_id, note, created_at FROM ledger_customers ORDER BY name, id")


@router.post("/customers", status_code=201)
@access("owner")
def create_customer(data: ledger.CustomerCreate, request: Request):
    org, s = _house(request)
    if data.client_org_id == org:
        raise HTTPException(422, "Invalid client organization")
    customer_id = uuid4()

    def run():
        with _tx(org) as c:
            c.execute(text("""INSERT INTO ledger_customers(id, organization_id, name, client_org_id, note, created_by)
              VALUES (:id, :org, :name, :client, :note, :user)"""),
                      {"id": customer_id, "org": org, "name": data.name, "client": data.client_org_id, "note": data.note,
                       "user": s["user_id"]})
            _log(c, org, s, request, "customer.create", "ledger_customer", customer_id,
                 linked=data.client_org_id is not None)
    _write(run)
    return {"id": customer_id}


# Subscriptions ---------------------------------------------------------------------------------

@router.get("/subscriptions")
@access("admin")
def list_subscriptions(request: Request):
    org, _s = _house(request)
    with _tx(org) as c:
        return _rows(c, """SELECT s.id, s.customer_id, c.name AS customer_name, s.plan_id, p.code AS plan_code,
            s.monthly_price_minor, s.start_month, s.end_month, s.created_at
          FROM ledger_subscriptions s
          JOIN ledger_customers c ON c.organization_id = s.organization_id AND c.id = s.customer_id
          JOIN ledger_plans p ON p.organization_id = s.organization_id AND p.id = s.plan_id
          ORDER BY s.start_month DESC, s.id""")


@router.post("/subscriptions", status_code=201)
@access("owner")
def create_subscription(data: ledger.SubscriptionCreate, request: Request):
    org, s = _house(request)
    start = _month(data.start_month)
    sub_id = uuid4()

    def run():
        with _tx(org) as c:
            plan = c.execute(text("SELECT monthly_price_minor, active FROM ledger_plans WHERE id=:id"), {"id": data.plan_id}).first()
            customer = c.scalar(text("SELECT 1 FROM ledger_customers WHERE id=:id"), {"id": data.customer_id})
            if plan is None or customer is None:
                raise HTTPException(404, "Not found")
            if not plan.active:
                raise HTTPException(409, "Plan inactive")
            price = plan.monthly_price_minor if data.monthly_price_minor is None else data.monthly_price_minor
            c.execute(text("""INSERT INTO ledger_subscriptions(id, organization_id, customer_id, plan_id, monthly_price_minor,
                start_month, created_by) VALUES (:id, :org, :cust, :plan, :price, :start, :user)"""),
                      {"id": sub_id, "org": org, "cust": data.customer_id, "plan": data.plan_id, "price": price,
                       "start": start, "user": s["user_id"]})
            _log(c, org, s, request, "subscription.create", "ledger_subscription", sub_id, monthly_price_minor=price,
                 start_month=start.isoformat()[:7])
            return price
    price = _write(run)
    return {"id": sub_id, "monthly_price_minor": price}


@router.post("/subscriptions/{sub_id}/end")
@access("owner")
def end_subscription(sub_id: UUID, data: ledger.SubscriptionEnd, request: Request):
    org, s = _house(request)
    end = _month(data.end_month)

    def run():
        with _tx(org) as c:
            row = c.execute(text("SELECT start_month, end_month FROM ledger_subscriptions WHERE id=:id FOR UPDATE"), {"id": sub_id}).first()
            if row is None:
                raise HTTPException(404, "Not found")
            if row.end_month is not None or end < row.start_month:
                raise HTTPException(409, "Conflict")
            c.execute(text("UPDATE ledger_subscriptions SET end_month=:end WHERE id=:id"), {"end": end, "id": sub_id})
            _log(c, org, s, request, "subscription.end", "ledger_subscription", sub_id, end_month=end.isoformat()[:7])
    _write(run)
    return {"id": sub_id, "end_month": end}


# Invoices --------------------------------------------------------------------------------------

INVOICE_COLUMNS = """i.id, i.number, i.customer_id, c.name AS customer_name, i.subscription_id, i.period_month, i.description,
  i.amount_minor, i.currency, i.issue_date, i.due_date, i.status, i.issued_at, i.voided_at, i.void_reason, i.created_at,
  coalesce((SELECT sum(p.amount_minor) FROM ledger_payments p WHERE p.organization_id = i.organization_id
    AND p.invoice_id = i.id AND p.status = 'recorded'), 0)::bigint AS paid_minor"""
INVOICE_FROM = """FROM ledger_invoices i
  JOIN ledger_customers c ON c.organization_id = i.organization_id AND c.id = i.customer_id"""


@router.get("/invoices")
@access("admin")
def list_invoices(request: Request, status: str | None = None):
    org, _s = _house(request)
    if status is not None and status not in ("draft", "issued", "void"):
        raise HTTPException(422, "Invalid filter")
    with _tx(org) as c:
        return _rows(c, f"""SELECT {INVOICE_COLUMNS} {INVOICE_FROM}
          WHERE CAST(:status AS text) IS NULL OR i.status = CAST(:status AS text)
          ORDER BY i.issue_date DESC, i.number DESC""", {"status": status})


def _insert_invoice(c, org, s, customer_id, description, amount, issue_date, due_date, sub_id=None, month=None):
    return ledger.insert_invoice(c, org, s["user_id"], customer_id, description, amount, issue_date, due_date,
                                 sub_id, month)


@router.post("/invoices", status_code=201)
@access("owner")
def create_invoice(data: ledger.InvoiceCreate, request: Request):
    org, s = _house(request)
    if data.due_date < data.issue_date:
        raise HTTPException(422, "Due date before issue date")

    def run():
        with _tx(org) as c:
            ledger.lock(c, org, "invoices")
            if c.scalar(text("SELECT 1 FROM ledger_customers WHERE id=:id"), {"id": data.customer_id}) is None:
                raise HTTPException(404, "Not found")
            invoice_id, number = _insert_invoice(c, org, s, data.customer_id, data.description, data.amount_minor,
                                                 data.issue_date, data.due_date)
            _log(c, org, s, request, "invoice.create", "ledger_invoice", invoice_id, number=number,
                 amount_minor=data.amount_minor)
            return {"id": invoice_id, "number": number, "status": "draft"}
    return _write(run)


@router.post("/invoices/from-subscriptions", status_code=201)
@access("owner")
def invoices_from_subscriptions(data: ledger.InvoicesFromSubscriptions, request: Request):
    """Draft one invoice per subscription active in the month; months already drafted are skipped."""
    org, s = _house(request)
    month = _month(data.month)
    due = data.issue_date + timedelta(days=data.due_days)

    def run():
        with _tx(org) as c:
            ledger.lock(c, org, "invoices")
            created = ledger.draft_from_subscriptions(c, org, s["user_id"], month, data.issue_date, due)
            _log(c, org, s, request, "invoice.from_subscriptions", None, None, month=month.isoformat()[:7],
                 created=len(created))
            return {"month": month, "created": created}
    return _write(run)


@router.post("/invoices/{invoice_id}/issue")
@access("owner")
def issue_invoice(invoice_id: UUID, request: Request):
    """The owner confirms the invoice was issued to the customer outside ONE; nothing is sent from here."""
    org, s = _house(request)

    def run():
        with _tx(org) as c:
            row = c.execute(text("SELECT status, number, amount_minor FROM ledger_invoices WHERE id=:id FOR UPDATE"), {"id": invoice_id}).first()
            if row is None:
                raise HTTPException(404, "Not found")
            if row.status != "draft":
                raise HTTPException(409, "Conflict")
            c.execute(text("UPDATE ledger_invoices SET status='issued', issued_at=now(), issued_by=:user WHERE id=:id"),
                      {"user": s["user_id"], "id": invoice_id})
            _log(c, org, s, request, "invoice.issue", "ledger_invoice", invoice_id, number=row.number,
                 amount_minor=row.amount_minor)
    _write(run)
    return {"id": invoice_id, "status": "issued"}


def _void(request, table, target_type, row_id, reason):
    org, s = _house(request)

    def run():
        with _tx(org) as c:
            row = c.execute(text(f"SELECT status FROM {table} WHERE id=:id FOR UPDATE"), {"id": row_id}).first()
            if row is None:
                raise HTTPException(404, "Not found")
            if row.status == "void":
                raise HTTPException(409, "Conflict")
            c.execute(text(f"""UPDATE {table} SET status='void', voided_at=now(), voided_by=:user, void_reason=:reason
              WHERE id=:id"""), {"user": s["user_id"], "reason": reason, "id": row_id})
            _log(c, org, s, request, f"{target_type.removeprefix('ledger_')}.void", target_type, row_id, reason=reason)
    _write(run)
    return {"id": row_id, "status": "void"}


@router.post("/invoices/{invoice_id}/void")
@access("owner")
def void_invoice(invoice_id: UUID, data: ledger.VoidRequest, request: Request):
    return _void(request, "ledger_invoices", "ledger_invoice", invoice_id, data.reason)


# Payments --------------------------------------------------------------------------------------

@router.get("/payments")
@access("admin")
def list_payments(request: Request):
    org, _s = _house(request)
    with _tx(org) as c:
        return _rows(c, """SELECT p.id, p.invoice_id, i.number AS invoice_number, p.amount_minor, p.received_on, p.method,
            p.reference, p.status, p.voided_at, p.void_reason, p.created_at
          FROM ledger_payments p JOIN ledger_invoices i ON i.organization_id = p.organization_id AND i.id = p.invoice_id
          ORDER BY p.received_on DESC, p.created_at DESC""")


@router.post("/payments", status_code=201)
@access("owner")
def create_payment(data: ledger.PaymentCreate, request: Request):
    """Records money the owner already received; ONE never collects money itself."""
    org, s = _house(request)
    payment_id = uuid4()

    def run():
        with _tx(org) as c:
            if c.scalar(text("SELECT 1 FROM ledger_invoices WHERE id=:id"), {"id": data.invoice_id}) is None:
                raise HTTPException(404, "Not found")
            c.execute(text("""INSERT INTO ledger_payments(id, organization_id, invoice_id, amount_minor, received_on, method,
                reference, created_by) VALUES (:id, :org, :inv, :amount, :on, :method, :ref, :user)"""),
                      {"id": payment_id, "org": org, "inv": data.invoice_id, "amount": data.amount_minor,
                       "on": data.received_on, "method": data.method, "ref": data.reference, "user": s["user_id"]})
            _log(c, org, s, request, "payment.create", "ledger_payment", payment_id, amount_minor=data.amount_minor,
                 method=data.method)
    _write(run)
    return {"id": payment_id}


@router.post("/payments/{payment_id}/void")
@access("owner")
def void_payment(payment_id: UUID, data: ledger.VoidRequest, request: Request):
    return _void(request, "ledger_payments", "ledger_payment", payment_id, data.reason)


# Expenses --------------------------------------------------------------------------------------

@router.get("/expenses")
@access("admin")
def list_expenses(request: Request):
    org, _s = _house(request)
    with _tx(org) as c:
        return _rows(c, """SELECT id, category, amount_minor, spent_on, description, source, source_org_id, period_month,
            status, voided_at, void_reason, created_at FROM ledger_expenses ORDER BY spent_on DESC, created_at DESC""")


@router.post("/expenses", status_code=201)
@access("owner")
def create_expense(data: ledger.ExpenseCreate, request: Request):
    """Records money the owner already spent; ONE never pays anything itself."""
    org, s = _house(request)
    expense_id = uuid4()

    def run():
        with _tx(org) as c:
            c.execute(text("""INSERT INTO ledger_expenses(id, organization_id, category, amount_minor, spent_on, description,
                created_by) VALUES (:id, :org, :cat, :amount, :on, :desc, :user)"""),
                      {"id": expense_id, "org": org, "cat": data.category, "amount": data.amount_minor,
                       "on": data.spent_on, "desc": data.description, "user": s["user_id"]})
            _log(c, org, s, request, "expense.create", "ledger_expense", expense_id, category=data.category,
                 amount_minor=data.amount_minor)
    _write(run)
    return {"id": expense_id}


@router.post("/expenses/import-ai", status_code=201)
@access("owner")
def import_ai_cost(data: ledger.AiCostImport, request: Request):
    """AI cost of a closed month, per source organization (ADR-0004 D4). Months already imported are skipped."""
    org, s = _house(request)
    month = _month(data.month)
    if ledger.month_end(month) >= ledger.today():
        raise HTTPException(409, "Month not closed")
    with _tx(org) as c:
        ledger.lock(c, org, "ai-import")
        linked = [r[0] for r in c.execute(text("""SELECT client_org_id FROM ledger_customers
          WHERE client_org_id IS NOT NULL ORDER BY client_org_id"""))]
        done = {r[0] for r in c.execute(text("""SELECT source_org_id FROM ledger_expenses
          WHERE source = 'cost_report' AND status = 'recorded' AND period_month = :m"""), {"m": month})}
    sources = [o for o in [org, *linked] if o not in done]
    imported = []
    for source in sources:
        # Each source is read in its own transaction and audited there; the house row is written after.
        amount = ledger.read_ai_cost(_engine(), source, org, month)
        expense_id = uuid4()

        def run(source=source, amount=amount, expense_id=expense_id):
            with _tx(org) as c:
                ledger.lock(c, org, "ai-import")
                c.execute(text("""INSERT INTO ledger_expenses(id, organization_id, category, amount_minor, spent_on,
                    description, source, source_org_id, period_month, created_by)
                  VALUES (:id, :org, 'ai', :amount, :on, :desc, 'cost_report', :src, :m, :user)"""),
                          {"id": expense_id, "org": org, "amount": amount, "on": ledger.month_end(month),
                           "desc": f"AI cost {month.isoformat()[:7]}" + (" (ONE)" if source == org else ""),
                           "src": source, "m": month, "user": s["user_id"]})
                _log(c, org, s, request, "expense.import_ai", "ledger_expense", expense_id, month=month.isoformat()[:7],
                     source_org=str(source), amount_minor=amount)
        try:
            _write(run)
        except HTTPException as exc:
            if exc.status_code != 409:  # 409: a concurrent import got there first
                raise
            continue
        imported.append({"source_org_id": source, "amount_minor": amount, "id": expense_id})
    return {"month": month, "imported": imported, "skipped": len(done)}


@router.post("/expenses/{expense_id}/void")
@access("owner")
def void_expense(expense_id: UUID, data: ledger.VoidRequest, request: Request):
    return _void(request, "ledger_expenses", "ledger_expense", expense_id, data.reason)


# Capital ---------------------------------------------------------------------------------------

@router.get("/capital")
@access("admin")
def list_capital(request: Request):
    org, _s = _house(request)
    with _tx(org) as c:
        return _rows(c, """SELECT id, kind, amount_minor, occurred_on, note, status, voided_at, void_reason, created_at
          FROM ledger_capital ORDER BY occurred_on DESC, created_at DESC""")


@router.post("/capital", status_code=201)
@access("owner")
def create_capital(data: ledger.CapitalCreate, request: Request):
    org, s = _house(request)
    entry_id = uuid4()

    def run():
        with _tx(org) as c:
            c.execute(text("""INSERT INTO ledger_capital(id, organization_id, kind, amount_minor, occurred_on, note, created_by)
              VALUES (:id, :org, :kind, :amount, :on, :note, :user)"""),
                      {"id": entry_id, "org": org, "kind": data.kind, "amount": data.amount_minor, "on": data.occurred_on,
                       "note": data.note, "user": s["user_id"]})
            _log(c, org, s, request, "capital.create", "ledger_capital", entry_id, kind=data.kind,
                 amount_minor=data.amount_minor)
    _write(run)
    return {"id": entry_id}


@router.post("/capital/{entry_id}/void")
@access("owner")
def void_capital(entry_id: UUID, data: ledger.VoidRequest, request: Request):
    return _void(request, "ledger_capital", "ledger_capital", entry_id, data.reason)


@router.get("/new-customer-months")
@access("admin")
def new_customer_months(request: Request, month: str | None = None):
    """ONE-104: per subscription billed by new customers, the approved numbers of a month and its invoice, and every
    (subscription, month) still waiting for the client's approval. Numbers only: never the client's customers."""
    org, _s = _house(request)
    import new_customer_fee
    import one_billing
    today = ledger.today()
    period = _month(month) if month is not None else new_customer_fee.previous_month(today)
    with _tx(org) as c:
        rows = _rows(c, """SELECT n.subscription_id, n.customer_id, c.name AS customer_name, n.counted, n.excluded,
            n.approved, n.fee_count, n.fee_each_minor, n.plan_minor, n.invoice_id, i.number AS invoice_number,
            i.status AS invoice_status, i.amount_minor AS invoice_minor, n.approved_at
          FROM ledger_new_customer_months n
          JOIN ledger_customers c ON c.organization_id = n.organization_id AND c.id = n.customer_id
          LEFT JOIN ledger_invoices i ON i.organization_id = n.organization_id AND i.id = n.invoice_id
          WHERE n.period_month = :m ORDER BY c.name, n.subscription_id""", {"m": period})
        waiting = [{"subscription_id": r["subscription_id"], "customer_id": r["customer_id"],
                    "customer_name": r["customer_name"], "month": r["month"].isoformat()[:7],
                    "plan_minor": int(r["monthly_price_minor"])}
                   for r in one_billing.fee_due(c, today)[:ledger.MAX_LIST]]
    return {"month": period.isoformat()[:7], "fee_each_minor": new_customer_fee.FEE_MINOR,
            "ready": new_customer_fee.ready(period, today), "months": rows, "waiting": waiting}

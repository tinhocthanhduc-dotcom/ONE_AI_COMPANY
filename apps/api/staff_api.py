"""Staff and "Việc của tôi" over HTTP (ONE-081, ADR-0007 D7, C03 PR1).

- /org/my/cases: operator+; a person sees and acts only on cases assigned to them (others answer 404). No sales
  totals, ledger or AI cost here (RBAC unchanged).
- /org/staff: admin+ sets department, skills and capacity of a member.
- /org/staff/kpi/{YYYY-MM}: owner only (staff KPIs are personal data of employees).
- ONE-106: /org/staff/accounts, /org/staff/{id}/status, /org/staff/{id}/password: owner only (who can sign in is a
  permission change; never an owner from here); /org/staff/assign-open: admin+ gives every open case that has
  nobody to the lightest-loaded person of its department.
Notes are masked like support messages; audit metadata holds ids, steps and counts only.
"""
from typing import Literal
from uuid import UUID

import biz_metrics
import cases
import cases_api
import kpis
import processes
import quote_p2
import repair_p4
import restock_p7
import staff
import staff_targets
import support
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from tenant import TenantContext

router = APIRouter()
MY_LIMIT = 200
PRODUCTS_LIMIT = 2000
RECENT_DAYS = 7


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


class StaffAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str = Field(default="", max_length=cases.MAX_NOTE)
    amount_minor: int | None = Field(default=None, ge=0, le=kpis.MAX_MINOR)
    outcome: str | None = Field(default=None, max_length=40)  # ONE-085: a reason the step allows


class StaffCreate(BaseModel):
    """ONE-086: a person opens a case for themselves (processes with staff_create, e.g. a quote)."""
    model_config = ConfigDict(extra="forbid")
    process: str = Field(min_length=1, max_length=40)
    title: str = Field(min_length=1, max_length=200)
    customer_code: str | None = Field(default=None, min_length=1, max_length=100)
    note: str = Field(default="", max_length=cases.MAX_NOTE)


STAFF_QUOTE_HIDDEN = ("cost_minor", "margin_bp")  # the owner's figures: staff see flags, not cost


def staff_quote(quote):
    if quote is None:
        return None
    out = {k: v for k, v in quote.items() if k not in STAFF_QUOTE_HIDDEN}
    out["lines"] = [{k: v for k, v in line.items() if k != "cost_minor"} for line in quote["lines"]]
    return out


class NewAccount(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=254)
    name: str = Field(min_length=1, max_length=200)
    role: Literal[staff.ACCOUNT_ROLES] = "operator"
    department: Literal[processes.DEPARTMENTS] | None = None
    password: str = Field(min_length=1, max_length=1024)


class AccountStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["active", "suspended"]


class NewPassword(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(min_length=1, max_length=1024)


ACCOUNT_STATUS = {"forbidden": 403, "member": 404, "self": 403, "shared": 409, "email_taken": 409}
ACCOUNT_CHANGES_PER_HOUR = 30  # add, lock/unlock, password together, per organization


def _account_refuse(error):
    raise HTTPException(ACCOUNT_STATUS.get(error.code, 422), error.code) from None


def _account_rate(org):
    from main import allowed  # imported late: main includes this router
    if not allowed(("staff-account", str(org)), ACCOUNT_CHANGES_PER_HOUR, 3600):
        raise HTTPException(429, "Too many requests")


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    department: Literal[processes.DEPARTMENTS]
    skills: list[str] = Field(default_factory=list, max_length=staff.MAX_SKILLS)
    capacity: int = Field(default=10, ge=1, le=100)
    # ONE-120: the person's code in the sales software; absent = unchanged, "" or null = cleared.
    seller_code: str | None = Field(default=None, max_length=100)


class PersonTarget(BaseModel):
    """ONE-120: the owner sets a person's target (target null = give it back to the CEO split)."""
    model_config = ConfigDict(extra="forbid")
    user_id: UUID
    key: Literal[tuple(k.key for k in staff_targets.PEOPLE)]
    target: int | None = Field(ge=0, le=kpis.MAX_MINOR)


def _refuse(error):
    status = {"not_found": 404, "not_yours": 404, "closed": 409, "repeat": 409, "step": 409, "waiting": 409,
              "form": 409}.get(error.code, 422)
    raise HTTPException(status, error.code)


MINE = "c.assignee_type = 'user' AND c.assignee_id = :me"


def _mine(c, case_id, me):
    """Lock a case only if it is assigned to `me`: another person's case is 404 whether open or closed."""
    row = c.execute(text("SELECT * FROM cases WHERE id=:id FOR UPDATE"), {"id": case_id}).mappings().first()
    if row is None or row["assignee_type"] != "user" or row["assignee_id"] != me:
        raise HTTPException(404, "Not found")
    if row["status"] != "open":
        raise HTTPException(409, "closed")
    return row


def _flags(c, case_ids, me):
    """accept/start already recorded by this person on the current step of each case."""
    if not case_ids:
        return {}
    rows = c.execute(text("""SELECT e.case_id, e.kind FROM case_events e JOIN cases c ON c.id = e.case_id
      WHERE e.case_id = ANY(:ids) AND e.kind IN ('accept', 'start') AND e.actor_type = 'user' AND e.actor_id = :me
        AND e.created_at >= c.step_started_at"""), {"ids": case_ids, "me": me}).all()
    out = {}
    for r in rows:
        out.setdefault(r.case_id, set()).add(r.kind)
    return out


@router.get("/org/my/cases")
@access("operator")
def my_cases(request: Request):
    s = request.state.session
    me = s["user_id"]
    with cases_api._tx(s["organization_id"]) as c:
        rows = c.execute(text(f"""SELECT {cases_api.CASE_COLUMNS} FROM cases c
          WHERE {MINE} AND (c.status = 'open' OR c.closed_at >= now() - make_interval(days => :days))
          ORDER BY (c.status = 'open') DESC, c.step_due_at NULLS LAST, c.updated_at DESC, c.id LIMIT :limit"""),
          {"me": me, "days": RECENT_DAYS, "limit": MY_LIMIT}).mappings().all()
        flags = _flags(c, [r["id"] for r in rows if r["status"] == "open"], me)
        restocks = restock_p7.order_lists(c, [r["id"] for r in rows if r["process_key"] == restock_p7.PROCESS_KEY])
        briefs = repair_p4.briefs(c, [r["id"] for r in rows if r["process_key"] == repair_p4.WARRANTY])
        quotes = quote_p2.latest_many(c, [r["id"] for r in rows if r["process_key"] == quote_p2.PROCESS_KEY])
    items = []
    for r in rows:
        done = flags.get(r["id"], set())
        items.append(cases_api._case(r) | {"accepted": "accept" in done, "started": "start" in done,
                                           "quote": staff_quote(quotes.get(r["id"])),
                                           "restock": restocks.get(r["id"]), "brief": briefs.get(r["id"])})
    open_items = [i for i in items if i["status"] == "open"]
    return {"cases": items, "counts": {"open": len(open_items), "new": sum(not i["accepted"] for i in open_items),
                                       "overdue": sum(bool(i["overdue"]) for i in open_items)}}


@router.get("/org/my/cases/{case_id}")
@access("operator")
def my_case(case_id: UUID, request: Request):
    s = request.state.session
    with cases_api._tx(s["organization_id"]) as c:
        row = c.execute(text(f"SELECT {cases_api.CASE_COLUMNS} FROM cases c WHERE c.id = :id AND {MINE}"),
                        {"id": case_id, "me": s["user_id"]}).mappings().first()
        if row is None:
            raise HTTPException(404, "Not found")
        events = [dict(r) | {"id": str(r["id"])} for r in c.execute(text("""SELECT e.id, e.kind, e.from_step, e.to_step,
            e.actor_type, e.note, e.created_at,
            CASE e.actor_type WHEN 'user' THEN (SELECT d.display_name FROM org_member_directory() d WHERE d.user_id = e.actor_id)
              WHEN 'agent' THEN (SELECT a.role_key FROM agents a WHERE a.id = e.actor_id) END AS actor_label
          FROM case_events e WHERE e.case_id = :id ORDER BY e.created_at, e.id LIMIT 500"""), {"id": case_id}).mappings()]
        done = _flags(c, [row["id"]], s["user_id"]).get(row["id"], set()) if row["status"] == "open" else set()
        quote = staff_quote(quote_p2.latest(c, case_id))
        restock = restock_p7.order_lists(c, [case_id]).get(case_id)
    return {"case": cases_api._case(row) | {"accepted": "accept" in done, "started": "start" in done}, "events": events,
            "quote": quote, "restock": restock}


@router.post("/org/my/cases", status_code=201)
@access("operator")
def my_create(data: StaffCreate, request: Request):
    """ONE-086: open a quote case for oneself (the customer by its code; one open quote per customer)."""
    s = request.state.session
    process = processes.get(data.process)
    if process is None or not process.staff_create:
        raise HTTPException(422, "process")
    title, title_hits = cases_api._clean(data.title)
    body, note_hits = support.mask(data.note)
    if not title:
        raise HTTPException(422, "Invalid request")
    with cases_api._tx(s["organization_id"]) as c:
        case_id = cases_api.open_quote(c, s["organization_id"], title=title[:200], customer_code=data.customer_code,
                                       assignee_id=s["user_id"], created_by=s["user_id"], note=" ".join(body.split()))
    return {"id": str(case_id), "masked_values": title_hits + note_hits}


@router.get("/org/my/products")
@access("operator")
def my_products(request: Request):
    """ONE-086: the price list for entering a quote (code, name, list price); no cost, no stock value."""
    with cases_api._tx(request.state.session["organization_id"]) as c:
        rows = c.execute(text("""SELECT DISTINCT ON (p.code) p.code, p.name, p.price_minor FROM biz_products p
          WHERE p.code IS NOT NULL AND p.code <> ''
            AND p.source_id IN (SELECT ds.id FROM data_sources ds WHERE ds.deleted_at IS NULL)
          ORDER BY p.code, p.synced_at DESC, p.id LIMIT :limit"""), {"limit": PRODUCTS_LIMIT}).mappings().all()
    return {"products": [{"code": r["code"], "name": quote_p2.sales_agent._display(r["name"]),
                          "price_minor": r["price_minor"]} for r in rows], "truncated": len(rows) >= PRODUCTS_LIMIT}


@router.post("/org/my/cases/{case_id}/quote")
@access("operator")
def my_quote(case_id: UUID, data: cases_api.CaseQuote, request: Request):
    """ONE-086: the assignee enters the quote; it goes to the owner (declared before the generic action route)."""
    s = request.state.session
    with cases_api._tx(s["organization_id"]) as c:
        row = _mine(c, case_id, s["user_id"])
        quote, hits = cases_api.record_quote(c, s["organization_id"], row, data, s["user_id"])
    return {"id": str(case_id), "quote": staff_quote(quote), "masked_values": hits}


@router.post("/org/my/cases/{case_id}/promise")
@access("operator")
def my_promise(case_id: UUID, data: cases_api.CasePromise, request: Request):
    """ONE-084: the assignee records a customer's promise to pay (declared before the generic action route)."""
    s = request.state.session
    with cases_api._tx(s["organization_id"]) as c:
        row = _mine(c, case_id, s["user_id"])
        hits = cases_api.record_promise(c, s["organization_id"], row, data, s["user_id"])
    return {"id": str(case_id), "promised_on": data.promised_on.isoformat(), "masked_values": hits}


@router.post("/org/my/cases/{case_id}/to-quote")
@access("operator")
def my_to_quote(case_id: UUID, data: cases_api.CaseToQuote, request: Request):
    """ONE-109: the assignee moves a win-back or upsell case to a quote, which they then enter themselves
    (declared before the generic action route)."""
    s = request.state.session
    with cases_api._tx(s["organization_id"]) as c:
        row = _mine(c, case_id, s["user_id"])
        return cases_api.move_to_quote(c, s["organization_id"], row, data, s["user_id"])


@router.post("/org/my/cases/{case_id}/{action}")
@access("operator")
def my_action(case_id: UUID, action: Literal[cases.STAFF_ACTIONS], data: StaffAction, request: Request):
    s = request.state.session
    body, hits = support.mask(data.note)
    body = " ".join(body.split())
    with cases_api._tx(s["organization_id"]) as c:
        row = _mine(c, case_id, s["user_id"])  # review #194 I2: another person's case is 404, open or closed
        try:
            cases.staff_action(c, s["organization_id"], row, action, user_id=s["user_id"], note=body,
                               amount_minor=data.amount_minor, outcome=data.outcome)
        except cases.CaseError as error:
            _refuse(error)
    return {"id": str(case_id), "action": action, "masked_values": hits}


@router.get("/org/staff")
@access("admin")
def list_staff(request: Request):
    s = request.state.session
    with cases_api._tx(s["organization_id"]) as c:
        people = staff.members(c)
        open_without = staff.unassigned(c)
        if s["role"] == "owner":  # ONE-106: e-mails (sign-in names) for the owner only
            mail = staff.emails(c, request.state.session_hash)
            people = [p | {"email": mail.get(p["user_id"])} for p in people]
    departments = [{"key": k, "name": v} for k, v in processes.DEPARTMENT_NAMES.items() if k != "owner"]
    return {"staff": people, "departments": departments, "unassigned": open_without}


@router.post("/org/staff/accounts", status_code=201)
@access("owner")
def add_account(data: NewAccount, request: Request):
    s = request.state.session
    _account_rate(s["organization_id"])
    with cases_api._tx(s["organization_id"]) as c:
        try:
            user_id = staff.add_account(c, s["organization_id"], actor_id=s["user_id"],
                                        actor_session=request.state.session_hash, email=data.email, name=data.name,
                                        role=data.role, department=data.department, password=data.password,
                                        request=request)
        except staff.StaffError as error:
            _account_refuse(error)
    return {"user_id": user_id, "role": data.role, "department": data.department}


@router.post("/org/staff/assign-open")
@access("admin")
def assign_open(request: Request):
    s = request.state.session
    with cases_api._tx(s["organization_id"]) as c:
        return staff.assign_unassigned(c, s["organization_id"], actor_id=s["user_id"], request=request)


@router.post("/org/staff/{user_id}/status")
@access("owner")
def account_status(user_id: UUID, data: AccountStatus, request: Request):
    s = request.state.session
    _account_rate(s["organization_id"])  # review #235 I1: lock/unlock counts like add and password
    with cases_api._tx(s["organization_id"]) as c:
        try:
            released = staff.set_status(c, s["organization_id"], user_id, data.status, actor_id=s["user_id"],
                                        actor_session=request.state.session_hash, request=request)
        except staff.StaffError as error:
            _account_refuse(error)
    return {"user_id": str(user_id), "status": data.status, "cases_released": released}


@router.post("/org/staff/{user_id}/password")
@access("owner")
def account_password(user_id: UUID, data: NewPassword, request: Request):
    s = request.state.session
    _account_rate(s["organization_id"])
    with cases_api._tx(s["organization_id"]) as c:
        try:
            staff.reset_password(c, s["organization_id"], user_id, data.password, actor_id=s["user_id"],
                                 actor_session=request.state.session_hash, request=request)
        except staff.StaffError as error:
            _account_refuse(error)
    return {"user_id": str(user_id)}


@router.post("/org/staff/{user_id}")
@access("admin")
def set_profile(user_id: UUID, data: Profile, request: Request):
    s = request.state.session
    with cases_api._tx(s["organization_id"]) as c:
        try:
            seller = data.seller_code if "seller_code" in data.model_fields_set else staff.KEEP
            skills = staff.set_profile(c, s["organization_id"], user_id, data.department, data.skills, data.capacity,
                                       actor_id=s["user_id"], request=request, seller_code=seller)
        except staff.StaffError as error:
            raise HTTPException({"member": 404, "seller_taken": 409}.get(error.code, 422), error.code) from None
    return {"user_id": str(user_id), "department": data.department, "skills": skills, "capacity": data.capacity}


@router.get("/org/staff/kpi/{month}")
@access("owner")
def staff_kpi(month: str, request: Request):
    try:
        first = kpis.parse_month(month)
    except kpis.KpiError:
        raise HTTPException(422, "month") from None
    with cases_api._tx(request.state.session["organization_id"]) as c:
        return {"month": month, "staff": staff.kpi(c, first)}


# ---- ONE-120: targets of each person ------------------------------------------------------------------------------

def _engine():
    from main import engine  # imported late: main includes this router
    return engine()


def _target_month(c, raw, *, write):
    today = kpis.today_in(biz_metrics._timezone(c))
    try:
        month = kpis.parse_month(raw)
        kpis.check_month(month, today, write=write)
    except kpis.KpiError:
        raise HTTPException(422, "month") from None
    return month, today


@router.get("/org/staff/targets/{month}")
@access("owner")
def staff_targets_month(month: str, request: Request):
    """Every person's targets and actuals (personal data of employees: owner only)."""
    org = request.state.session["organization_id"]
    with biz_metrics.snapshot_transaction(_engine(), TenantContext(org)) as c:
        first, today = _target_month(c, month, write=False)
        return staff_targets.build(c, org, first, today)


@router.post("/org/staff/targets/{month}")
@access("owner")
def set_staff_target(month: str, data: PersonTarget, request: Request):
    """The owner sets a person's target by hand, or (target null) gives it back to the CEO split."""
    s = request.state.session
    org = s["organization_id"]
    with biz_metrics.snapshot_transaction(_engine(), TenantContext(org)) as c:
        first, _today = _target_month(c, month, write=True)
        sellers = staff_targets.history(c, first, biz_metrics._timezone(c))
    with cases_api._tx(org) as c:
        try:
            if data.target is None:
                staff_targets.reset_target(c, org, first, data.user_id, data.key, actor_id=s["user_id"], request=request)
                if staff_targets.BY_KEY[data.key].split:
                    staff_targets.split(c, org, first, sellers, actor_id=s["user_id"], request=request)
            else:
                staff_targets.set_target(c, org, first, data.user_id, data.key, data.target, actor_id=s["user_id"],
                                         request=request)
        except staff_targets.TargetError as error:
            raise HTTPException({"member": 404, "not_owner_set": 409}.get(error.code, 422), error.code) from None
    return {"month": month, "user_id": str(data.user_id), "key": data.key, "target": data.target}


@router.get("/org/my/targets")
@access("operator")
def my_targets(request: Request):
    """"Việc của tôi": this month's targets and actuals of the signed-in person only."""
    s = request.state.session
    org = s["organization_id"]
    with biz_metrics.snapshot_transaction(_engine(), TenantContext(org)) as c:
        today = kpis.today_in(biz_metrics._timezone(c))
        body = staff_targets.build(c, org, today.replace(day=1), today, only=s["user_id"])
    people = body.pop("people")
    return body | {"me": people[0] if people else None}

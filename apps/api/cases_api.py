"""Cases ("Việc") over HTTP (ONE-073 / C01, ADR-0007 D2, D3).

Admin+ in this wave (C03 opens a person's own cases to operators). Notes are masked like support messages
(e-mail addresses and phone numbers never stored). Audit metadata holds ids, process, steps and counts only.
"""
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Literal
from uuid import UUID

import ads  # noqa: F401  (registers the ad plan process)
import agent_work
import app_decisions
import biz_metrics
import brief_review  # noqa: F401  (registers the brief review process, ONE-181)
import cases
import collections_p6  # noqa: F401  (registers the collect process)
import connected_apps  # registers the app task process (ONE-114)
import inquiries  # noqa: F401  (registers the inquiry process)
import month_plan  # noqa: F401  (registers the month plan process, ONE-183)
import one_billing  # noqa: F401  (registers ONE's own billing processes)
import one_lead_cases  # noqa: F401  (registers the lead process of ONE)
import plan_daily  # noqa: F401  (registers the late plan item process, ONE-191)
import processes
import prospects  # noqa: F401  (registers the prospect process)
import quote_p2
import recurring_p5  # noqa: F401  (registers the ink process)
import repurchase_p1  # noqa: F401  (registers the repurchase process)
import restock_p7
import review_asks  # noqa: F401  (registers the review ask process)
import sales_push
import support
from fastapi import APIRouter, HTTPException, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

router = APIRouter(prefix="/org/cases")
MAX_LIST = 200
MAX_DUE = timedelta(days=366)
VIEWS = ("open", "overdue", "exceptions", "closed", "all", "accept", "unassigned", "waiting", "doing", "done_month")


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _tx(org):
    from main import engine  # imported late: main includes this router
    return tenant_transaction(engine(), TenantContext(org))


class AppDecision(BaseModel):
    """ONE-207: the owner's one-click decision on the app item behind a Việc."""
    model_config = ConfigDict(extra="forbid")
    action: Literal[connected_apps.ACTIONS]


class Assignee(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["user", "agent"]
    id: UUID


class CaseCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    process: str = Field(min_length=1, max_length=40)
    title: str = Field(min_length=1, max_length=200)
    department: Literal[processes.DEPARTMENTS] = "owner"
    assignee: Assignee | None = None
    auto_assign: bool = False  # ONE-081: no assignee given -> staff of the department with the lightest load
    due_at: AwareDatetime | None = None
    note: str = Field(default="", max_length=cases.MAX_NOTE)
    customer_code: str | None = Field(default=None, min_length=1, max_length=100)  # ONE-086: quote for this customer


class CaseAdvance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    to_step: str = Field(min_length=1, max_length=40)
    note: str = Field(default="", max_length=cases.MAX_NOTE)
    outcome: str | None = Field(default=None, max_length=40)
    amount_minor: int | None = Field(default=None, ge=0, le=10**15)


class CasePromise(BaseModel):
    """ONE-084: a customer's promise to pay, recorded on a step that allows it."""
    model_config = ConfigDict(extra="forbid")
    promised_on: date
    amount_minor: int | None = Field(default=None, ge=0, le=10**15)
    note: str = Field(default="", max_length=500)


def record_promise(c, org, row, data, user_id):
    body, hits = support.mask(data.note)
    try:
        cases.promise(c, org, row, actor_id=user_id, promised_on=data.promised_on, amount_minor=data.amount_minor,
                      note=" ".join(body.split()), today=datetime.now(cases.VN).date())
    except cases.CaseError as error:
        _refuse(error)
    return hits


class QuoteLine(BaseModel):
    """ONE-086: one quote line; the product by its id or its code in the synced catalogue."""
    model_config = ConfigDict(extra="forbid")
    product_id: UUID | None = None
    code: str | None = Field(default=None, min_length=1, max_length=100)
    quantity: Decimal = Field(gt=0, le=quote_p2.MAX_QUANTITY, max_digits=9, decimal_places=3)
    unit_price_minor: int = Field(ge=0, le=10**12)


class CaseQuote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lines: list[QuoteLine] = Field(min_length=1, max_length=quote_p2.MAX_LINES)
    note: str = Field(default="", max_length=500)


def record_quote(c, org, row, data, user_id, by_owner=False):
    if any((line.product_id is None) == (line.code is None) for line in data.lines):
        raise HTTPException(422, "product")
    body, hits = support.mask(data.note)
    try:
        quote = quote_p2.submit(c, org, row, [line.model_dump() for line in data.lines], user_id=user_id,
                                note=" ".join(body.split()), by_owner=by_owner)
    except quote_p2.QuoteError as error:
        raise HTTPException(422, error.code) from None
    except cases.CaseError as error:
        _refuse(error)
    return quote, hits


def customer_by_code(c, code):
    """A live customer by its code in the business's software (staff know codes; no customer list is shown)."""
    return c.scalar(text("""SELECT c.id FROM biz_customers c WHERE c.code = :code
      AND c.source_id IN (SELECT ds.id FROM data_sources ds WHERE ds.deleted_at IS NULL)
      ORDER BY c.synced_at DESC, c.id LIMIT 1"""), {"code": code})


def open_quote(c, org, *, title, customer_code, assignee_id, created_by, note):
    customer = None
    if customer_code is not None:
        customer = customer_by_code(c, customer_code)
        if customer is None:
            raise HTTPException(422, "customer")
    try:
        case_id, created = quote_p2.open_for(c, org, title=title, customer_id=customer, assignee_id=assignee_id,
                                             created_by=created_by, note=note)
    except cases.CaseError as error:
        _refuse(error)
    if not created:
        raise HTTPException(409, "exists")  # one open quote per customer
    return case_id


class CaseNote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str = Field(min_length=1, max_length=cases.MAX_NOTE)


class CaseAssign(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assignee: Assignee | None = None


class CaseCancel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str = Field(default="", max_length=cases.MAX_NOTE)


def _clean(value):
    cleaned, hits = support.mask(value)
    return " ".join(cleaned.split()), hits


def _refuse(error):
    status = {"not_found": 404, "not_yours": 404, "closed": 409, "step": 409, "repeat": 409, "outcome": 422,
              "assignee": 422, "department": 422, "unknown_step": 409, "promise": 409, "form": 409}.get(error.code, 422)
    raise HTTPException(status, error.code)


def _step_info(process_key, step_key):
    process = processes.get(process_key)
    step = process.step(step_key) if process else None
    if step is None:
        return {"process_title": process.title if process else process_key, "step_title": step_key, "level": None,
                "next": [], "outcomes": [], "promise": False, "staff_outcomes": [], "form": None, "to_quote": False, "staff_amount": False,
                "moves_on": False}
    return {"process_title": process.title, "step_title": step.title, "level": step.level,
            "next": [{"key": n, "title": "Hoàn thành" if n == processes.DONE else process.step(n).title,
                      "form_only": n != processes.DONE and process.step(n).form_only} for n in step.next],
            # ONE-109: "Chuyển sang báo giá" (win-back, upsell) and a plain "Xong" that moves on (e.g. to "wait").
            "to_quote": process.key in sales_push.PROCESSES and "quoting" in step.next,
            "staff_amount": process.staff_amount,
            "moves_on": any(n != processes.DONE and not process.step(n).form_only for n in step.next),
            "outcomes": list(process.outcomes) if processes.DONE in step.next else [],
            "promise": step.promise_to is not None, "staff_outcomes": list(step.staff_outcomes), "form": step.form}


CASE_COLUMNS = """c.id, c.process_key, c.title, c.status, c.step_key, c.step_started_at, c.step_due_at, c.due_at,
  c.department, c.assignee_type, c.assignee_id, c.subject_type, c.escalation, c.outcome_code, c.outcome_amount_minor,
  c.created_at, c.updated_at, c.closed_at,
  (c.status = 'open' AND c.step_due_at < now()) AS overdue,
  (SELECT ca.base_url || t.path FROM app_tasks t JOIN connected_apps ca ON ca.organization_id = t.organization_id
    AND ca.id = t.app_id WHERE c.process_key = 'app_task' AND t.organization_id = c.organization_id
    AND t.case_id = c.id ORDER BY t.first_seen_at DESC LIMIT 1) AS app_link,
  CASE c.assignee_type WHEN 'user' THEN (SELECT d.display_name FROM org_member_directory() d WHERE d.user_id = c.assignee_id)
    WHEN 'agent' THEN (SELECT a.role_key FROM agents a WHERE a.id = c.assignee_id) END AS assignee_label"""
VIEW_FILTER = {
    "open": "c.status = 'open'",
    "overdue": "c.status = 'open' AND c.step_due_at < now()",
    "exceptions": "c.status = 'open' AND c.escalation >= 3",
    "closed": "c.status <> 'open'",
    "all": "TRUE",
    # ONE-185 (CEO Command Center): one list per state counted there (command_center.state_of). The step keys come
    # from the process registry, so these filter on "process.step" pairs passed as a parameter.
    "accept": "c.status = 'open' AND c.escalation < 3 AND (c.process_key || '.' || c.step_key) = ANY(:accept)",
    "waiting": "c.status = 'open' AND c.escalation < 3 AND NOT (c.process_key || '.' || c.step_key) = ANY(:accept)"
               " AND (c.process_key || '.' || c.step_key) = ANY(:system)",
    "unassigned": "c.status = 'open' AND c.escalation < 3 AND c.assignee_type IS NULL"
                  " AND NOT (c.process_key || '.' || c.step_key) = ANY(:accept)"
                  " AND NOT (c.process_key || '.' || c.step_key) = ANY(:system)",
    "doing": "c.status = 'open' AND c.escalation < 3 AND c.assignee_type IS NOT NULL"
             " AND NOT (c.process_key || '.' || c.step_key) = ANY(:accept)"
             " AND NOT (c.process_key || '.' || c.step_key) = ANY(:system)",
    "done_month": "c.status = 'done' AND c.closed_at >= (date_trunc('month', now() AT TIME ZONE :tz) AT TIME ZONE :tz)",
}


def step_keys():
    """("process.step" of acceptance steps, of steps the system does), from the registry (command_center.state_of)."""
    accept, system = [], []
    for p in processes.REGISTRY.values():
        for s in p.steps:
            if s.assign_to == "creator":
                accept.append(f"{p.key}.{s.key}")
            elif s.level in ("A", "A+"):
                system.append(f"{p.key}.{s.key}")
    return sorted(accept), sorted(system)


def _case(row):
    out = dict(row)
    out["id"] = str(out["id"])
    out["assignee_id"] = str(out["assignee_id"]) if out["assignee_id"] else None
    out["department_name"] = processes.DEPARTMENT_NAMES.get(out["department"], out["department"])
    return out | _step_info(row["process_key"], row["step_key"])


@router.get("")
@access("admin")
def list_cases(request: Request, view: str = "open", department: str | None = None):
    if view not in VIEWS:
        raise HTTPException(422, "Invalid view")
    if department is not None and department not in processes.DEPARTMENTS:
        raise HTTPException(422, "Invalid department")
    accept, system = step_keys()
    with _tx(request.state.session["organization_id"]) as c:
        tz = biz_metrics._timezone(c)
        counts = dict(c.execute(text("""SELECT count(*) FILTER (WHERE status='open') AS open,
            count(*) FILTER (WHERE status='open' AND step_due_at < now()) AS overdue,
            count(*) FILTER (WHERE status='open' AND escalation = 2) AS escalated,
            count(*) FILTER (WHERE status='open' AND escalation >= 3) AS exceptions,
            count(*) FILTER (WHERE status='done' AND closed_at >= now() - interval '7 days') AS done_7d
          FROM cases""")).mappings().one())
        rows = c.execute(text(f"""SELECT {CASE_COLUMNS} FROM cases c WHERE {VIEW_FILTER[view]}
          AND (CAST(:department AS text) IS NULL OR c.department = :department)
          ORDER BY (c.status = 'open') DESC, c.escalation DESC, c.step_due_at NULLS LAST, c.updated_at DESC, c.id
          LIMIT :limit"""), {"limit": MAX_LIST, "department": department, "accept": accept, "system": system,
                             "tz": tz}).mappings().all()
        people = [{"id": str(r["user_id"]), "name": r["display_name"], "role": r["role"]} for r in c.execute(text("""
          SELECT user_id, display_name, role FROM org_member_directory() WHERE active AND role = ANY(:roles)
          ORDER BY display_name, user_id LIMIT 200"""), {"roles": list(cases.ASSIGNABLE_ROLES)}).mappings()]
        agents = [{"id": str(r["id"]), "role_key": r["role_key"]} for r in c.execute(text(
            "SELECT id, role_key FROM agents WHERE status='active' ORDER BY role_key, id LIMIT 200")).mappings()]
    manual = [{"key": p.key, "title": p.title} for p in processes.REGISTRY.values() if p.manual_create]
    departments = [{"key": k, "name": v} for k, v in processes.DEPARTMENT_NAMES.items()]
    return {"view": view, "department": department, "counts": counts, "cases": [_case(r) for r in rows], "people": people, "agents": agents,
            "processes": manual, "departments": departments}


@router.get("/{case_id}")
@access("admin")
def get_case(case_id: UUID, request: Request):
    with _tx(request.state.session["organization_id"]) as c:
        row = c.execute(text(f"SELECT {CASE_COLUMNS} FROM cases c WHERE c.id=:id"), {"id": case_id}).mappings().first()
        if row is None:
            raise HTTPException(404, "Not found")
        events = [dict(r) | {"id": str(r["id"])} for r in c.execute(text("""SELECT e.id, e.kind, e.from_step, e.to_step,
            e.actor_type, e.note, e.created_at,
            CASE e.actor_type WHEN 'user' THEN (SELECT d.display_name FROM org_member_directory() d WHERE d.user_id = e.actor_id)
              WHEN 'agent' THEN (SELECT a.role_key FROM agents a WHERE a.id = e.actor_id) END AS actor_label
          FROM case_events e WHERE e.case_id=:id ORDER BY e.created_at, e.id LIMIT 500"""), {"id": case_id}).mappings()]
        quote = quote_p2.latest(c, case_id)
        restock = None
        if row["process_key"] == restock_p7.PROCESS_KEY:  # ONE-226: what to buy, and what is owed to the supplier now
            restock = restock_p7.latest(c, case_id)
            if restock is not None:
                restock["debt_minor"] = restock_p7.debt(c, c.scalar(text("SELECT subject_ref FROM cases WHERE id=:id"), {"id": case_id}))
        work = agent_work.for_case(c, case_id)
        app_task = None
        if row["process_key"] == connected_apps.PROCESS_KEY:  # ONE-207: what the owner may press, and its result
            actions = c.scalar(text("""SELECT actions FROM app_tasks WHERE case_id=:id AND status='open'
              ORDER BY first_seen_at DESC LIMIT 1"""), {"id": case_id})
            app_task = {"actions": list(actions or []), "decision": app_decisions.pending(c, case_id)}
    return {"case": _case(row), "events": events, "quote": quote, "app_task": app_task, "agent_work": work,
            "restock": restock}


@router.post("/{case_id}/app-decision")
@access("owner")
def app_decision(case_id: UUID, data: AppDecision, request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        try:
            decision = app_decisions.decide(c, s["organization_id"], case_id, data.action, s["user_id"])
        except app_decisions.Refused as error:
            raise HTTPException(error.status, error.code) from None
    return {"id": str(decision), "status": "pending"}


@router.post("", status_code=201)
@access("admin")
def create_case(data: CaseCreate, request: Request):
    s = request.state.session
    process = processes.get(data.process)
    if process is None or not process.manual_create:
        raise HTTPException(422, "process")
    title, title_hits = _clean(data.title)
    body, note_hits = support.mask(data.note)
    if not title:
        raise HTTPException(422, "Invalid request")
    now = datetime.now(UTC)
    if data.due_at is not None and not (now < data.due_at <= now + MAX_DUE):
        raise HTTPException(422, "Invalid due time")
    if data.customer_code is not None and process.key != quote_p2.PROCESS_KEY:
        raise HTTPException(422, "customer")
    with _tx(s["organization_id"]) as c:
        atype, aid = (data.assignee.type, data.assignee.id) if data.assignee else (None, None)
        if aid is None and data.auto_assign:
            aid = cases.suggest_assignee(c, s["organization_id"], process.first.department or data.department)
            atype = "user" if aid else None
        if process.key == quote_p2.PROCESS_KEY:
            if atype == "agent":
                raise HTTPException(422, "assignee")  # a person sends the quote
            case_id = open_quote(c, s["organization_id"], title=title[:200], customer_code=data.customer_code,
                                 assignee_id=aid, created_by=s["user_id"], note=body)
            return {"id": str(case_id), "masked_values": title_hits + note_hits, "assigned": aid is not None}
        try:
            case_id, _ = cases.open_case(c, s["organization_id"], process, title=title[:200], department=data.department,
                                         assignee_type=atype, assignee_id=aid, due_at=data.due_at,
                                         created_by=s["user_id"], note=body)
        except cases.CaseError as error:
            _refuse(error)
    return {"id": str(case_id), "masked_values": title_hits + note_hits, "assigned": aid is not None}


def _locked(c, case_id):
    try:
        return cases.lock(c, case_id)
    except cases.CaseError as error:
        _refuse(error)


@router.post("/{case_id}/advance")
@access("admin")
def advance_case(case_id: UUID, data: CaseAdvance, request: Request):
    s = request.state.session
    body, hits = support.mask(data.note)
    with _tx(s["organization_id"]) as c:
        row = _locked(c, case_id)
        process = processes.get(row["process_key"])
        if data.outcome is not None and (data.to_step != processes.DONE or process is None
                                         or data.outcome not in process.outcomes):
            raise HTTPException(422, "outcome")
        target = process.step(data.to_step) if process is not None else None
        if target is not None and target.form_only:  # ONE-109: e.g. "quoting" opens the quote case first
            raise HTTPException(409, "form")
        current = process.step(row["step_key"]) if process is not None else None
        if current is not None and current.form == "app":  # ONE-114: the work is done (and closed) in the app
            raise HTTPException(409, "form")
        try:
            cases.advance(c, s["organization_id"], row, data.to_step, actor_type="user", actor_id=s["user_id"], note=body,
                          outcome_code=data.outcome, outcome_amount_minor=data.amount_minor)
        except cases.CaseError as error:
            _refuse(error)
    return {"id": str(case_id), "step": data.to_step, "masked_values": hits}


@router.post("/{case_id}/promise")
@access("admin")
def promise_case(case_id: UUID, data: CasePromise, request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        row = _locked(c, case_id)
        hits = record_promise(c, s["organization_id"], row, data, s["user_id"])
    return {"id": str(case_id), "promised_on": data.promised_on.isoformat(), "masked_values": hits}


@router.post("/{case_id}/quote")
@access("admin")
def quote_case(case_id: UUID, data: CaseQuote, request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        row = _locked(c, case_id)
        quote, hits = record_quote(c, s["organization_id"], row, data, s["user_id"], by_owner=True)
    return {"id": str(case_id), "quote": quote, "masked_values": hits}


class CaseToQuote(BaseModel):
    """ONE-109: a win-back or upsell case moves to a quote (the customer is interested)."""
    model_config = ConfigDict(extra="forbid")
    note: str = Field(default="", max_length=500)


def move_to_quote(c, org, row, data, user_id):
    body, hits = _clean(data.note)
    try:
        quote_id, created = sales_push.to_quote(c, org, row, user_id=user_id, note=body)
    except cases.CaseError as error:
        _refuse(error)
    return {"id": str(row["id"]), "quote_case_id": str(quote_id), "quote_created": created, "masked_values": hits}


@router.post("/{case_id}/to-quote")
@access("admin")
def to_quote_case(case_id: UUID, data: CaseToQuote, request: Request):
    """ONE-109: admin+; the quote goes to the case's assignee when that is an active person, else to the admin."""
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        row = _locked(c, case_id)
        who = row["assignee_id"] if row["assignee_type"] == "user" and cases._active_member(
            c, s["organization_id"], row["assignee_id"]) else s["user_id"]
        return move_to_quote(c, s["organization_id"], row, data, who)


@router.post("/{case_id}/note")
@access("admin")
def note_case(case_id: UUID, data: CaseNote, request: Request):
    s = request.state.session
    body, hits = support.mask(data.note)
    if not body:
        raise HTTPException(422, "Invalid request")
    with _tx(s["organization_id"]) as c:
        row = _locked(c, case_id)
        cases.note(c, s["organization_id"], row, actor_id=s["user_id"], body=body)
    return {"id": str(case_id), "masked_values": hits}


@router.post("/{case_id}/assign")
@access("admin")
def assign_case(case_id: UUID, data: CaseAssign, request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        row = _locked(c, case_id)
        try:
            cases.assign(c, s["organization_id"], row, data.assignee.type if data.assignee else None,
                         data.assignee.id if data.assignee else None, actor_id=s["user_id"])
        except cases.CaseError as error:
            _refuse(error)
    return {"id": str(case_id)}


@router.post("/{case_id}/cancel")
@access("admin")
def cancel_case(case_id: UUID, data: CaseCancel, request: Request):
    s = request.state.session
    body, hits = support.mask(data.note)
    with _tx(s["organization_id"]) as c:
        row = _locked(c, case_id)
        cases.cancel(c, s["organization_id"], row, actor_id=s["user_id"], note=body)
    return {"id": str(case_id), "status": "cancelled", "masked_values": hits}

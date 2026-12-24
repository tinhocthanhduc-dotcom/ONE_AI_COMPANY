"""The owner's requests to departments (ONE-186, CC2, DATA-CONTRACT §120).

The owner (or an admin) states what he wants, the expected result and a deadline, and splits it into Việc for the
departments: each item is one case of the "Việc giao tay" process (the department does it, the person who asked
accepts it), given to the least loaded staff of that department when nobody is named. The request's progress is the
share of its Việc done. When none is open any more the request waits for the owner's decision:
- accept: the request is closed as done (at least one of its Việc done, none open);
- redo: one more round, with at least one new Việc and a note on what is missing;
- cancel: the request and its open Việc are cancelled.
Decided requests are final (trigger). Nothing is sent outside. Admin+ (titles may name customers); titles and texts
are masked like case notes.

ONE-189 (Founder 19/12/2026 "tự đề xuất", DATA-CONTRACT §121): the owner may ask the CEO agent to propose the split
(`ceo_plan` on create, or POST /{id}/plan later, e.g. for the next round). That makes one CEO task (model cost, budget
checked); its proposal (request_plan.py) is shown on the request page, and no Việc is opened until the owner edits it
and creates them. A Marketing Việc with `app_brief` also writes a DRAFT brief for the marketing app (app_briefs):
the owner still sends it from "Giao việc cho app".
"""
import hashlib
import json
from datetime import date, datetime, time, timedelta
from typing import Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import agent_work
import app_briefs
import audit
import biz_metrics
import budget
import cases
import cases_api
import processes
import request_plan
import support
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

router = APIRouter(prefix="/org/requests")
MAX_ITEMS = 10
MAX_ROUNDS = 20
MAX_AHEAD = timedelta(days=366)
DUE_HOUR = time(17, 0)  # an item's deadline: the request's day, end of office hours, business time zone
MAX_LIST = 100
STAGES = ("running", "review", "accepted", "cancelled")
PLAN_PRIORITY = 5
PLAN_OPEN_STATES = ("draft", "ready", "running", "blocked", "review", "changes")  # = scheduler.OPEN_STATES
MAX_PLANS = 20


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _engine():
    from main import engine  # imported late: main includes this router
    return engine()


def _tx(org):
    return tenant_transaction(_engine(), TenantContext(org))


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid")
    department: Literal[tuple(processes.DEPARTMENTS)]
    title: str = Field(min_length=1, max_length=200)
    assignee: cases_api.Assignee | None = None  # none: the department's least loaded staff, else nobody
    app_brief: bool = False  # ONE-189: a Marketing Việc may also write a draft brief for the marketing app
    ai: bool = False  # ONE-211: the department's agent does it and another agent checks, when they can
    why: str = Field(default="", max_length=300)  # ONE-211: goes with the title to the agent

    @model_validator(mode="after")
    def brief_only_for_marketing(self):
        if self.app_brief and self.department != "marketing":
            raise ValueError("app_brief is only for a marketing item")
        if self.ai and (self.app_brief or self.assignee is not None):
            raise ValueError("ai goes without an assignee or an app brief")
        return self


class RequestCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)
    result: str = Field(default="", max_length=2000)
    due_on: date
    items: list[Item] = Field(default_factory=list, max_length=MAX_ITEMS)
    ceo_plan: bool = False  # ONE-189: ask the CEO agent to propose the split (the items may then be empty)

    @model_validator(mode="after")
    def items_or_plan(self):
        if not self.items and not self.ceo_plan:
            raise ValueError("give items or ask the CEO for a plan")
        return self


class ItemsAdd(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[Item] = Field(min_length=1, max_length=MAX_ITEMS)


class Decide(BaseModel):
    model_config = ConfigDict(extra="forbid")
    verdict: Literal["accept", "redo", "cancel"]
    note: str = Field(default="", max_length=1000)
    items: list[Item] = Field(default_factory=list, max_length=MAX_ITEMS)  # redo: the new round's Việc


def _clean(value):
    cleaned, hits = support.mask(value)
    return " ".join(cleaned.split()), hits


def stage(status, open_items, total_items):
    """running while a Việc is open; review when all are closed (the owner decides); else the decision."""
    if status != "open":
        return status
    return "review" if total_items and not open_items else "running"


def _due_at(due_on, tz):
    return datetime.combine(due_on, DUE_HOUR, tzinfo=ZoneInfo(tz))


def _check_due(due_on, today):
    if not (today <= due_on <= today + MAX_AHEAD):
        raise HTTPException(422, "due_on")


def _brief_app(c):
    return c.scalar(text("""SELECT id FROM connected_apps WHERE status='active' AND 'briefs.read' = ANY(scopes)
      ORDER BY created_at, id LIMIT 1"""))


def _add_items(c, org, request_id, rnd, items, due_at, user_id, request_title=""):
    """One manual case per item, linked to the request; a draft app brief for each `app_brief` item (ONE-189).
    Returns (case ids, masked values, brief ids)."""
    ids, hits, briefs = [], 0, []
    app_id = _brief_app(c) if any(i.app_brief for i in items) else None
    if any(i.app_brief for i in items) and app_id is None:
        raise HTTPException(409, "no_brief_app")
    for item in items:
        title, h = _clean(item.title)
        hits += h
        if not title:
            raise HTTPException(422, "title")
        atype, aid = (item.assignee.type, item.assignee.id) if item.assignee else (None, None)
        picked = agent_work.pick(c, item.department) if item.ai else None
        if picked is not None:
            atype, aid = "agent", picked[1]
        elif aid is None:
            aid = cases.suggest_assignee(c, org, item.department)
            atype = "user" if aid else None
        try:
            case_id, _ = cases.open_case(c, org, processes.get("manual"), title=title[:200], department=item.department,
                                         assignee_type=atype, assignee_id=aid, due_at=due_at, created_by=user_id,
                                         note="Việc của một yêu cầu giao phòng ban.")
        except cases.CaseError as error:
            cases_api._refuse(error)
        if picked is not None:
            agent_work.take(c, org, case_id, picked, f"{title}. {item.why}" if item.why else title)
        c.execute(text("""INSERT INTO request_items(id, organization_id, request_id, case_id, round)
          VALUES (:id, :org, :req, :case, :round)"""), {"id": uuid4(), "org": org, "req": request_id, "case": case_id,
                                                       "round": rnd})
        ids.append(str(case_id))
        if item.app_brief:
            today = datetime.now(due_at.tzinfo).date()
            data = {"title": title, "note": f"Từ yêu cầu giao phòng ban: {request_title}", "start_on": today,
                    "due_on": max(due_at.date(), today)}
            try:
                briefs.append(app_briefs.create(c, org, app_id, data, user_id=user_id)["id"])
            except app_briefs.Invalid as error:
                raise HTTPException(422, f"brief_{error}") from None
    return ids, hits, briefs


def _start_plan(c, org, request_id, user_id):
    """One CEO task proposing the split (request_plan.py). 409 when no active CEO agent, its budget is used up, a
    proposal is still being made, or the request asked too many times."""
    agent = c.scalar(text("SELECT id FROM agents WHERE role_key='ceo' AND status='active' ORDER BY created_at, id LIMIT 1"))
    if agent is None:
        raise HTTPException(409, "no_ceo")
    key = f"{request_plan.KEY_PREFIX}{request_id}:%"
    asked = c.execute(text("""SELECT count(*) AS n, count(*) FILTER (WHERE state = ANY(:open)) AS open
      FROM tasks WHERE idempotency_key LIKE :key"""), {"key": key, "open": list(PLAN_OPEN_STATES)}).mappings().one()
    if asked["open"]:
        raise HTTPException(409, "planning")
    if asked["n"] >= MAX_PLANS:
        raise HTTPException(409, "too_many")
    if not budget.available(c, org, agent):
        raise HTTPException(409, "budget")
    task_key = request_plan.task_key(request_id, asked["n"] + 1)
    task_input = {"request_id": str(request_id)}
    task_id = uuid4()
    c.execute(text("""INSERT INTO tasks(id, organization_id, title, input, state, assignee_type, agent_id, created_by,
        idempotency_key, request_hash, priority)
      VALUES (:id, :org, 'CEO đề xuất chia việc cho một yêu cầu', CAST(:input AS jsonb), 'ready', 'agent', :agent, :by,
        :key, :hash, :priority)"""),
              {"id": task_id, "org": org, "input": json.dumps(task_input), "agent": agent, "by": user_id,
               "key": task_key, "hash": hashlib.sha256(task_key.encode()).hexdigest(), "priority": PLAN_PRIORITY})
    audit.record(c, org, "task.create", actor_id=user_id, target_type="task", target_id=task_id,
                 metadata={"source": "request_plan", "request_id": str(request_id), "agent_id": str(agent)})
    return str(task_id)


def _counts(c, request_id=None):
    """Per request: items, open, done, overdue (current tenant)."""
    rows = c.execute(text("""SELECT i.request_id, count(*) AS total,
        count(*) FILTER (WHERE k.status = 'open') AS open,
        count(*) FILTER (WHERE k.status = 'done') AS done,
        count(*) FILTER (WHERE k.status = 'open' AND k.step_due_at < now()) AS overdue
      FROM request_items i JOIN cases k ON k.organization_id = i.organization_id AND k.id = i.case_id
      WHERE CAST(:req AS uuid) IS NULL OR i.request_id = :req GROUP BY i.request_id"""),
                     {"req": request_id}).mappings()
    return {r["request_id"]: {k: int(r[k]) for k in ("total", "open", "done", "overdue")} for r in rows}


def _summary(r, n):
    n = n or {"total": 0, "open": 0, "done": 0, "overdue": 0}
    counted = n["total"]
    return {"id": str(r["id"]), "title": r["title"], "result": r["result"], "due_on": r["due_on"].isoformat(),
            "status": r["status"], "stage": stage(r["status"], n["open"], n["total"]), "rounds": r["rounds"],
            "decision_note": r["decision_note"], "created_at": r["created_at"].isoformat(),
            "decided_at": r["decided_at"].isoformat() if r["decided_at"] else None,
            "items": n["total"], "items_open": n["open"], "items_done": n["done"], "items_overdue": n["overdue"],
            "percent": n["done"] * 100 // counted if counted else None}


COLUMNS = "id, title, result, due_on, status, rounds, decision_note, created_at, decided_at"


def review_waiting(c, limit=5):
    """Open requests whose Việc are all closed: waiting for the owner's decision (CEO Command Center)."""
    rows = c.execute(text(f"""SELECT {COLUMNS} FROM owner_requests r WHERE r.status = 'open'
        AND EXISTS (SELECT 1 FROM request_items i WHERE i.organization_id = r.organization_id AND i.request_id = r.id)
        AND NOT EXISTS (SELECT 1 FROM request_items i JOIN cases k ON k.organization_id = i.organization_id
          AND k.id = i.case_id WHERE i.organization_id = r.organization_id AND i.request_id = r.id AND k.status = 'open')
      ORDER BY r.due_on, r.id LIMIT :limit"""), {"limit": limit}).mappings().all()
    total = c.scalar(text("""SELECT count(*) FROM owner_requests r WHERE r.status = 'open'
        AND EXISTS (SELECT 1 FROM request_items i WHERE i.organization_id = r.organization_id AND i.request_id = r.id)
        AND NOT EXISTS (SELECT 1 FROM request_items i JOIN cases k ON k.organization_id = i.organization_id
          AND k.id = i.case_id WHERE i.organization_id = r.organization_id AND i.request_id = r.id AND k.status = 'open')"""))
    return int(total), [{"id": str(r["id"]), "title": r["title"], "due_on": r["due_on"].isoformat()} for r in rows]


@router.get("")
@access("admin")
def list_requests(request: Request):
    with _tx(request.state.session["organization_id"]) as c:
        rows = c.execute(text(f"""SELECT {COLUMNS} FROM owner_requests
          ORDER BY (status = 'open') DESC, due_on, created_at DESC, id LIMIT :limit"""), {"limit": MAX_LIST}).mappings().all()
        counts = _counts(c)
        brief_app = _brief_app(c) is not None
    out = [_summary(r, counts.get(r["id"])) for r in rows]
    order = {"review": 0, "running": 1, "accepted": 2, "cancelled": 3}
    out.sort(key=lambda r: (order[r["stage"]], r["due_on"]))
    departments = [{"key": k, "name": v} for k, v in processes.DEPARTMENT_NAMES.items()]
    return {"requests": out, "departments": departments, "max_items": MAX_ITEMS, "brief_app": brief_app}


@router.post("", status_code=201)
@access("admin")
def create_request(data: RequestCreate, request: Request):
    s = request.state.session
    org = s["organization_id"]
    title, h1 = _clean(data.title)
    result, h2 = support.mask(data.result)
    if not title:
        raise HTTPException(422, "title")
    request_id = request_plan.new_request_id()
    with biz_metrics.snapshot_transaction(_engine(), TenantContext(org)) as c:
        tz = biz_metrics._timezone(c)
    today = datetime.now(ZoneInfo(tz)).date()
    _check_due(data.due_on, today)
    with _tx(org) as c:
        c.execute(text("""INSERT INTO owner_requests(id, organization_id, title, result, due_on, created_by)
          VALUES (:id, :org, :title, :result, :due, :by)"""),
                  {"id": request_id, "org": org, "title": title[:200], "result": result, "due": data.due_on,
                   "by": s["user_id"]})
        ids, h3, briefs = _add_items(c, org, request_id, 1, data.items, _due_at(data.due_on, tz), s["user_id"],
                                     title[:200])
        plan_task = _start_plan(c, org, request_id, s["user_id"]) if data.ceo_plan else None
        audit.record(c, org, "request.create", actor_id=s["user_id"], target_type="owner_request", target_id=request_id,
                     metadata={"items": len(ids), "departments": sorted({i.department for i in data.items}),
                               "due_on": data.due_on.isoformat(), "ceo_plan": data.ceo_plan, "briefs": len(briefs)})
    return {"id": str(request_id), "cases": ids, "briefs": briefs, "plan_task": plan_task,
            "masked_values": h1 + h2 + h3}


def _load(c, request_id, lock=False):
    row = c.execute(text(f"SELECT {COLUMNS}, created_by FROM owner_requests WHERE id=:id"
                         + (" FOR UPDATE" if lock else "")), {"id": request_id}).mappings().first()
    if row is None:
        raise HTTPException(404, "not_found")
    return row


@router.get("/{request_id}")
@access("admin")
def get_request(request_id: UUID, request: Request):
    with _tx(request.state.session["organization_id"]) as c:
        row = _load(c, request_id)
        n = _counts(c, request_id).get(request_id)
        items = c.execute(text(f"""SELECT i.round, {cases_api.CASE_COLUMNS} FROM request_items i
          JOIN cases c ON c.organization_id = i.organization_id AND c.id = i.case_id
          WHERE i.request_id = :id ORDER BY i.round, c.created_at, c.id"""), {"id": request_id}).mappings().all()
        plan = request_plan.latest(c, request_id)
        brief_app = _brief_app(c) is not None
    departments = [{"key": k, "name": v} for k, v in processes.DEPARTMENT_NAMES.items()]
    return {"request": _summary(row, n), "cases": [cases_api._case(r) | {"round": r["round"]} for r in items],
            "departments": departments, "max_items": MAX_ITEMS, "plan": plan, "brief_app": brief_app}


@router.post("/{request_id}/plan", status_code=201)
@access("admin")
def ask_plan(request_id: UUID, request: Request):
    """Ask the CEO agent (again) to propose the split, e.g. for the next round (ONE-189)."""
    s = request.state.session
    org = s["organization_id"]
    with _tx(org) as c:
        row = _load(c, request_id, lock=True)
        if row["status"] != "open":
            raise HTTPException(409, "closed")
        task_id = _start_plan(c, org, request_id, s["user_id"])
        audit.record(c, org, "request.plan", actor_id=s["user_id"], target_type="owner_request", target_id=request_id,
                     metadata={"task_id": task_id})
    return {"id": str(request_id), "plan_task": task_id}


def _tz(org):
    with biz_metrics.snapshot_transaction(_engine(), TenantContext(org)) as c:
        return biz_metrics._timezone(c)


@router.post("/{request_id}/items")
@access("admin")
def add_items(request_id: UUID, data: ItemsAdd, request: Request):
    s = request.state.session
    org = s["organization_id"]
    tz = _tz(org)
    with _tx(org) as c:
        row = _load(c, request_id, lock=True)
        if row["status"] != "open":
            raise HTTPException(409, "closed")
        total = _counts(c, request_id).get(request_id, {"total": 0})["total"]
        if total + len(data.items) > MAX_ITEMS * MAX_ROUNDS:
            raise HTTPException(409, "too_many")
        ids, hits, briefs = _add_items(c, org, request_id, row["rounds"], data.items, _due_at(row["due_on"], tz),
                                       s["user_id"], row["title"])
        audit.record(c, org, "request.items", actor_id=s["user_id"], target_type="owner_request", target_id=request_id,
                     metadata={"items": len(ids), "briefs": len(briefs)})
    return {"id": str(request_id), "cases": ids, "briefs": briefs, "masked_values": hits}


@router.post("/{request_id}/decide")
@access("admin")
def decide(request_id: UUID, data: Decide, request: Request):
    s = request.state.session
    org = s["organization_id"]
    note, hits = support.mask(data.note)
    tz = _tz(org)
    with _tx(org) as c:
        row = _load(c, request_id, lock=True)
        if row["status"] != "open":
            raise HTTPException(409, "closed")
        n = _counts(c, request_id).get(request_id, {"total": 0, "open": 0})
        if data.verdict == "accept":
            if data.items:
                raise HTTPException(422, "items")
            if n["open"] or not n["total"]:
                raise HTTPException(409, "items_open")
            if not n["done"]:  # every Việc was cancelled: nothing to accept (review #391 L1); redo or cancel
                raise HTTPException(409, "nothing_done")
            c.execute(text("""UPDATE owner_requests SET status='accepted', decision_note=:note, decided_by=:by,
                decided_at=now(), updated_at=now(), version=version+1 WHERE id=:id"""),
                      {"note": note, "by": s["user_id"], "id": request_id})
            created = []
        elif data.verdict == "redo":
            if not data.items:
                raise HTTPException(422, "items")
            if row["rounds"] >= MAX_ROUNDS:
                raise HTTPException(409, "too_many")
            if not note.strip():
                raise HTTPException(422, "note")
            rnd = row["rounds"] + 1
            c.execute(text("""UPDATE owner_requests SET rounds=:r, decision_note=:note, updated_at=now(),
                version=version+1 WHERE id=:id"""), {"r": rnd, "note": note, "id": request_id})
            created, h, _briefs = _add_items(c, org, request_id, rnd, data.items, _due_at(row["due_on"], tz),
                                             s["user_id"], row["title"])
            hits += h
        else:
            if data.items:
                raise HTTPException(422, "items")
            open_cases = c.execute(text("""SELECT k.* FROM request_items i JOIN cases k
                ON k.organization_id = i.organization_id AND k.id = i.case_id
              WHERE i.request_id = :id AND k.status = 'open' ORDER BY k.id FOR UPDATE OF k"""),
                                   {"id": request_id}).mappings().all()
            for case_row in open_cases:
                cases.cancel(c, org, case_row, actor_id=s["user_id"], note="Yêu cầu đã hủy.")
            c.execute(text("""UPDATE owner_requests SET status='cancelled', decision_note=:note, decided_by=:by,
                decided_at=now(), updated_at=now(), version=version+1 WHERE id=:id"""),
                      {"note": note, "by": s["user_id"], "id": request_id})
            created = []
        audit.record(c, org, f"request.{data.verdict}", actor_id=s["user_id"], target_type="owner_request",
                     target_id=request_id, metadata={"items": len(created), "note_chars": len(note)})
    return {"id": str(request_id), "verdict": data.verdict, "cases": created, "masked_values": hits}

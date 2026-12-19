"""The owner's requests to departments (ONE-186, CC2, DATA-CONTRACT §120).

The owner (or an admin) states what he wants, the expected result and a deadline, and splits it into Việc for the
departments: each item is one case of the "Việc giao tay" process (the department does it, the person who asked
accepts it), given to the least loaded staff of that department when nobody is named. The request's progress is the
share of its Việc done. When none is open any more the request waits for the owner's decision:
- accept: the request is closed as done (at least one of its Việc done, none open);
- redo: one more round, with at least one new Việc and a note on what is missing;
- cancel: the request and its open Việc are cancelled.
Decided requests are final (trigger). Nothing is sent outside and no model is called. Admin+ (titles may name
customers); titles and texts are masked like case notes.
"""
from datetime import date, datetime, time, timedelta
from typing import Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import audit
import biz_metrics
import cases
import cases_api
import processes
import support
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

router = APIRouter(prefix="/org/requests")
MAX_ITEMS = 10
MAX_ROUNDS = 20
MAX_AHEAD = timedelta(days=366)
DUE_HOUR = time(17, 0)  # an item's deadline: the request's day, end of office hours, business time zone
MAX_LIST = 100
STAGES = ("running", "review", "accepted", "cancelled")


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


class RequestCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)
    result: str = Field(default="", max_length=2000)
    due_on: date
    items: list[Item] = Field(min_length=1, max_length=MAX_ITEMS)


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


def _add_items(c, org, request_id, rnd, items, due_at, user_id):
    """One manual case per item, linked to the request. Returns (case ids, masked values)."""
    ids, hits = [], 0
    for item in items:
        title, h = _clean(item.title)
        hits += h
        if not title:
            raise HTTPException(422, "title")
        atype, aid = (item.assignee.type, item.assignee.id) if item.assignee else (None, None)
        if aid is None:
            aid = cases.suggest_assignee(c, org, item.department)
            atype = "user" if aid else None
        try:
            case_id, _ = cases.open_case(c, org, processes.get("manual"), title=title[:200], department=item.department,
                                         assignee_type=atype, assignee_id=aid, due_at=due_at, created_by=user_id,
                                         note="Việc của một yêu cầu giao phòng ban.")
        except cases.CaseError as error:
            cases_api._refuse(error)
        c.execute(text("""INSERT INTO request_items(id, organization_id, request_id, case_id, round)
          VALUES (:id, :org, :req, :case, :round)"""), {"id": uuid4(), "org": org, "req": request_id, "case": case_id,
                                                       "round": rnd})
        ids.append(str(case_id))
    return ids, hits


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
    out = [_summary(r, counts.get(r["id"])) for r in rows]
    order = {"review": 0, "running": 1, "accepted": 2, "cancelled": 3}
    out.sort(key=lambda r: (order[r["stage"]], r["due_on"]))
    departments = [{"key": k, "name": v} for k, v in processes.DEPARTMENT_NAMES.items()]
    return {"requests": out, "departments": departments, "max_items": MAX_ITEMS}


@router.post("", status_code=201)
@access("admin")
def create_request(data: RequestCreate, request: Request):
    s = request.state.session
    org = s["organization_id"]
    title, h1 = _clean(data.title)
    result, h2 = support.mask(data.result)
    if not title:
        raise HTTPException(422, "title")
    request_id = uuid4()
    with biz_metrics.snapshot_transaction(_engine(), TenantContext(org)) as c:
        tz = biz_metrics._timezone(c)
    today = datetime.now(ZoneInfo(tz)).date()
    _check_due(data.due_on, today)
    with _tx(org) as c:
        c.execute(text("""INSERT INTO owner_requests(id, organization_id, title, result, due_on, created_by)
          VALUES (:id, :org, :title, :result, :due, :by)"""),
                  {"id": request_id, "org": org, "title": title[:200], "result": result, "due": data.due_on,
                   "by": s["user_id"]})
        ids, h3 = _add_items(c, org, request_id, 1, data.items, _due_at(data.due_on, tz), s["user_id"])
        audit.record(c, org, "request.create", actor_id=s["user_id"], target_type="owner_request", target_id=request_id,
                     metadata={"items": len(ids), "departments": sorted({i.department for i in data.items}),
                               "due_on": data.due_on.isoformat()})
    return {"id": str(request_id), "cases": ids, "masked_values": h1 + h2 + h3}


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
    departments = [{"key": k, "name": v} for k, v in processes.DEPARTMENT_NAMES.items()]
    return {"request": _summary(row, n), "cases": [cases_api._case(r) | {"round": r["round"]} for r in items],
            "departments": departments, "max_items": MAX_ITEMS}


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
        ids, hits = _add_items(c, org, request_id, row["rounds"], data.items, _due_at(row["due_on"], tz), s["user_id"])
        audit.record(c, org, "request.items", actor_id=s["user_id"], target_type="owner_request", target_id=request_id,
                     metadata={"items": len(ids)})
    return {"id": str(request_id), "cases": ids, "masked_values": hits}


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
            created, h = _add_items(c, org, request_id, rnd, data.items, _due_at(row["due_on"], tz), s["user_id"])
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

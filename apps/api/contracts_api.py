"""Contracts over HTTP (ONE-096; DATA-CONTRACT §77).

Admin+ only: contracts name customers and amounts. Admins enter a contract and its schedule, tick items done,
close or cancel a contract. Audit metadata holds ids, kinds, counts and amounts only (no names, no notes).
"""
from datetime import date
from typing import Literal
from uuid import UUID, uuid4

import audit
import biz_metrics
import cases_api
import contracts
import kpis
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import text

router = APIRouter(prefix="/org/contracts")
MAX_MINOR = 1_000_000_000_000_000


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal[contracts.ITEM_KINDS]
    title: str = Field(min_length=1, max_length=200)
    due_on: date
    amount_minor: int = Field(default=0, ge=0, le=MAX_MINOR)


class Schedule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    every_months: int = Field(ge=1, le=12)
    count: int = Field(ge=1, le=contracts.MAX_PERIODS)


class ContractCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal[tuple(contracts.KINDS)]
    title: str = Field(min_length=1, max_length=200)
    code: str = Field(default="", max_length=50)
    customer_code: str = Field(default="", max_length=100)
    customer_name: str = Field(default="", max_length=200)
    value_minor: int = Field(ge=0, le=MAX_MINOR)
    signed_on: date | None = None
    starts_on: date
    ends_on: date | None = None
    note: str = Field(default="", max_length=1000)
    items: list[Item] = Field(default_factory=list, max_length=contracts.MAX_ITEMS)
    schedule: Schedule | None = None

    @model_validator(mode="after")
    def check(self):
        if not self.title.strip():
            raise ValueError("title")
        if self.ends_on is not None and self.ends_on < self.starts_on:
            raise ValueError("ends_on")
        if self.schedule is not None and self.kind not in ("service", "rental"):
            raise ValueError("schedule only for service and rental")
        if not (date(2000, 1, 1) <= self.starts_on <= date(2100, 12, 31)):
            raise ValueError("starts_on")
        return self


class ContractChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal[contracts.STATUSES] | None = None
    note: str | None = Field(default=None, max_length=1000)
    ends_on: date | None = None


class ItemDone(BaseModel):
    model_config = ConfigDict(extra="forbid")
    done: bool


def _today(c):
    return kpis.today_in(biz_metrics._timezone(c))


@router.get("")
@access("admin")
def list_all(request: Request, status: str = "active"):
    if status not in (*contracts.STATUSES, "all"):
        raise HTTPException(422, "Invalid status")
    with cases_api._tx(request.state.session["organization_id"]) as c:
        return contracts.list_contracts(c, status, _today(c))


def _insert_items(c, org, contract_id, items):
    for i in items:
        c.execute(text("""INSERT INTO contract_items(id, organization_id, contract_id, kind, title, due_on, amount_minor)
          VALUES (:id, :org, :cid, :kind, :title, :due, :amount)"""),
                  {"id": uuid4(), "org": org, "cid": contract_id, "kind": i["kind"], "title": i["title"].strip()[:200],
                   "due": i["due_on"], "amount": i["amount_minor"]})


@router.post("", status_code=201)
@access("admin")
def create(data: ContractCreate, request: Request):
    s = request.state.session
    org = s["organization_id"]
    items = [i.model_dump() for i in data.items]
    if data.schedule is not None:
        items += contracts.schedule(data.kind, data.value_minor, data.starts_on, data.schedule.every_months,
                                    data.schedule.count)
    if len(items) > contracts.MAX_ITEMS:
        raise HTTPException(422, "Too many items")
    cid = uuid4()
    with cases_api._tx(org) as c:
        customer = None
        code = data.customer_code.strip()
        if code:
            customer = c.execute(text(f"""SELECT id, display_name FROM biz_customers bc
              WHERE bc.code = :code AND {biz_metrics._LIVE.format(t="bc")} ORDER BY bc.synced_at DESC, bc.id
              LIMIT 1"""), {"code": code}).mappings().first()
            if customer is None:
                raise HTTPException(422, "Unknown customer code")
        name = data.customer_name.strip() or (customer["display_name"] if customer else "")
        c.execute(text("""INSERT INTO contracts(id, organization_id, kind, code, title, customer_id, customer_name,
            value_minor, signed_on, starts_on, ends_on, note, created_by)
          VALUES (:id, :org, :kind, :code, :title, :cust, :name, :value, :signed, :starts, :ends, :note, :by)"""),
                  {"id": cid, "org": org, "kind": data.kind, "code": data.code.strip(), "title": data.title.strip(),
                   "cust": customer["id"] if customer else None, "name": name[:200], "value": data.value_minor,
                   "signed": data.signed_on, "starts": data.starts_on, "ends": data.ends_on, "note": data.note.strip(),
                   "by": s["user_id"]})
        _insert_items(c, org, cid, items)
        audit.record(c, org, "contract.create", actor_id=s["user_id"], target_type="contract", target_id=cid,
                     request=request, metadata={"kind": data.kind, "value_minor": data.value_minor, "items": len(items),
                                                "linked_customer": customer is not None})
    return {"id": str(cid), "items": len(items)}


def _locked(c, contract_id):
    row = c.execute(text("SELECT * FROM contracts WHERE id = :id FOR UPDATE"), {"id": contract_id}).mappings().first()
    if row is None:
        raise HTTPException(404, "Not found")
    return row


@router.post("/{contract_id}")
@access("admin")
def change(contract_id: UUID, data: ContractChange, request: Request):
    fields = data.model_dump(exclude_unset=True)
    if not fields:
        raise HTTPException(422, "Nothing to change")
    s = request.state.session
    with cases_api._tx(s["organization_id"]) as c:
        row = _locked(c, contract_id)
        ends = fields.get("ends_on", row["ends_on"])
        if ends is not None and ends < row["starts_on"]:
            raise HTTPException(422, "Invalid end date")
        c.execute(text("""UPDATE contracts SET status = :status, note = :note, ends_on = :ends, updated_by = :by,
            updated_at = now(), version = version + 1 WHERE id = :id"""),
                  {"id": contract_id, "status": fields.get("status") or row["status"],
                   "note": (fields["note"].strip() if fields.get("note") is not None else row["note"]),
                   "ends": ends, "by": s["user_id"]})
        audit.record(c, s["organization_id"], "contract.change", actor_id=s["user_id"], target_type="contract",
                     target_id=contract_id, request=request,
                     metadata={"from": row["status"], "to": fields.get("status") or row["status"],
                               "fields": sorted(fields)})
    return {"id": str(contract_id), "status": fields.get("status") or row["status"]}


@router.post("/{contract_id}/items", status_code=201)
@access("admin")
def add_item(contract_id: UUID, data: Item, request: Request):
    s = request.state.session
    with cases_api._tx(s["organization_id"]) as c:
        if _locked(c, contract_id)["status"] != "active":
            raise HTTPException(409, "Contract closed")
        if c.scalar(text("SELECT count(*) FROM contract_items WHERE contract_id = :id"), {"id": contract_id}) >= contracts.MAX_ITEMS:
            raise HTTPException(422, "Too many items")
        _insert_items(c, s["organization_id"], contract_id, [data.model_dump()])
        audit.record(c, s["organization_id"], "contract.item_add", actor_id=s["user_id"], target_type="contract",
                     target_id=contract_id, request=request, metadata={"kind": data.kind, "amount_minor": data.amount_minor})
    return {"id": str(contract_id)}


@router.post("/{contract_id}/items/{item_id}/done")
@access("admin")
def item_done(contract_id: UUID, item_id: UUID, data: ItemDone, request: Request):
    s = request.state.session
    with cases_api._tx(s["organization_id"]) as c:
        if _locked(c, contract_id)["status"] != "active":  # review #216 I2: a closed contract stays as it was
            raise HTTPException(409, "Contract closed")
        item = c.execute(text("SELECT * FROM contract_items WHERE id = :id AND contract_id = :cid FOR UPDATE"),
                         {"id": item_id, "cid": contract_id}).mappings().first()
        if item is None:
            raise HTTPException(404, "Not found")
        if bool(item["done_on"]) != data.done:
            c.execute(text("""UPDATE contract_items SET done_on = :on, done_by = :by, updated_at = now(),
                version = version + 1 WHERE id = :id"""),
                      {"id": item_id, "on": _today(c) if data.done else None, "by": s["user_id"] if data.done else None})
            audit.record(c, s["organization_id"], "contract.item_done" if data.done else "contract.item_undone",
                         actor_id=s["user_id"], target_type="contract", target_id=contract_id, request=request,
                         metadata={"item_id": str(item_id), "kind": item["kind"], "amount_minor": item["amount_minor"]})
    return {"id": str(item_id), "done": data.done}

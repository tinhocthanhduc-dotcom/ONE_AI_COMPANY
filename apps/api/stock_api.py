"""The shop's stock book over HTTP (ONE-170; DATA-CONTRACT §113).

Admin+ only. GET /org/stock: stock on hand per SKU with the alerts sắp hết / bán chậm / hết hàng, computed by code
(stock.py). POST /org/stock/moves: one batch of a count (kiểm kho), goods received (nhập hàng) or adjustments, up to
500 lines (pasted from Excel on the web). Rows are append-only; a mistake is fixed by a new count or adjustment.
Audit metadata holds the kind, the number of lines and the total quantity only (no SKUs, names or notes).
"""
from datetime import date
from decimal import Decimal
from typing import Literal
from uuid import uuid4

import audit
import biz_metrics
import cases_api
import kpis
import stock
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import text

router = APIRouter(prefix="/org/stock")


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


class Line(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sku: str = Field(min_length=1, max_length=100)
    name: str = Field(default="", max_length=300)
    quantity: Decimal = Field(ge=-1_000_000_000, le=1_000_000_000, max_digits=13, decimal_places=3)
    unit_cost_minor: int | None = Field(default=None, ge=0, le=1_000_000_000_000)

    @field_validator("sku", "name")
    @classmethod
    def strip(cls, value):
        return " ".join(value.split())


class Batch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal[stock.KINDS]
    moved_on: date
    note: str = Field(default="", max_length=300)
    lines: list[Line] = Field(min_length=1, max_length=stock.MAX_LINES)

    @model_validator(mode="after")
    def check(self):
        if not (date(2000, 1, 1) <= self.moved_on <= date(2100, 12, 31)):
            raise ValueError("moved_on")
        seen = set()
        for line in self.lines:
            if not line.sku:
                raise ValueError("sku")
            if line.sku in seen:
                raise ValueError("duplicate sku")
            seen.add(line.sku)
            if self.kind == "count" and line.quantity < 0:
                raise ValueError("count is never negative")
            if self.kind == "receive" and line.quantity <= 0:
                raise ValueError("received quantity must be positive")
            if self.kind == "adjust" and (line.quantity == 0 or line.unit_cost_minor is not None):
                raise ValueError("adjustment is a non-zero quantity without cost")
        return self


@router.get("")
@access("admin")
def get_stock(request: Request):
    with cases_api._tx(request.state.session["organization_id"]) as c:
        today = kpis.today_in(biz_metrics._timezone(c))
        body = stock.report(c, today)
        body["recent"] = stock.recent_moves(c)
        return body


@router.post("/moves", status_code=201)
@access("admin")
def add_moves(data: Batch, request: Request):
    s = request.state.session
    org = s["organization_id"]
    with cases_api._tx(org) as c:
        today = kpis.today_in(biz_metrics._timezone(c))
        if data.moved_on > today:
            raise HTTPException(422, "Date in the future")
        batch = uuid4()
        for line in data.lines:
            c.execute(text("""INSERT INTO stock_moves(id, organization_id, kind, sku, name, quantity, unit_cost_minor,
                moved_on, note, batch_id, created_by)
              VALUES (:id, :org, :kind, :sku, :name, :qty, :cost, :on, :note, :batch, :by)"""),
                      {"id": uuid4(), "org": org, "kind": data.kind, "sku": line.sku, "name": line.name,
                       "qty": line.quantity, "cost": line.unit_cost_minor, "on": data.moved_on,
                       "note": data.note.strip(), "batch": batch, "by": s["user_id"]})
        audit.record(c, org, "stock.moves", actor_id=s["user_id"], target_type="stock_batch", target_id=batch,
                     request=request, metadata={"kind": data.kind, "lines": len(data.lines),
                                                "quantity": float(sum(line.quantity for line in data.lines))})
    return {"batch_id": str(batch), "lines": len(data.lines)}

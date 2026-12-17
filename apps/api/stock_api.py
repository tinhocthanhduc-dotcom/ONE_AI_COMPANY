"""The shop's stock book over HTTP (ONE-170; DATA-CONTRACT §113).

Admin+ only. GET /org/stock: stock on hand per SKU with the alerts sắp hết / bán chậm / hết hàng, computed by code
(stock.py). POST /org/stock/moves: one batch of a count (kiểm kho), goods received (nhập hàng) or adjustments, up to
500 lines (pasted from Excel on the web). Rows are append-only; a mistake is fixed by a new count or adjustment.
Audit metadata holds the kind, the number of lines and the total quantity only (no SKUs, names or notes).
POST /org/stock/items (ONE-180): one SKU edited on the stock list. A new stock-on-hand or cost writes a count dated
today (the book stays append-only); a cost alone is a count of the current stock with the new cost. Name and selling
price are the SKU's settings (stock_items). Audit stock.item holds which fields changed, never their values.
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


class ItemEdit(BaseModel):
    """Only the fields that are sent change; sale_price_minor null clears the price."""
    model_config = ConfigDict(extra="forbid")
    sku: str = Field(min_length=1, max_length=100)
    name: str | None = Field(default=None, max_length=300)
    on_hand: Decimal | None = Field(default=None, ge=0, le=1_000_000_000, max_digits=13, decimal_places=3)
    unit_cost_minor: int | None = Field(default=None, ge=0, le=1_000_000_000_000)
    sale_price_minor: int | None = Field(default=None, ge=0, le=1_000_000_000_000)

    @field_validator("sku", "name")
    @classmethod
    def strip(cls, value):
        return value if value is None else " ".join(value.split())

    @model_validator(mode="after")
    def check(self):
        if not self.sku:
            raise ValueError("sku")
        if not (self.model_fields_set - {"sku"}):
            raise ValueError("nothing to change")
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


@router.post("/items")
@access("admin")
def edit_item(data: ItemEdit, request: Request):
    s = request.state.session
    org = s["organization_id"]
    sent = data.model_fields_set
    changed = []
    with cases_api._tx(org) as c:
        c.execute(text("SELECT pg_advisory_xact_lock(hashtext('stock:' || :org || ':' || :sku))"),
                  {"org": str(org), "sku": data.sku})
        today = kpis.today_in(biz_metrics._timezone(c))
        now = stock.one(c, data.sku, today)
        qty = data.on_hand if "on_hand" in sent and data.on_hand is not None else None
        cost = data.unit_cost_minor if "unit_cost_minor" in sent and data.unit_cost_minor is not None else None
        new_qty = qty is not None and Decimal(str(now["on_hand"])) != qty
        new_cost = cost is not None and now["unit_cost_minor"] != cost
        if new_cost and not new_qty and qty is None:
            if Decimal(str(now["on_hand"])) < 0:
                raise HTTPException(422, "Stock on hand is negative: set the stock on hand with the cost")
            qty = Decimal(str(now["on_hand"]))
        if new_qty or new_cost:
            c.execute(text("""INSERT INTO stock_moves(id, organization_id, kind, sku, name, quantity, unit_cost_minor,
                moved_on, note, batch_id, created_by)
              VALUES (:id, :org, 'count', :sku, '', :qty, :cost, :on, :note, :batch, :by)"""),
                      {"id": uuid4(), "org": org, "sku": data.sku, "qty": qty, "cost": cost if new_cost else None,
                       "on": today, "note": "Sửa trên danh sách", "batch": uuid4(), "by": s["user_id"]})
            changed += (["on_hand"] if new_qty else []) + (["unit_cost"] if new_cost else [])
        settings = {k: getattr(data, k) for k in ("name", "sale_price_minor") if k in sent}
        if "name" in settings and settings["name"] is None:
            settings.pop("name")
        if settings:
            c.execute(text("""INSERT INTO stock_items(organization_id, sku, name, sale_price_minor, updated_by)
              VALUES (:org, :sku, coalesce(:name, ''), :price, :by)
              ON CONFLICT (organization_id, sku) DO UPDATE SET
                name = CASE WHEN :set_name THEN EXCLUDED.name ELSE stock_items.name END,
                sale_price_minor = CASE WHEN :set_price THEN EXCLUDED.sale_price_minor ELSE stock_items.sale_price_minor END,
                updated_by = EXCLUDED.updated_by, updated_at = now()"""),
                      {"org": org, "sku": data.sku, "name": settings.get("name"),
                       "price": settings.get("sale_price_minor"), "by": s["user_id"],
                       "set_name": "name" in settings, "set_price": "sale_price_minor" in settings})
            changed += [{"name": "name", "sale_price_minor": "sale_price"}[k] for k in settings]
        if changed:
            audit.record(c, org, "stock.item", actor_id=s["user_id"], target_type="stock_item", target_id=None,
                         request=request, metadata={"fields": changed})
        return {"changed": changed, "item": stock.one(c, data.sku, today)}

"""Recurring ink plans over HTTP (ONE-087, ADR-0007 C07; DATA-CONTRACT §72).

Admin+ only: plans name customers and products. ONE suggests a plan from the order history; the owner (or an
admin) confirms it once, sets the cycle, pauses or dismisses it. Audit metadata holds ids and the change only.
"""
from typing import Literal
from uuid import UUID

import audit
import cases_api
import recurring_p5
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

router = APIRouter(prefix="/org/recurring-plans")
STATUSES = ("suggested", "active", "paused", "dismissed")
MAX_LIST = 500


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


class PlanChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["active", "paused", "dismissed"] | None = None
    cycle_days: int | None = Field(default=None, ge=3, le=365)


@router.get("")
@access("admin")
def list_plans(request: Request, status: str = "open"):
    if status not in (*STATUSES, "open", "all"):
        raise HTTPException(422, "Invalid status")
    where = {"open": "r.status <> 'dismissed'", "all": "TRUE"}.get(status, "r.status = :status")
    with cases_api._tx(request.state.session["organization_id"]) as c:
        counts = dict(c.execute(text("SELECT status, count(*) FROM recurring_plans GROUP BY status")).all())
        rows = c.execute(text(f"""SELECT r.id, r.status, r.basis, r.cycle_days, r.quantity, r.last_order_on, r.next_due,
            r.orders_seen, r.spread_pct, c.display_name AS customer, p.code AS product_code, p.name AS product,
            EXISTS (SELECT 1 FROM cases k WHERE k.process_key = :proc AND k.subject_type = :s
              AND k.subject_ref = r.id::text AND k.status = 'open') AS open_case
          FROM recurring_plans r
          LEFT JOIN biz_customers c ON c.id = r.customer_id
          LEFT JOIN biz_products p ON p.id = r.product_id
          WHERE {where}
          ORDER BY (r.status = 'suggested') DESC, r.next_due, r.id LIMIT :limit"""),
                         {"status": status, "proc": recurring_p5.PROCESS_KEY, "s": recurring_p5.SUBJECT,
                          "limit": MAX_LIST}).mappings().all()
    plans = []
    for r in rows:
        item = dict(r) | {"id": str(r["id"]), "quantity": float(r["quantity"])}
        item["customer"] = recurring_p5.sales_agent._display(r["customer"] or "", 80)
        item["product"] = recurring_p5.sales_agent._display(r["product"] or "", 80)
        plans.append(item)
    return {"status": status, "counts": {k: int(counts.get(k, 0)) for k in STATUSES}, "plans": plans,
            "lead_days": recurring_p5.LEAD_DAYS}


@router.post("/infer")
@access("admin")
def infer_now(request: Request):
    s = request.state.session
    with cases_api._tx(s["organization_id"]) as c:
        today = recurring_p5.local_today(c)
        new, refreshed = recurring_p5.infer(c, s["organization_id"], today)
        audit.record(c, s["organization_id"], "recurring.infer", actor_id=s["user_id"], target_type="organization",
                     target_id=s["organization_id"], metadata={"new": new, "refreshed": refreshed})
    return {"suggested": new, "refreshed": refreshed}


@router.post("/{plan_id}")
@access("admin")
def change_plan(plan_id: UUID, data: PlanChange, request: Request):
    if data.status is None and data.cycle_days is None:
        raise HTTPException(422, "Nothing to change")
    s = request.state.session
    with cases_api._tx(s["organization_id"]) as c:
        row = c.execute(text("SELECT * FROM recurring_plans WHERE id=:id FOR UPDATE"), {"id": plan_id}).mappings().first()
        if row is None:
            raise HTTPException(404, "Not found")
        recurring_p5.update_plan(c, row, status=data.status, cycle_days=data.cycle_days, user_id=s["user_id"])
        audit.record(c, s["organization_id"], "recurring.change", actor_id=s["user_id"], target_type="recurring_plan",
                     target_id=plan_id, metadata={"from": row["status"], "to": data.status or row["status"],
                                                  "cycle_days": data.cycle_days})
    return {"id": str(plan_id), "status": data.status or row["status"]}

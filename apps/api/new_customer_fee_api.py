"""HTTP routes of the monthly new-customer approval of every organization (ONE-104, DATA-CONTRACT §83).

- GET /org/new-customer-reviews?month=YYYY-MM: admin+ sees the new customers ONE counted in a closed month (default:
  last month) and the approval if there is one.
- POST /org/new-customer-reviews: the owner approves the month once, optionally leaving some out with a note. ONE's
  fee is computed from the approved number. Audit holds counts only. Not approved within 7 days of the approval case:
  ONE approves the whole list (new_customer_fee.AUTO_APPROVE_DAYS).
"""
import re
from datetime import date
from uuid import UUID

import ledger
import new_customer_fee
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from tenant import TenantContext, tenant_transaction

router = APIRouter()


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _tx(org):
    import main  # imported late: main includes this router
    return tenant_transaction(main.engine(), TenantContext(org))


def _month(value, today):
    if value is None:
        return new_customer_fee.previous_month(today)
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", value):
        raise HTTPException(422, "month")
    month = date(int(value[:4]), int(value[5:]), 1)
    months_back = (today.year - month.year) * 12 + today.month - month.month
    if not 1 <= months_back <= 24:
        raise HTTPException(422, "month")
    return month


class Approve(BaseModel):
    model_config = ConfigDict(extra="forbid")
    month: str = Field(min_length=7, max_length=7)
    excluded_ids: list[UUID] = Field(default_factory=list, max_length=new_customer_fee.MAX_LIST)
    note: str = Field(default="", max_length=300)


def _out(month, today, rows, review):
    excluded = {str(i) for i in (review or {}).get("excluded_ids") or []}
    return {
        "month": month.isoformat()[:7], "ready": new_customer_fee.ready(month, today),
        "fee_each_minor": new_customer_fee.FEE_MINOR,
        "customers": [{"id": str(r["id"]), "name": r["name"], "source": r["source"],
                       "first_order_at": r["first_order_at"], "first_order_minor": r["first_order_minor"],
                       "excluded": str(r["id"]) in excluded} for r in rows],
        "review": None if review is None else {
            "counted": review["counted"], "excluded": len(review["excluded_ids"]), "approved": review["approved"],
            "note": review["note"], "approved_at": review["approved_at"], "auto_approved": review["auto_approved"]},
    }


@router.get("/org/new-customer-reviews")
@access("admin")
def get_review(request: Request, month: str | None = None):
    today = ledger.today()
    period = _month(month, today)
    with _tx(request.state.session["organization_id"]) as c:
        try:
            rows = new_customer_fee.counted(c, period)
        except new_customer_fee.Invalid:
            raise HTTPException(422, "too many") from None
        return _out(period, today, rows, new_customer_fee.review(c, period))


@router.post("/org/new-customer-reviews", status_code=201)
@access("owner")
def approve(data: Approve, request: Request):
    s = request.state.session
    org, user = s["organization_id"], s["user_id"]
    today = ledger.today()
    period = _month(data.month, today)
    try:
        with _tx(org) as c:
            review = new_customer_fee.approve(c, org, user, period, data.excluded_ids, data.note, today)
            rows = new_customer_fee.counted(c, period)
            return _out(period, today, rows, review)
    except new_customer_fee.Invalid as error:
        code = 409 if str(error) == "already approved" else 422
        raise HTTPException(code, str(error)) from None
    except IntegrityError:
        raise HTTPException(409, "already approved") from None

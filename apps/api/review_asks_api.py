"""HTTP routes of review and referral asks after an order (ONE-101, DATA-CONTRACT §81).

- GET /org/review-asks: admin+ list, summary over 90 days and the review link.
- POST /org/review-asks/settings: admin+ sets the review link (Google Maps/Business, https).
- GET /org/my/review-asks: operator+ sees the asks whose open case is assigned to them, with the customer's phone when
  the customer came through an inquiry, and the review link.
- POST /org/review-asks/{id}/result: admin+, or the assignee: asked (reviewed yes/no, optional referral -> inquiry),
  declined, unreachable. Others get 404.
Audit holds ids, results and flags only. Nothing here sends anything.
"""
from typing import Literal
from uuid import UUID

import review_asks
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

router = APIRouter()
COLUMNS = """a.id, a.customer_code, a.customer_name, a.order_at, a.order_minor, a.first_order, a.inquiry_id, a.result,
  a.reviewed, a.result_note, a.result_at, a.referral_inquiry_id, a.created_at"""


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _main():
    import main  # imported late: main includes this router
    return main


def _tx(org):
    return tenant_transaction(_main().engine(), TenantContext(org))


class Referral(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    phone: str | None = Field(default=None, max_length=20)
    tax_code: str | None = Field(default=None, max_length=20)
    need: str = Field(default="", max_length=1000)


class Result(BaseModel):
    model_config = ConfigDict(extra="forbid")
    result: Literal[review_asks.STAFF_RESULTS]
    reviewed: bool = False
    note: str = Field(default="", max_length=300)
    referral: Referral | None = None


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    review_url: str = Field(default="", max_length=300)


def _row(r):
    out = dict(r)
    for k in ("id", "inquiry_id", "referral_inquiry_id", "case_id"):
        if out.get(k) is not None:
            out[k] = str(out[k])
    return out


@router.get("/org/review-asks")
@access("admin")
def list_asks(request: Request, result: str | None = None):
    if result is not None and result not in ("pending", *review_asks.STAFF_RESULTS, "not_needed"):
        raise HTTPException(422, "Invalid filter")
    with _tx(request.state.session["organization_id"]) as c:
        rows = c.execute(text(f"""SELECT {COLUMNS} FROM review_asks a
          WHERE (CAST(:r AS text) IS NULL OR a.result = :r) ORDER BY a.created_at DESC LIMIT :limit"""),
                         {"r": result, "limit": review_asks.MAX_LIST}).mappings().all()
        summary = review_asks.summary(c)
        url = review_asks.review_url(c)
    return {"summary": summary, "review_url": url, "per_day": review_asks.PER_DAY,
            "cool_down_days": review_asks.COOL_DOWN_DAYS, "asks": [_row(r) for r in rows]}


@router.post("/org/review-asks/settings")
@access("admin")
def put_settings(data: Settings, request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        try:
            url = review_asks.set_review_url(c, s["organization_id"], s["user_id"], data.review_url)
        except review_asks.Invalid as error:
            raise HTTPException(422, str(error)) from None
    return {"review_url": url}


@router.get("/org/my/review-asks")
@access("operator")
def my_asks(request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        rows = c.execute(text(f"""SELECT {COLUMNS}, k.id AS case_id, i.phone FROM cases k
          JOIN review_asks a ON a.id::text = k.subject_ref
          LEFT JOIN inquiries i ON i.id = a.inquiry_id
          WHERE k.process_key = :p AND k.subject_type = :s AND k.status = 'open'
            AND k.assignee_type = 'user' AND k.assignee_id = :me
          ORDER BY k.step_due_at LIMIT :limit"""),
                         {"p": review_asks.PROCESS_KEY, "s": review_asks.SUBJECT, "me": s["user_id"],
                          "limit": review_asks.MAX_LIST}).mappings().all()
        url = review_asks.review_url(c)
    return {"review_url": url, "asks": [_row(r) for r in rows]}


@router.post("/org/review-asks/{ask_id}/result")
@access("operator")
def record_result(ask_id: UUID, data: Result, request: Request):
    s = request.state.session
    org, user = s["organization_id"], s["user_id"]
    with _tx(org) as c:
        admin = _main().ROLES[s["role"]] >= _main().ROLES["admin"]
        if not admin and not review_asks.assigned_to(c, ask_id, user):
            raise HTTPException(404, "Not found")
        try:
            referral_id = review_asks.record(c, org, ask_id, data.result, user, reviewed=data.reviewed, note=data.note,
                                             referral=data.referral.model_dump() if data.referral else None)
        except review_asks.Invalid as error:
            code = str(error)
            raise HTTPException({"not_found": 404, "final": 409}.get(code, 422), code) from None
    return {"id": str(ask_id), "result": data.result,
            "referral_inquiry_id": str(referral_id) if referral_id else None}

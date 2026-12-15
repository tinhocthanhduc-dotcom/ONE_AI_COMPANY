"""HTTP routes of the inquiry funnel of every organization (ONE-098, DATA-CONTRACT §78).

- POST /org/inquiries: operator+ records a person who asked (name, phone or tax code, source, need); the answering
  case opens in the same transaction.
- GET /org/inquiries: admin+ list with phone/tax code and the per-source summary.
- GET /org/my/inquiries: operator+ sees the inquiries whose case is assigned to them (with the phone to call back).
- POST /org/inquiries/{id}/stage: admin+, or the person the case is assigned to, moves the stage forward
  (replied, quoted, won, lost with a reason); the case follows at once.
- POST /org/inquiries/{id}/contact (ONE-126): the same people fill in or correct the phone and/or tax code (a
  Messenger customer often leaves none), until the first order is matched.
Audit holds ids, source and stage only: never the name, phone, tax code or need. Nothing here sends anything.
"""
import re
from datetime import date, datetime
from typing import Literal
from urllib.parse import urlencode
from uuid import UUID

import audit
import business_profile
import channel_board
import inquiries
import one_leads
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction

router = APIRouter()
COLUMNS = """i.id, i.ref, i.name, i.phone, i.tax_code, i.source, i.source_detail, i.campaign_code, i.need, i.stage, i.stage_at,
  i.first_reply_at, i.lost_reason, i.received_at, i.matched_at, i.matched_by, i.customer_name, i.first_order_at,
  i.first_order_minor, i.customer_was_new, i.counted_new, i.no_reply"""
# ONE-119: the latest quote of the sales software that carries the inquiry's code.
QUOTE_OF = """(SELECT jsonb_build_object('number', q.number, 'status', q.status, 'total_minor', q.total_minor,
    'quoted_at', q.quoted_at) FROM biz_quotes q
    WHERE q.one_ref = i.ref AND q.source_id IN (SELECT ds.id FROM data_sources ds WHERE ds.deleted_at IS NULL)
    ORDER BY q.quoted_at DESC, q.id DESC LIMIT 1) AS quote"""
CASE_OF = """(SELECT c.id FROM cases c WHERE c.process_key = 'inquiry' AND c.subject_type = 'inquiry'
    AND c.subject_ref = i.id::text ORDER BY c.created_at DESC LIMIT 1)"""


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


class InquiryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    phone: str | None = Field(default=None, max_length=20)
    tax_code: str | None = Field(default=None, max_length=20)
    source: Literal[inquiries.SOURCES]
    source_detail: str = Field(default="", max_length=100)
    need: str = Field(default="", max_length=1000)
    campaign_code: str | None = Field(default=None, max_length=40)


class ContactChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    phone: str | None = Field(default=None, max_length=20)
    tax_code: str | None = Field(default=None, max_length=20)


class StageChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stage: Literal[inquiries.STAGES[1:]]
    lost_reason: str | None = Field(default=None, max_length=300)


def quote_link(base, r):
    """ONE-119: the sales software's new-quote page with the inquiry's code, source and campaign (never the phone,
    tax code or name); None when the profile has no quote page or the inquiry is closed."""
    if not base or r["stage"] in ("won", "lost"):
        return None
    params = {"one_ref": r["ref"], "source": r["source"]} | ({"campaign": r["campaign_code"]} if r["campaign_code"] else {})
    return f"{base}?{urlencode(params)}"


def _row(r, base=None):
    out = dict(r)
    out["quote_link"] = quote_link(base, r)
    out["id"] = str(out["id"])
    if out.get("case_id") is not None:
        out["case_id"] = str(out["case_id"])
    out["reply_due_at"] = inquiries.reply_due(r["received_at"])
    return out


@router.post("/org/inquiries", status_code=201)
@access("operator")
def create_inquiry(data: InquiryCreate, request: Request):
    s = request.state.session
    org, user = s["organization_id"], s["user_id"]
    name, name_hits = one_leads.mask(data.name, 200)
    need, need_hits = one_leads.mask(data.need, 1000)
    detail = one_leads.clean(data.source_detail, 100)
    try:
        number = inquiries.phone(data.phone)
        code = inquiries.tax_code(data.tax_code)
        campaign = inquiries.campaign_code(data.campaign_code)
    except inquiries.Invalid as error:
        raise HTTPException(422, str(error)) from None
    if not name:
        raise HTTPException(422, "name")
    if number is None and code is None:
        raise HTTPException(422, "contact")  # nobody to call back and nothing to match the first order with
    with _tx(org) as c:
        inquiry_id, case_id, received = inquiries.create(c, org, user, name=name, phone=number, tax_code=code,
                                                         source=data.source, source_detail=detail, need=need,
                                                         campaign_code=campaign)
        audit.record(c, org, "inquiry.create", actor_id=user, target_type="inquiry", target_id=inquiry_id,
                     metadata={"source": data.source, "has_phone": number is not None, "has_tax_code": code is not None,
                               "campaign_code": campaign,
                               "masked_values": name_hits + need_hits})
    return {"id": str(inquiry_id), "case_id": str(case_id), "reply_due_at": inquiries.reply_due(received),
            "masked_values": name_hits + need_hits}


@router.get("/org/inquiries")
@access("admin")
def list_inquiries(request: Request, stage: str | None = None, source: str | None = None):
    if (stage is not None and stage not in inquiries.STAGES) or (source is not None and source not in inquiries.SOURCES):
        raise HTTPException(422, "Invalid filter")
    with _tx(request.state.session["organization_id"]) as c:
        base = business_profile.quote_url(c)
        rows = c.execute(text(f"""SELECT {COLUMNS}, {QUOTE_OF}, {CASE_OF} AS case_id,
            (SELECT d.display_name FROM cases c JOIN org_member_directory() d ON d.user_id = c.assignee_id
              WHERE c.process_key = 'inquiry' AND c.subject_type = 'inquiry' AND c.subject_ref = i.id::text
                AND c.assignee_type = 'user' ORDER BY c.created_at DESC LIMIT 1) AS assignee_label
          FROM inquiries i WHERE (CAST(:stage AS text) IS NULL OR i.stage = :stage)
            AND (CAST(:source AS text) IS NULL OR i.source = :source)
          ORDER BY (i.stage IN ('won', 'lost')), i.received_at DESC, i.id LIMIT :limit"""),
          {"stage": stage, "source": source, "limit": inquiries.MAX_LIST}).mappings().all()
        return {"summary": inquiries.summary(c), "inquiries": [_row(r, base) for r in rows], "quote_url": base}


@router.get("/org/inquiries/new-customers")
@access("admin")
def new_customers(request: Request, month: str | None = None):
    """ONE-099: new customers of a month (first order in the sales software): through inquiries by source, and
    every new customer of the software. Default: the current month (Vietnam time); up to 24 months back."""
    start, end = _month(month)
    with _tx(request.state.session["organization_id"]) as c:
        data = inquiries.new_customers(c, start, end)
    return {"month": start.strftime("%Y-%m"), "matching": inquiries.match_keys.enabled()} | data


def _month(month):
    """[first day, first day of the next month) of `month` (YYYY-MM, default the current month in Vietnam time),
    up to 24 months back; 422 otherwise."""
    today = datetime.now(inquiries.VN).date()
    if month is None:
        start = today.replace(day=1)
    elif re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        start = date(int(month[:4]), int(month[5:]), 1)
    else:
        raise HTTPException(422, "month")
    months_back = (today.year - start.year) * 12 + today.month - start.month
    if not 0 <= months_back <= 24:
        raise HTTPException(422, "month")
    return start, date(start.year + start.month // 12, start.month % 12 + 1, 1)


@router.get("/org/marketing/channels")
@access("admin")
def marketing_channels(request: Request, month: str | None = None):
    """ONE-162: one month per marketing channel: posts and views the apps reported, inquiries, new customers and
    first-order revenue, and the new customers with no inquiry behind them (DATA-CONTRACT §111)."""
    start, end = _month(month)
    with _tx(request.state.session["organization_id"]) as c:
        data = channel_board.build(c, start, end)
    return {"month": start.strftime("%Y-%m"), "matching": inquiries.match_keys.enabled()} | data


@router.get("/org/my/inquiries")
@access("operator")
def my_inquiries(request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        base = business_profile.quote_url(c)
        rows = c.execute(text(f"""SELECT {COLUMNS}, {QUOTE_OF}, k.id AS case_id FROM cases k
          JOIN inquiries i ON i.id::text = k.subject_ref
          WHERE k.process_key = 'inquiry' AND k.subject_type = 'inquiry' AND k.assignee_type = 'user'
            AND k.assignee_id = :me AND (k.status = 'open' OR k.closed_at >= now() - interval '7 days')
          ORDER BY (k.status = 'open') DESC, k.step_due_at NULLS LAST, i.received_at DESC LIMIT :limit"""),
          {"me": s["user_id"], "limit": inquiries.MAX_LIST}).mappings().all()
    return {"inquiries": [_row(r, base) for r in rows], "quote_url": base}


@router.post("/org/inquiries/{inquiry_id}/stage")
@access("operator")
def change_stage(inquiry_id: UUID, data: StageChange, request: Request):
    s = request.state.session
    org, user = s["organization_id"], s["user_id"]
    reason = one_leads.mask(data.lost_reason, 300)[0] if data.lost_reason else ""
    if (data.stage == "lost") != bool(reason):
        raise HTTPException(422, "lost_reason")
    with _tx(org) as c:
        row = c.execute(text("SELECT id, stage, first_reply_at FROM inquiries WHERE id=:id FOR UPDATE"),
                        {"id": inquiry_id}).mappings().first()
        admin = _main().ROLES[s["role"]] >= _main().ROLES["admin"]
        # Another person's inquiry is 404 for staff, whether it exists or not.
        if row is None or (not admin and not inquiries.assigned_to(c, inquiry_id, user)):
            raise HTTPException(404, "Not found")
        if row["stage"] in ("won", "lost"):
            raise HTTPException(409, "final")
        if inquiries.STAGES.index(data.stage) <= inquiries.STAGES.index(row["stage"]) and data.stage != "lost":
            raise HTTPException(409, "stage")
        try:
            with c.begin_nested():
                # Straight from "new" to "lost": nobody answered (review #220 I1), not counted as a reply.
                c.execute(text("""UPDATE inquiries SET stage=CAST(:stage AS text), lost_reason=:reason,
                    no_reply = no_reply OR (stage = 'new' AND CAST(:stage AS text) = 'lost'),
                    first_reply_at=COALESCE(first_reply_at, clock_timestamp()), updated_by=:user, updated_at=now(),
                    version=version+1 WHERE id=:id"""),
                          {"stage": data.stage, "reason": reason or None, "user": user, "id": inquiry_id})
        except DBAPIError:
            raise HTTPException(409, "stage") from None
        inquiries.sync_case(c, org, inquiry_id)
        audit.record(c, org, "inquiry.stage", actor_id=user, target_type="inquiry", target_id=inquiry_id,
                     metadata={"from": row["stage"], "to": data.stage, "first_reply": row["first_reply_at"] is None})
    return {"id": str(inquiry_id), "stage": data.stage}


@router.post("/org/inquiries/{inquiry_id}/contact")
@access("operator")
def change_contact(inquiry_id: UUID, data: ContactChange, request: Request):
    """ONE-126: fill in the phone and/or tax code (a field left out keeps its value)."""
    s = request.state.session
    org, user = s["organization_id"], s["user_id"]
    try:
        number = inquiries.phone(data.phone)
        code = inquiries.tax_code(data.tax_code)
    except inquiries.Invalid as error:
        raise HTTPException(422, str(error)) from None
    if number is None and code is None:
        raise HTTPException(422, "contact")
    with _tx(org) as c:
        row = c.execute(text("SELECT id, stage, phone, tax_code, matched_at FROM inquiries WHERE id=:id FOR UPDATE"),
                        {"id": inquiry_id}).mappings().first()
        admin = _main().ROLES[s["role"]] >= _main().ROLES["admin"]
        if row is None or (not admin and not inquiries.assigned_to(c, inquiry_id, user)):
            raise HTTPException(404, "Not found")
        if row["matched_at"] is not None:
            raise HTTPException(409, "matched")
        c.execute(text("""UPDATE inquiries SET phone = COALESCE(:phone, phone), tax_code = COALESCE(:code, tax_code),
            updated_by = :user, updated_at = now(), version = version + 1 WHERE id = :id"""),
                  {"phone": number, "code": code, "user": user, "id": inquiry_id})
        audit.record(c, org, "inquiry.contact", actor_id=user, target_type="inquiry", target_id=inquiry_id,
                     metadata={"phone_set": number is not None, "tax_code_set": code is not None,
                               "had_phone": row["phone"] is not None, "had_tax_code": row["tax_code"] is not None})
    return {"id": str(inquiry_id), "has_phone": (number or row["phone"]) is not None,
            "has_tax_code": (code or row["tax_code"]) is not None}

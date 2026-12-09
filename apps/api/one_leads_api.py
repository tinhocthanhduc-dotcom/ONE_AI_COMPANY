"""HTTP routes of ONE's own lead funnel (ONE-057 PR1, ADR-0006 D9, ADR-0004 D1).

- /public/one/contact: public contact form of ONE (GET page, POST urlencoded). Only when ONE_HOUSE_ORG_ID
  is set (else 404). Honeypot field, 5 posts a minute per IP, FORM_DAILY_CAP website leads a day.
- /org/one-leads: the ONE organization only (others 404). admin+ list, add, move stage, set the next
  follow-up, record the form's marketing opt-in in the consent register; owner links a won lead to a
  ledger customer. Audit never holds names or contact addresses.
Nothing here sends anything: outreach goes through the owner-approved outbound flow.
"""
import html
from datetime import date
from typing import Literal
from urllib.parse import parse_qs
from uuid import UUID, uuid4

import audit
import consents
import ledger
import one_leads
from client_ip import client_ip
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from starlette.concurrency import run_in_threadpool
from tenant import TenantContext, tenant_transaction

router = APIRouter()
FORM_PER_IP_MINUTE = 5
MAX_FORM_BYTES = 8192
COLUMNS = """id, business_name, contact_name, contact_channel, contact, source, industry, need, marketing_opt_in, stage,
  stage_at, lost_reason, next_action_on, note, ledger_customer_id, consent_id, received_at"""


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


def _house(request):
    s = request.state.session
    house = ledger.house_org_id()
    if house is None or s["organization_id"] != house:
        raise HTTPException(404, "Not found")
    return house, s


def _role(s):
    return _main().ROLES[s["role"]]


class LeadCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    business_name: str = Field(min_length=1, max_length=200)
    contact_name: str = Field(default="", max_length=100)
    contact: str = Field(min_length=3, max_length=254)
    source: Literal[tuple(s for s in one_leads.SOURCES if s != "website_form")]
    industry: str = Field(default="", max_length=100)
    need: str = Field(default="", max_length=1000)
    next_action_on: date | None = None
    note: str = Field(default="", max_length=1000)


class StageChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stage: Literal[one_leads.STAGES[1:]]
    lost_reason: str | None = Field(default=None, max_length=300)
    ledger_customer_id: UUID | None = None


class FollowUp(BaseModel):
    model_config = ConfigDict(extra="forbid")
    next_action_on: date | None = None
    note: str = Field(default="", max_length=1000)


def _insert(c, org, user, *, business_name, contact_name, contact_value, source, industry, need, opt_in=False,
            next_action_on=None, note=""):
    name = one_leads.clean(business_name, 200)
    if not name:
        raise one_leads.Invalid("business_name")
    channel, address = one_leads.contact(contact_value)
    need_text, hits = one_leads.mask(need, 1000)
    lead_id = uuid4()
    c.execute(text("""INSERT INTO one_leads(id, organization_id, business_name, contact_name, contact_channel, contact,
        source, industry, need, marketing_opt_in, next_action_on, note, created_by)
      VALUES (:id, :org, :name, :cname, :channel, :contact, :source, :industry, :need, :opt, :next, :note, :user)"""),
              {"id": lead_id, "org": org, "name": name, "cname": one_leads.clean(contact_name, 100), "channel": channel,
               "contact": address, "source": source, "industry": one_leads.clean(industry, 100), "need": need_text,
               "opt": bool(opt_in), "next": next_action_on, "note": one_leads.mask(note, 1000)[0], "user": user})
    return lead_id, channel, hits


@router.get("/org/one-leads")
@access("admin")
def list_leads(request: Request, stage: str | None = None):
    org, _s = _house(request)
    if stage is not None and stage not in one_leads.STAGES:
        raise HTTPException(422, "Invalid filter")
    with _tx(org) as c:
        rows = c.execute(text(f"""SELECT {COLUMNS} FROM one_leads WHERE (CAST(:stage AS text) IS NULL OR stage = :stage)
          ORDER BY (stage IN ('won', 'lost')), next_action_on NULLS LAST, received_at DESC, id LIMIT :limit"""),
                         {"stage": stage, "limit": one_leads.MAX_LIST}).mappings().all()
        return {"funnel": one_leads.funnel(c), "leads": [dict(r) for r in rows]}


@router.post("/org/one-leads", status_code=201)
@access("admin")
def create_lead(data: LeadCreate, request: Request):
    org, s = _house(request)
    with _tx(org) as c:
        try:
            lead_id, channel, hits = _insert(c, org, s["user_id"], business_name=data.business_name,
                                             contact_name=data.contact_name, contact_value=data.contact, source=data.source,
                                             industry=data.industry, need=data.need, next_action_on=data.next_action_on,
                                             note=data.note)
        except one_leads.Invalid as exc:
            raise HTTPException(422, f"Invalid {exc}") from None
        audit.record(c, org, "one_lead.create", actor_id=s["user_id"], target_type="one_lead", target_id=lead_id,
                     request=request, metadata={"source": data.source, "channel": channel, "masked_values": hits})
    return {"id": str(lead_id)}


def _lead(c, lead_id):
    row = c.execute(text(f"SELECT {COLUMNS} FROM one_leads WHERE id=:id FOR UPDATE"), {"id": lead_id}).mappings().first()
    if row is None:
        raise HTTPException(404, "Not found")
    return row


@router.post("/org/one-leads/{lead_id}/stage")
@access("admin")
def change_stage(lead_id: UUID, data: StageChange, request: Request):
    org, s = _house(request)
    reason = one_leads.clean(data.lost_reason, 300) if data.lost_reason is not None else None
    if (data.stage == "lost") != bool(reason):
        raise HTTPException(422, "A lost lead needs a reason, other stages none")
    if data.ledger_customer_id is not None and (data.stage != "won" or _role(s) < _main().ROLES["owner"]):
        raise HTTPException(403 if data.stage == "won" else 422, "Only the owner links a won lead to a ledger customer")
    with _tx(org) as c:
        row = _lead(c, lead_id)
        if row["stage"] in ("won", "lost"):
            raise HTTPException(409, "Lead is closed")
        if data.ledger_customer_id is not None and not c.scalar(
                text("SELECT 1 FROM ledger_customers WHERE id=:id"), {"id": data.ledger_customer_id}):
            raise HTTPException(422, "Unknown ledger customer")
        try:
            c.execute(text("""UPDATE one_leads SET stage=:stage, lost_reason=:reason,
                ledger_customer_id=coalesce(:customer, ledger_customer_id), updated_by=:user WHERE id=:id"""),
                      {"stage": data.stage, "reason": reason, "customer": data.ledger_customer_id, "user": s["user_id"],
                       "id": lead_id})
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) == "42501":
                raise HTTPException(409, "Stage only moves forward") from None
            raise
        audit.record(c, org, "one_lead.stage", actor_id=s["user_id"], target_type="one_lead", target_id=lead_id,
                     request=request, metadata={"from": row["stage"], "to": data.stage,
                                                "ledger_customer": data.ledger_customer_id is not None})
    return {"id": str(lead_id), "stage": data.stage}


@router.post("/org/one-leads/{lead_id}/follow-up")
@access("admin")
def follow_up(lead_id: UUID, data: FollowUp, request: Request):
    org, s = _house(request)
    with _tx(org) as c:
        row = _lead(c, lead_id)
        if row["stage"] in ("won", "lost"):
            raise HTTPException(409, "Lead is closed")
        note, hits = one_leads.mask(data.note, 1000)
        c.execute(text("UPDATE one_leads SET next_action_on=:next, note=:note, updated_by=:user WHERE id=:id"),
                  {"next": data.next_action_on, "note": note, "user": s["user_id"], "id": lead_id})
        audit.record(c, org, "one_lead.follow_up", actor_id=s["user_id"], target_type="one_lead", target_id=lead_id,
                     request=request, metadata={"has_date": data.next_action_on is not None, "masked_values": hits})
    return {"id": str(lead_id)}


@router.post("/org/one-leads/{lead_id}/consent")
@access("admin")
def record_consent(lead_id: UUID, request: Request):
    """The form's opt-in box -> one row in the consent register (ONE-052), linked to the lead."""
    org, s = _house(request)
    with _tx(org) as c:
        row = _lead(c, lead_id)
        if not row["marketing_opt_in"] or row["source"] != "website_form":
            raise HTTPException(409, "The lead did not opt in on the form")
        if row["consent_id"] is not None:
            raise HTTPException(409, "Already recorded")
        try:
            consent_id, _hint = consents.insert(c, org, s["user_id"], row["contact_channel"], row["contact"],
                                                row["business_name"], "website", row["received_at"],
                                                one_leads.consent_evidence(row["received_at"], lead_id))
        except consents.NotConfigured:
            raise HTTPException(503, "Consent register not configured") from None
        except consents.Invalid:
            raise HTTPException(422, "Invalid contact") from None
        if consent_id is None:
            raise HTTPException(409, "Address already in the consent register (granted or blocked)")
        c.execute(text("UPDATE one_leads SET consent_id=:cid, updated_by=:user WHERE id=:id"),
                  {"cid": consent_id, "user": s["user_id"], "id": lead_id})
        audit.record(c, org, "one_lead.consent", actor_id=s["user_id"], target_type="one_lead", target_id=lead_id,
                     request=request, metadata={"consent_id": str(consent_id)})
    return {"id": str(lead_id), "consent_id": str(consent_id)}


# ---------------------------------------------------------------- public contact form

PAGE = """<!doctype html><html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<meta name="robots" content="noindex"><title>Liên hệ ONE</title></head>
<body style="font-family: sans-serif; max-width: 36em; margin: 3em auto; padding: 0 1em">{body}</body></html>"""
FORM = """<h1>Liên hệ ONE</h1>
<p>Để lại thông tin, chúng tôi sẽ liên hệ tư vấn về công ty vận hành bằng AI cho doanh nghiệp của anh/chị.</p>
<form method="post" action="/public/one/contact">
<p><label>Tên doanh nghiệp *<br><input name="business_name" maxlength="200" required></label></p>
<p><label>Người liên hệ<br><input name="contact_name" maxlength="100"></label></p>
<p><label>Email hoặc số điện thoại di động *<br><input name="contact" maxlength="254" required></label></p>
<p><label>Ngành nghề<br><input name="industry" maxlength="100"></label></p>
<p><label>Anh/chị cần gì?<br><textarea name="need" maxlength="1000" rows="4" cols="40"></textarea></label></p>
<p style="display:none"><label>Website <input name="website" tabindex="-1" autocomplete="off"></label></p>
<p><label><input type="checkbox" name="opt_in" value="1"> Tôi đồng ý nhận tin giới thiệu sản phẩm của ONE qua địa chỉ trên (có thể hủy bất cứ lúc nào).</label></p>
<p><small>Thông tin chỉ dùng để liên hệ lại theo yêu cầu này; không chia sẻ cho bên khác.</small></p>
<button type="submit">Gửi</button></form>"""
THANKS = "<h1>Đã nhận thông tin</h1><p>Cảm ơn anh/chị. Chúng tôi sẽ liên hệ lại sớm.</p>"


def _page(body, status=200):
    return HTMLResponse(PAGE.format(body=body), status_code=status,
                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                                 "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'"})


def _house_or_404():
    house = ledger.house_org_id()
    if house is None:
        raise HTTPException(404, "Not found")
    return house


def _limited(request):
    main = _main()
    if not main.allowed(("one-lead-form", client_ip(request) or "unknown"), FORM_PER_IP_MINUTE):
        raise HTTPException(429, "Too many requests")


@router.get("/public/one/contact")
@access("public")
def contact_page(request: Request):
    _house_or_404()
    return _page(FORM)


def _store_form(house, fields):
    with _tx(house) as c:
        if one_leads.form_cap_reached(c):
            return "busy"
        lead_id, channel, hits = _insert(c, house, None, business_name=fields.get("business_name", ""),
                                         contact_name=fields.get("contact_name", ""),
                                         contact_value=fields.get("contact", ""), source="website_form",
                                         industry=fields.get("industry", ""), need=fields.get("need", ""),
                                         opt_in=fields.get("opt_in") == "1")
        audit.record(c, house, "one_lead.form", actor_type="system", target_type="one_lead", target_id=lead_id,
                     metadata={"channel": channel, "opt_in": fields.get("opt_in") == "1", "masked_values": hits})
    return "ok"


@router.post("/public/one/contact")
@access("public")
async def contact_submit(request: Request):
    house = _house_or_404()
    _limited(request)
    raw = await request.body()
    if len(raw) > MAX_FORM_BYTES:
        return _page("<h1>Nội dung quá dài</h1>", 413)
    try:
        parsed = parse_qs(raw.decode("utf-8"), keep_blank_values=True, max_num_fields=20, strict_parsing=False)
    except (UnicodeDecodeError, ValueError):
        return _page("<h1>Không đọc được nội dung</h1>", 400)
    fields = {k: v[0] for k, v in parsed.items() if isinstance(v, list) and v}
    if fields.get("website"):
        return _page(THANKS)  # honeypot: a bot filled the hidden field; store nothing, say nothing
    try:
        result = await run_in_threadpool(_store_form, house, fields)
    except one_leads.Invalid as exc:
        what = "email hoặc số điện thoại" if str(exc) == "contact" else "tên doanh nghiệp"
        return _page(f"<h1>Chưa gửi được</h1><p>Vui lòng kiểm tra {html.escape(what)}.</p>" + FORM, 422)
    if result == "busy":
        return _page("<h1>Hệ thống đang bận</h1><p>Vui lòng thử lại sau.</p>", 503)
    return _page(THANKS)

"""HTTP routes of ONE's own lead funnel (ONE-057 PR1, ADR-0006 D9, ADR-0004 D1).

- /public/one/contact: public contact form of ONE (GET page, POST urlencoded). Only when ONE_HOUSE_ORG_ID,
  ONE_PRIVACY_CONTACT and ONE_LEAD_RETENTION_MONTHS are set (else 404): the page shows the processing notice
  (Law 91/2025) and each lead keeps the notice version it saw. Honeypot field, 5 posts a minute and
  FORM_PER_IP_DAY leads a day per client address, FORM_DAILY_CAP website leads a day, optional Cloudflare
  Turnstile (ONE_TURNSTILE_SITE_KEY + ONE_TURNSTILE_SECRET, fail closed).
- /org/one-leads: the ONE organization only (others 404). admin+ list, add, move stage, set the next
  follow-up, record the form's marketing opt-in in the consent register; owner links a won lead to a
  ledger customer and erases a lead's personal fields on request. Audit never holds names or contact addresses.
Nothing here sends anything: outreach goes through the owner-approved outbound flow.
"""
import html
import os
import re
import threading
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from urllib.parse import parse_qs
from uuid import UUID, uuid4

import audit
import consents
import egress
import httpx
import ledger
import one_leads
import one_outreach
import outbound_api
import outbound_email
from approvals import create_approval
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
  stage_at, lost_reason, next_action_on, note, ledger_customer_id, consent_id, received_at, form_version, erased_at"""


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


class ReplyPrepare(BaseModel):
    model_config = ConfigDict(extra="forbid")
    report_id: UUID
    draft_index: int = Field(ge=0, le=99)
    subject: str = Field(min_length=1, max_length=150)
    body: str = Field(min_length=1, max_length=5000)


class FollowUp(BaseModel):
    model_config = ConfigDict(extra="forbid")
    next_action_on: date | None = None
    note: str = Field(default="", max_length=1000)


def _insert(c, org, user, *, business_name, contact_name, contact_value, source, industry, need, opt_in=False,
            next_action_on=None, note="", form_version=None):
    name = one_leads.clean(business_name, 200)
    if not name:
        raise one_leads.Invalid("business_name")
    channel, address = one_leads.contact(contact_value)
    need_text, hits = one_leads.mask(need, 1000)
    lead_id = uuid4()
    c.execute(text("""INSERT INTO one_leads(id, organization_id, business_name, contact_name, contact_channel, contact,
        source, industry, need, marketing_opt_in, next_action_on, note, created_by, form_version)
      VALUES (:id, :org, :name, :cname, :channel, :contact, :source, :industry, :need, :opt, :next, :note, :user, :fv)"""),
              {"id": lead_id, "org": org, "name": name, "cname": one_leads.clean(contact_name, 100), "channel": channel,
               "contact": address, "source": source, "industry": one_leads.clean(industry, 100), "need": need_text,
               "opt": bool(opt_in), "next": next_action_on, "note": one_leads.mask(note, 1000)[0], "user": user,
               "fv": form_version})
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
        if row["stage"] in ("won", "lost") or row["erased_at"] is not None:
            raise HTTPException(409, "Lead is closed or erased")
        note, hits = one_leads.mask(data.note, 1000)
        c.execute(text("UPDATE one_leads SET next_action_on=:next, note=:note, updated_by=:user WHERE id=:id"),
                  {"next": data.next_action_on, "note": note, "user": s["user_id"], "id": lead_id})
        audit.record(c, org, "one_lead.follow_up", actor_id=s["user_id"], target_type="one_lead", target_id=lead_id,
                     request=request, metadata={"has_date": data.next_action_on is not None, "masked_values": hits})
    return {"id": str(lead_id)}


@router.post("/org/one-leads/{lead_id}/reply/prepare", status_code=201)
@access("admin")
def prepare_reply(lead_id: UUID, data: ReplyPrepare, request: Request):
    """ONE-057 PR2: one Sales lead-reply draft -> one pending outbound.email to the lead's own address, proposed
    by the agent that wrote it. Only an owner approves it; nothing is sent here."""
    org, s = _house(request)
    with _tx(org) as c:
        report = c.execute(text("""SELECT id, task_id, agent_id, report FROM agent_reports
          WHERE id=:id AND kind='sales'"""), {"id": data.report_id}).mappings().first()
        body = report["report"] if report is not None and isinstance(report["report"], dict) else {}
        drafts = body.get("drafts") if body.get("mode") == one_outreach.MODE else None
        if not isinstance(drafts, list) or not 0 <= data.draft_index < len(drafts) \
                or not isinstance(drafts[data.draft_index], dict) or drafts[data.draft_index].get("lead_id") != str(lead_id):
            raise HTTPException(404, "Not found")
        row = _lead(c, lead_id)
        if row["erased_at"] is not None or row["stage"] not in one_leads.OPEN_STAGES or row["contact_channel"] != "email" \
                or row["source"] not in one_outreach.REQUESTED_SOURCES:
            raise HTTPException(409, "Lead cannot get an e-mail reply")
        try:
            if one_outreach.blocked(c, row["contact"]):
                raise HTTPException(409, "Address blocked by the consent register")
        except consents.NotConfigured:
            raise HTTPException(503, "Consent register not configured") from None
        except consents.Invalid:
            raise HTTPException(409, "Lead cannot get an e-mail reply") from None
        draft = drafts[data.draft_index]
        payload = {"to": row["contact"], "subject": data.subject.strip(), "body": data.body,
                   "source": {"report_id": str(report["id"]), "draft_index": data.draft_index, "kind": "sales",
                              "lead_id": str(lead_id)}}
        try:
            outbound_email.check_payload(payload)
        except ValueError:
            raise HTTPException(422, "Invalid request") from None
        # One open reply per lead at a time: the owner decides it or lets it expire.
        if c.scalar(text("""SELECT EXISTS(SELECT 1 FROM approvals WHERE action_type=:type AND status='pending'
            AND expires_at>now() AND action_payload->'source'->>'lead_id' = :lead)"""),
                    {"type": outbound_api.ACTION_TYPE, "lead": str(lead_id)}):
            raise HTTPException(409, "Duplicate request")
        approval = create_approval(c, org, report["task_id"], outbound_api.ACTION_TYPE, payload,
                                   requested_by_type="agent", requested_by=report["agent_id"],
                                   ttl_hours=outbound_api.TTL_HOURS)
        if approval is None:
            raise HTTPException(409, "No policy version")
        audit.record(c, org, "outbound.prepare", actor_id=s["user_id"], target_type="approval", target_id=approval["id"],
                     request=request, metadata={"action_type": outbound_api.ACTION_TYPE, "report_id": str(report["id"]),
                                                "report_kind": "sales", "draft_index": data.draft_index,
                                                "lead_id": str(lead_id),
                                                "edited": (data.subject.strip(), data.body)
                                                != (draft.get("subject"), draft.get("message")),
                                                "body_chars": len(data.body)})
    return dict(approval)


@router.post("/org/one-leads/{lead_id}/consent")
@access("admin")
def record_consent(lead_id: UUID, request: Request):
    """The form's opt-in box -> one row in the consent register (ONE-052), linked to the lead."""
    org, s = _house(request)
    with _tx(org) as c:
        row = _lead(c, lead_id)
        if not row["marketing_opt_in"] or row["source"] != "website_form":
            raise HTTPException(409, "The lead did not opt in on the form")
        if row["consent_id"] is not None or row["erased_at"] is not None:
            raise HTTPException(409, "Already recorded or erased")
        try:
            consent_id, _hint = consents.insert(c, org, s["user_id"], row["contact_channel"], row["contact"],
                                                row["business_name"], "website", row["received_at"],
                                                one_leads.consent_evidence(row["received_at"], lead_id,
                                                                            row["form_version"] or "chưa ghi"))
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


@router.post("/org/one-leads/{lead_id}/erase")
@access("owner")
def erase_lead(lead_id: UUID, request: Request):
    """Erasure on the person's request (Law 91/2025): contact name, address, need and note are blanked once.
    The business name, stage history and any consent-register row stay; erase that row in the register too."""
    org, s = _house(request)
    with _tx(org) as c:
        row = _lead(c, lead_id)
        if row["erased_at"] is not None:
            raise HTTPException(409, "Already erased")
        c.execute(text("""UPDATE one_leads SET contact_name='', contact=:erased, need='', note='', erased_at=now(),
            erased_by=:user, updated_by=:user WHERE id=:id"""), {"erased": one_leads.ERASED, "user": s["user_id"], "id": lead_id})
        audit.record(c, org, "one_lead.erase", actor_id=s["user_id"], target_type="one_lead", target_id=lead_id,
                     request=request, metadata={"had_consent": row["consent_id"] is not None})
    return {"id": str(lead_id), "erased": True, "consent_id": str(row["consent_id"]) if row["consent_id"] else None}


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
<p><small>{notice}</small></p>
<p><label><input type="checkbox" name="opt_in" value="1"> {consent}</label></p>
{widget}<button type="submit">Gửi</button></form>"""
TURNSTILE_HOST = "challenges.cloudflare.com"
TURNSTILE_VERIFY = f"https://{TURNSTILE_HOST}/turnstile/v0/siteverify"
SITE_KEY = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
THANKS = "<h1>Đã nhận thông tin</h1><p>Cảm ơn anh/chị. Chúng tôi sẽ liên hệ lại sớm.</p>"


def turnstile_keys():
    """(site key, secret) when both ONE_TURNSTILE_SITE_KEY and ONE_TURNSTILE_SECRET are set, else None."""
    site = os.environ.get("ONE_TURNSTILE_SITE_KEY", "").strip()
    secret = os.environ.get("ONE_TURNSTILE_SECRET", "").strip()
    return (site, secret) if site and secret and SITE_KEY.match(site) else None


def _page(body, status=200, turnstile=False):
    csp = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'"
    if turnstile:
        csp += f"; script-src https://{TURNSTILE_HOST}; frame-src https://{TURNSTILE_HOST}"
    return HTMLResponse(PAGE.format(body=body), status_code=status,
                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "Content-Security-Policy": csp})


def _form_html():
    texts = one_leads.form_texts()
    keys = turnstile_keys()
    widget = ""
    if keys:
        widget = (f'<script src="https://{TURNSTILE_HOST}/turnstile/v0/api.js" async defer></script>\n'
                  f'<div class="cf-turnstile" data-sitekey="{html.escape(keys[0])}"></div>\n')
    return FORM.format(notice=html.escape(texts[1]), consent=html.escape(texts[2]), widget=widget)


def _open_form():
    """The ONE organization, or 404 when no house organization or no privacy notice is configured."""
    house = ledger.house_org_id()
    if house is None or one_leads.form_texts() is None:
        raise HTTPException(404, "Not found")
    return house


def _limited(request):
    main = _main()
    if not main.allowed(("one-lead-form", client_ip(request) or "unknown"), FORM_PER_IP_MINUTE):
        raise HTTPException(429, "Too many requests")


# Form leads per client address and Vietnam day; in memory (a restart forgets it; the daily cap still holds).
_daily = {}
_daily_lock = threading.Lock()


def _take_daily(ip):
    day = (datetime.now(UTC) + timedelta(hours=7)).date()
    with _daily_lock:
        for key in [k for k in _daily if k[1] != day]:
            del _daily[key]
        if len(_daily) >= 10000 and (ip, day) not in _daily:
            return False
        count = _daily.get((ip, day), 0)
        if count >= one_leads.FORM_PER_IP_DAY:
            return False
        _daily[(ip, day)] = count + 1
        return True


def _refund_daily(ip):
    """Give the address its try back when nothing was stored (bad input or a full day; review #150 L1)."""
    day = (datetime.now(UTC) + timedelta(hours=7)).date()
    with _daily_lock:
        count = _daily.get((ip, day), 0)
        if count > 1:
            _daily[(ip, day)] = count - 1
        else:
            _daily.pop((ip, day), None)


def _turnstile_ok(token, ip, secret):
    """Cloudflare's verdict on the widget token. Any error refuses (fail closed); the secret never leaves here."""
    if not token or len(token) > 2048:
        return False
    try:
        with egress.guarded_client([TURNSTILE_HOST], timeout=10.0) as client:
            r = client.post(TURNSTILE_VERIFY, data={"secret": secret, "response": token, "remoteip": ip or "",
                                                    "idempotency_key": str(uuid4())})
        return r.status_code == 200 and r.json().get("success") is True
    except (httpx.HTTPError, egress.EgressError, ValueError):
        return False


@router.get("/public/one/contact")
@access("public")
def contact_page(request: Request):
    _open_form()
    return _page(_form_html(), turnstile=turnstile_keys() is not None)


def _store_form(house, fields):
    version, notice, consent = one_leads.form_texts()
    with _tx(house) as c:
        if one_leads.form_cap_reached(c):
            return "busy"
        one_leads.save_form_version(c, house, version, notice, consent)
        lead_id, channel, hits = _insert(c, house, None, business_name=fields.get("business_name", ""),
                                         contact_name=fields.get("contact_name", ""),
                                         contact_value=fields.get("contact", ""), source="website_form",
                                         industry=fields.get("industry", ""), need=fields.get("need", ""),
                                         opt_in=fields.get("opt_in") == "1", form_version=version)
        audit.record(c, house, "one_lead.form", actor_type="system", target_type="one_lead", target_id=lead_id,
                     metadata={"channel": channel, "opt_in": fields.get("opt_in") == "1", "masked_values": hits,
                               "form_version": version})
    return "ok"


@router.post("/public/one/contact")
@access("public")
async def contact_submit(request: Request):
    house = _open_form()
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
    ip = client_ip(request) or "unknown"
    keys = turnstile_keys()
    if keys and not await run_in_threadpool(_turnstile_ok, fields.get("cf-turnstile-response", ""), ip, keys[1]):
        return _page("<h1>Chưa xác minh được</h1><p>Vui lòng tải lại trang và thử lại.</p>", 403)
    if not _take_daily(ip):
        return _page("<h1>Đã nhận đủ yêu cầu hôm nay</h1><p>Vui lòng thử lại vào ngày mai.</p>", 429)
    try:
        result = await run_in_threadpool(_store_form, house, fields)
    except one_leads.Invalid as exc:
        _refund_daily(ip)
        what = "email hoặc số điện thoại" if str(exc) == "contact" else "tên doanh nghiệp"
        return _page(f"<h1>Chưa gửi được</h1><p>Vui lòng kiểm tra {html.escape(what)}.</p>" + _form_html(), 422,
                     turnstile=keys is not None)
    if result == "busy":
        _refund_daily(ip)
        return _page("<h1>Hệ thống đang bận</h1><p>Vui lòng thử lại sau.</p>", 503)
    return _page(THANKS)

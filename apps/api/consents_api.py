"""Consent register HTTP routes (ONE-052, ADR-0006 D6).

- /org/consents: admin+ list, add, import and withdraw; owner erases a person's data on request.
- /unsubscribe/{org}/{id}/{mac}: public. GET shows a confirmation page (mail scanners that prefetch
  links change nothing); POST withdraws at once, also as RFC 8058 one-click (List-Unsubscribe=One-Click).
Nothing here sends a message.
"""
import html
import logging
from datetime import date, datetime
from typing import Literal
from uuid import UUID

import audit
import consents
from client_ip import client_ip
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from starlette.concurrency import run_in_threadpool
from tenant import TenantContext, tenant_transaction

router = APIRouter()
LOGGER = logging.getLogger("one.consents")
UNSUBSCRIBE_PER_IP_MINUTE = 30
COLUMNS = """id, channel, address_hint, label, purpose, source, consent_at, evidence, status, status_at, status_via,
  created_at, erased_at"""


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


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("evidence", check_fields=False)
    @classmethod
    def evidence_text(cls, value):
        value = consents.clean(value, 500)
        if not value:
            raise ValueError("evidence required")
        return value


class ConsentCreate(_Body):
    channel: Literal["email", "phone"]
    address: str = Field(min_length=3, max_length=254)
    label: str = Field(default="", max_length=200)
    source: Literal["form", "in_person", "phone_call", "website", "import", "other"]
    consent_on: date
    evidence: str = Field(min_length=1, max_length=500)


class ImportRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    address: str = Field(min_length=1, max_length=254)
    label: str = Field(default="", max_length=200)


class ConsentImport(_Body):
    channel: Literal["email", "phone"]
    source: Literal["form", "in_person", "phone_call", "website", "import", "other"]
    consent_on: date
    evidence: str = Field(min_length=1, max_length=500)
    rows: list[ImportRow] = Field(min_length=1, max_length=consents.MAX_IMPORT)


def _day(value):
    # Review #132 L2: "today" is the Vietnamese calendar day, whatever the server clock's zone.
    if value > datetime.now(consents.VN).date() or value < date(2000, 1, 1):
        raise HTTPException(422, "Invalid consent date")
    return consents.consent_time(value)


@router.get("/org/consents")
@access("admin")
def list_consents(request: Request, status: str | None = None, channel: str | None = None):
    s = request.state.session
    if status is not None and status not in ("granted", "withdrawn", "bounced", "complained"):
        raise HTTPException(422, "Invalid filter")
    if channel is not None and channel not in consents.CHANNELS:
        raise HTTPException(422, "Invalid filter")
    with _tx(s["organization_id"]) as c:
        counts = {r[0]: int(r[1]) for r in c.execute(text("SELECT status, count(*) FROM contact_consents GROUP BY status"))}
        rows = [dict(r) for r in c.execute(text(f"""SELECT {COLUMNS} FROM contact_consents
          WHERE (CAST(:status AS text) IS NULL OR status = CAST(:status AS text))
            AND (CAST(:channel AS text) IS NULL OR channel = CAST(:channel AS text))
          ORDER BY created_at DESC, id LIMIT :limit"""),
                                         {"status": status, "channel": channel, "limit": consents.MAX_LIST}).mappings()]
    return {"counts": counts, "items": rows}


@router.post("/org/consents", status_code=201)
@access("admin")
def create_consent(data: ConsentCreate, request: Request):
    s = request.state.session
    org = s["organization_id"]
    at = _day(data.consent_on)
    try:
        with _tx(org) as c:
            consent_id, masked = consents.insert(c, org, s["user_id"], data.channel, data.address, data.label, data.source,
                                                 at, data.evidence)
            if consent_id is None:
                raise HTTPException(409, "Already in the register")
            audit.record(c, org, "consent.create", actor_id=s["user_id"], target_type="contact_consent",
                         target_id=consent_id, request=request, metadata={"channel": data.channel, "source": data.source})
    except consents.Invalid:
        raise HTTPException(422, "Invalid address") from None
    except consents.NotConfigured:
        raise HTTPException(503, "Consent register not configured") from None
    return {"id": consent_id, "address_hint": masked}


@router.post("/org/consents/import", status_code=201)
@access("admin")
def import_consents(data: ConsentImport, request: Request):
    """Many people who agreed the same way (e.g. one signup sheet). Invalid lines are counted, not stored."""
    s = request.state.session
    org = s["organization_id"]
    at = _day(data.consent_on)
    created = duplicates = invalid = 0
    try:
        with _tx(org) as c:
            for row in data.rows:
                try:
                    consent_id, _ = consents.insert(c, org, s["user_id"], data.channel, row.address, row.label,
                                                    data.source, at, data.evidence)
                except consents.Invalid:
                    invalid += 1
                    continue
                if consent_id is None:
                    duplicates += 1
                else:
                    created += 1
            audit.record(c, org, "consent.import", actor_id=s["user_id"], request=request,
                         metadata={"channel": data.channel, "source": data.source, "created": created,
                                   "duplicates": duplicates, "invalid": invalid})
    except consents.NotConfigured:
        raise HTTPException(503, "Consent register not configured") from None
    return {"created": created, "duplicates": duplicates, "invalid": invalid}


@router.post("/org/consents/{consent_id}/withdraw")
@access("admin")
def withdraw_consent(consent_id: UUID, request: Request):
    """The person asked (phone, in person): stop contacting them. Permanent."""
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        row = c.execute(text("SELECT status FROM contact_consents WHERE id=:id FOR UPDATE"), {"id": consent_id}).first()
        if row is None:
            raise HTTPException(404, "Not found")
        if not consents.withdraw(c, s["organization_id"], consent_id, "owner", s["user_id"], request):
            raise HTTPException(409, "Not granted")
    return {"id": consent_id, "status": "withdrawn"}


@router.post("/org/consents/{consent_id}/erase")
@access("owner")
def erase_consent(consent_id: UUID, request: Request):
    """Delete the person's contact details on request; the hash stays so they are never contacted again."""
    s = request.state.session
    org = s["organization_id"]
    try:
        with _tx(org) as c:
            row = c.execute(text("SELECT status, erased_at FROM contact_consents WHERE id=:id FOR UPDATE"),
                            {"id": consent_id}).first()
            if row is None:
                raise HTTPException(404, "Not found")
            if row.erased_at is not None:
                raise HTTPException(409, "Already erased")
            c.execute(text("""UPDATE contact_consents SET
                status = CASE WHEN status = 'granted' THEN 'withdrawn' ELSE status END,
                status_at = CASE WHEN status = 'granted' THEN now() ELSE status_at END,
                status_via = CASE WHEN status = 'granted' THEN 'owner' ELSE status_via END,
                address_sealed = NULL, address_key_id = NULL, address_hint = '', label = '',
                evidence = :evidence, erased_at = now(), erased_by = :user
              WHERE id = :id"""), {"user": s["user_id"], "id": consent_id, "evidence": consents.ERASED_EVIDENCE})
            audit.record(c, org, "consent.erase", actor_id=s["user_id"], target_type="contact_consent",
                         target_id=consent_id, request=request)
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) in ("23514", "42501"):
            raise HTTPException(409, "Conflict") from None
        raise
    return {"id": consent_id, "erased": True}


# Public unsubscribe ----------------------------------------------------------------------------------

PAGE = """<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex"><title>Hủy nhận tin</title></head>
<body style="font-family: sans-serif; max-width: 32em; margin: 3em auto; padding: 0 1em">{body}</body></html>"""


def _page(body, status=200):
    return HTMLResponse(PAGE.format(body=body), status_code=status,
                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                                 "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'"})


def _not_found():
    return _page("<h1>Liên kết không hợp lệ</h1><p>Liên kết hủy nhận không đúng hoặc đã hết hiệu lực.</p>", 404)


def _limited(request):
    if not _main().allowed(("unsubscribe-ip", client_ip(request) or "unknown"), UNSUBSCRIBE_PER_IP_MINUTE):
        raise HTTPException(429, "Too many requests")


def _status(org, consent_id):
    with _tx(org) as c:
        return c.scalar(text("SELECT status FROM contact_consents WHERE id=:id"), {"id": consent_id})


@router.get("/unsubscribe/{org}/{consent_id}/{mac}")
@access("public")
def unsubscribe_page(org: UUID, consent_id: UUID, mac: str, request: Request):
    _limited(request)
    if not consents.check_unsubscribe(org, consent_id, mac):
        return _not_found()
    status = _status(org, consent_id)
    if status is None:
        return _not_found()
    if status != "granted":
        return _page("<h1>Đã hủy nhận</h1><p>Bạn sẽ không nhận thêm tin tiếp thị từ chúng tôi.</p>")
    action = html.escape(f"/unsubscribe/{org}/{consent_id}/{mac}", quote=True)
    return _page(f"""<h1>Hủy nhận tin</h1><p>Bấm nút dưới đây để không nhận thêm tin tiếp thị từ chúng tôi.</p>
<form method="post" action="{action}"><input type="hidden" name="List-Unsubscribe" value="One-Click">
<button type="submit">Hủy nhận tin</button></form>""")


def _withdraw(org, consent_id):
    with _tx(org) as c:
        if c.scalar(text("SELECT 1 FROM contact_consents WHERE id=:id"), {"id": consent_id}) is None:
            return False
        consents.withdraw(c, org, consent_id, "link")
        return True


@router.post("/unsubscribe/{org}/{consent_id}/{mac}")
@access("public")
async def unsubscribe(org: UUID, consent_id: UUID, mac: str, request: Request):
    """One click, no login: valid link -> withdrawn now (idempotent). The body is not needed."""
    _limited(request)
    if not consents.check_unsubscribe(org, consent_id, mac):
        return _not_found()
    if not await run_in_threadpool(_withdraw, org, consent_id):
        return _not_found()
    return _page("<h1>Đã hủy nhận</h1><p>Bạn sẽ không nhận thêm tin tiếp thị từ chúng tôi.</p>")

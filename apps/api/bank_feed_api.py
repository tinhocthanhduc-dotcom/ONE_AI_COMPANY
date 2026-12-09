"""Bank feed HTTP routes (ONE-051, ADR-0006).

- POST /webhooks/bank/{provider}: public, but only a correctly signed, fresh webhook is stored. Off
  (404) unless the provider is enabled with its secret, ONE's account number and ONE_HOUSE_ORG_ID.
- /org/ledger/bank-transactions: the ONE organization's list (admin) and the owner's manual
  assign/ignore for transfers the code did not match. Other organizations get 404.
"""
import json
import logging
from uuid import UUID

import audit
import bank_feed
import ledger
from client_ip import client_ip
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from starlette.concurrency import run_in_threadpool
from tenant import TenantContext, tenant_transaction

router = APIRouter()
LOGGER = logging.getLogger("one.bank_feed")
WEBHOOK_PER_MINUTE = 120
WEBHOOK_PER_IP_MINUTE = 60
REFUSED_AUDIT_PER_MINUTE = 10


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _main():
    import main  # imported late: main includes this router
    return main


def _ok():
    # SePay counts only HTTP 200/201 with exactly {"success": true} as delivered; Casso needs a 200.
    return JSONResponse({"success": True}, status_code=200)


def _receive(provider, raw, headers, ip):
    house = ledger.house_org_id()
    secret = bank_feed.webhook_secret(provider)
    account = bank_feed.account_number()
    if not bank_feed.enabled(provider) or house is None or secret is None or account is None:
        raise HTTPException(404, "Not found")
    allowed = _main().allowed
    # Per address first; only correctly signed requests count toward the provider's limit, so unsigned
    # traffic cannot use up the real webhook's allowance (review #125 L4).
    if not allowed(("bank-webhook-ip", ip), WEBHOOK_PER_IP_MINUTE):
        raise HTTPException(429, "Too many requests")
    engine = _main().engine()
    try:
        bank_feed.VERIFY[provider](raw, headers, secret)
    except bank_feed.Rejected as exc:
        if allowed(("bank-webhook-refused-audit", provider), REFUSED_AUDIT_PER_MINUTE):
            with tenant_transaction(engine, TenantContext(house)) as c:
                audit.record(c, house, "bank_feed.webhook_refused", actor_type="system",
                             metadata={"provider": provider, "reason": str(exc)})
        LOGGER.info("bank webhook refused")
        raise HTTPException(401, "Unauthorized") from None
    if not allowed(("bank-webhook", provider), WEBHOOK_PER_MINUTE):
        raise HTTPException(429, "Too many requests")
    try:
        body = json.loads(raw)
        txn = bank_feed.parse(provider, body)
    except (ValueError, bank_feed.Rejected):
        # Signed but not a transaction we understand: acknowledge, keep nothing.
        LOGGER.info("bank webhook ignored: shape")
        return "ignored"
    if txn is None:
        return "ignored"
    if not bank_feed.to_our_account(txn, account):
        LOGGER.info("bank webhook ignored: other account")
        return "ignored"
    return "stored" if bank_feed.store(engine, house, provider, txn) else "duplicate"


@router.post("/webhooks/bank/{provider}")
@access("public")
async def bank_webhook(provider: str, request: Request):
    if provider not in bank_feed.PROVIDERS:
        raise HTTPException(404, "Not found")
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > bank_feed.MAX_BODY):
        raise HTTPException(413, "Payload too large")
    raw = await request.body()
    if len(raw) > bank_feed.MAX_BODY:
        raise HTTPException(413, "Payload too large")
    headers = {k.lower(): v for k, v in request.headers.items()}
    await run_in_threadpool(_receive, provider, raw, headers, client_ip(request) or "unknown")
    return _ok()


# Owner reconciliation ---------------------------------------------------------------------------------

class Assign(BaseModel):
    model_config = ConfigDict(extra="forbid")
    invoice_id: UUID


class Ignore(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=1, max_length=300)

    @field_validator("reason")
    @classmethod
    def text_only(cls, value):
        return ledger.clean_text(value)


def _house(request):
    s = request.state.session
    house = ledger.house_org_id()
    if house is None or s["organization_id"] != house:
        raise HTTPException(404, "Not found")
    return house, s


def _tx(org):
    return tenant_transaction(_main().engine(), TenantContext(org))


@router.get("/org/ledger/bank-transactions")
@access("admin")
def list_bank_transactions(request: Request):
    org, _s = _house(request)
    with _tx(org) as c:
        return [dict(r) for r in c.execute(text("""SELECT b.id, b.provider, b.provider_txn_id, b.amount_minor, b.occurred_on,
            b.content, b.account_tail, b.status, b.reason, b.note, b.invoice_id, i.number AS invoice_number, b.payment_id,
            b.confirmed_at, b.received_at, b.resolved_at
          FROM bank_transactions b
          LEFT JOIN ledger_invoices i ON i.organization_id = b.organization_id AND i.id = b.invoice_id
          ORDER BY b.received_at DESC, b.id LIMIT :limit"""), {"limit": ledger.MAX_LIST}).mappings()]


def _locked(c, txn_id):
    row = c.execute(text("SELECT * FROM bank_transactions WHERE id=:id FOR UPDATE"), {"id": txn_id}).mappings().first()
    if row is None:
        raise HTTPException(404, "Not found")
    return row


@router.post("/org/ledger/bank-transactions/{txn_id}/assign")
@access("owner")
def assign_bank_transaction(txn_id: UUID, data: Assign, request: Request):
    """The owner says which invoice an unmatched transfer pays; the ledger payment is recorded for the full amount."""
    org, s = _house(request)
    try:
        with _tx(org) as c:
            row = _locked(c, txn_id)
            reassign = row["status"] in ("matched", "assigned") and c.scalar(
                text("SELECT status FROM ledger_payments WHERE id=:id"), {"id": row["payment_id"]}) == "void"
            if row["status"] != "unmatched" and not reassign:
                raise HTTPException(409, "Conflict")
            if c.scalar(text("SELECT 1 FROM ledger_invoices WHERE id=:id"), {"id": data.invoice_id}) is None:
                raise HTTPException(404, "Not found")
            payment_id = bank_feed.record_payment(c, org, row, data.invoice_id, s["user_id"], "manual")
            c.execute(text("""UPDATE bank_transactions SET status='assigned', invoice_id=:inv, payment_id=:pay,
                resolved_at=now(), resolved_by=:user WHERE id=:id"""),
                      {"inv": data.invoice_id, "pay": payment_id, "user": s["user_id"], "id": txn_id})
            audit.record(c, org, "bank_feed.assigned", actor_id=s["user_id"], target_type="bank_transaction",
                         target_id=txn_id, request=request,
                         metadata={"invoice": str(data.invoice_id), "amount_minor": row["amount_minor"]})
    except IntegrityError:
        raise HTTPException(409, "Conflict") from None
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) in ("23514", "42501"):
            raise HTTPException(409, "Conflict") from None
        raise
    return {"id": txn_id, "status": "assigned", "payment_id": payment_id}


@router.post("/org/ledger/bank-transactions/{txn_id}/ignore")
@access("owner")
def ignore_bank_transaction(txn_id: UUID, data: Ignore, request: Request):
    """Not a customer payment (refund, own transfer...): kept for the record, never counted."""
    org, s = _house(request)
    with _tx(org) as c:
        row = _locked(c, txn_id)
        if row["status"] != "unmatched":
            raise HTTPException(409, "Conflict")
        c.execute(text("""UPDATE bank_transactions SET status='ignored', note=:note, resolved_at=now(), resolved_by=:user
          WHERE id=:id"""), {"note": data.reason, "user": s["user_id"], "id": txn_id})
        audit.record(c, org, "bank_feed.ignored", actor_id=s["user_id"], target_type="bank_transaction",
                     target_id=txn_id, request=request, metadata={"reason": data.reason})
    return {"id": txn_id, "status": "ignored"}

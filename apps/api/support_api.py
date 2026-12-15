"""Support inbox and answer templates over HTTP (ONE-054, ADR-0006 D7).

- /org/support (admin+): counts, first-response time, tickets (open first) and active templates.
- Tickets (admin+, customer data): record, mark answered (the reply as sent, optional), close.
- Templates (owner): the owner approves an answer by creating it; retire to replace. Text never changes.
Audit metadata holds ids, channel, category and counts, never the message, reply or name.
"""
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

import app_reviews
import audit
import customer_care_agent
import outbound_messenger
import support
from fastapi import APIRouter, HTTPException, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

router = APIRouter(prefix="/org/support")
MAX_AGE = timedelta(days=90)


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _tx(org):
    from main import engine  # imported late: main includes this router
    return tenant_transaction(engine(), TenantContext(org))


class TicketCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channel: Literal[support.CHANNELS]
    customer_label: str = Field(default="", max_length=support.MAX_LABEL)
    message: str = Field(min_length=1, max_length=support.MAX_MESSAGE)
    received_at: AwareDatetime | None = None
    category: Literal[support.CATEGORIES] | None = None
    priority: Literal[support.PRIORITIES] | None = None


class TicketAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reply: str = Field(default="", max_length=support.MAX_REPLY)


class TemplateCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    topic: str = Field(min_length=1, max_length=80)
    question: str = Field(min_length=1, max_length=300)
    answer: str = Field(min_length=1, max_length=1500)


TICKET_COLUMNS = """id, channel, customer_label, message, received_at, category, priority, due_at, status, reply,
  answered_at, closed_at, created_at, (status = 'open' AND due_at < now()) AS overdue"""


@router.get("")
@access("admin")
def overview(request: Request):
    with _tx(request.state.session["organization_id"]) as c:
        tickets = [dict(r) for r in c.execute(text(f"""SELECT {TICKET_COLUMNS} FROM support_tickets
          ORDER BY (status = 'open') DESC, (status = 'answered') DESC, due_at NULLS LAST, received_at DESC, id
          LIMIT :limit"""), {"limit": support.MAX_LIST}).mappings()]
        templates = [dict(r) for r in c.execute(text("""SELECT id, topic, question, answer, status, approved_at, retired_at
          FROM support_templates ORDER BY status, topic, approved_at LIMIT 200""")).mappings()]
        # ONE-055: Google reviews still waiting for the business's reply (masked comment, never the reviewer).
        # ONE-066: Messenger conversations waiting for the Page (masked text, never the customer's id or name).
        chats = [{"id": str(r["id"]), "message": r["message"], "last_customer_at": r["last_customer_at"],
                  "window_closes_at": outbound_messenger.window_closes(r["last_customer_at"]),
                  "window_open": r["window_open"]} for r in c.execute(text(f"""SELECT c.id, c.message,
            c.last_customer_at, c.last_customer_at + make_interval(secs => :window) > now() AS window_open
          FROM biz_conversations c JOIN data_sources d ON d.id = c.source_id WHERE {customer_care_agent.CHAT_WAITING}
          ORDER BY c.last_customer_at DESC, c.id LIMIT 50"""),
            {"window": outbound_messenger.WINDOW.total_seconds()}).mappings()]
        reviews = support.unanswered_reviews(c, 50)
        # ONE-160: a review a connected app sent carries the agent's newest draft and the state of the reply the owner
        # approved (queued/claimed with the app, failed with the app's reason).
        app_ids = [r["id"] for r in reviews if r["origin"] == "app"]
        drafts, status = app_reviews.latest_drafts(c), app_reviews.reply_status(c, app_ids)
        for r in reviews:
            r["draft"] = drafts.get(str(r["id"]))
            r["reply"] = status.get(str(r["id"])) if r["origin"] == "app" else None
        return {"metrics": support.metrics(c), "tickets": tickets, "templates": templates,
                "review_metrics": support.review_metrics(c), "reviews": reviews,
                "messenger_metrics": customer_care_agent.chat_metrics(c), "chats": chats}


@router.post("/tickets", status_code=201)
@access("admin")
def create_ticket(data: TicketCreate, request: Request):
    s = request.state.session
    now = datetime.now(UTC)
    received = data.received_at or now
    if received > now + timedelta(minutes=5) or received < now - MAX_AGE:
        raise HTTPException(422, "Invalid received time")
    message, hits = support.mask(data.message)
    label, label_hits = support.mask(" ".join(data.customer_label.split()))
    if not message:
        raise HTTPException(422, "Invalid request")
    # Neither category nor priority given: priority stays empty (due time from the normal default) so the
    # agent's triage can set it, e.g. high for a complaint (review #140 L2). Staff values always win.
    priority = data.priority or (support.default_priority(data.category) if data.category else None)
    effective = priority or support.default_priority(None)
    ticket_id = uuid4()
    with _tx(s["organization_id"]) as c:
        c.execute(text("""INSERT INTO support_tickets(id, organization_id, channel, customer_label, message, received_at,
            category, priority, due_at, created_by)
          VALUES (:id, :org, :channel, :label, :message, :received, :category, :priority, :due, :user)"""),
          {"id": ticket_id, "org": s["organization_id"], "channel": data.channel, "label": label[:support.MAX_LABEL],
           "message": message, "received": received, "category": data.category, "priority": priority,
           "due": support.due_at(received, effective), "user": s["user_id"]})
        audit.record(c, s["organization_id"], "support.ticket_create", actor_id=s["user_id"], target_type="support_ticket",
                     target_id=ticket_id, request=request,
                     metadata={"channel": data.channel, "category": data.category, "priority": priority,
                               "masked_values": hits + label_hits, "chars": len(message)})
    return {"id": str(ticket_id), "message": message, "priority": effective, "masked_values": hits + label_hits}


def _ticket(c, ticket_id):
    row = c.execute(text("SELECT id, status FROM support_tickets WHERE id=:id FOR UPDATE"), {"id": ticket_id}).mappings().first()
    if row is None:
        raise HTTPException(404, "Not found")
    return row


@router.post("/tickets/{ticket_id}/answer")
@access("admin")
def answer_ticket(ticket_id: UUID, data: TicketAnswer, request: Request):
    """Staff answered the customer (on the customer's channel, or via an approved e-mail)."""
    s = request.state.session
    reply, hits = support.mask(data.reply)
    with _tx(s["organization_id"]) as c:
        if _ticket(c, ticket_id)["status"] != "open":
            raise HTTPException(409, "Not open")
        c.execute(text("""UPDATE support_tickets SET status='answered', reply=:reply, answered_at=now(), answered_by=:user
          WHERE id=:id"""), {"id": ticket_id, "reply": reply or None, "user": s["user_id"]})
        audit.record(c, s["organization_id"], "support.ticket_answer", actor_id=s["user_id"], target_type="support_ticket",
                     target_id=ticket_id, request=request, metadata={"reply_chars": len(reply), "masked_values": hits})
    return {"id": str(ticket_id), "status": "answered"}


@router.post("/tickets/{ticket_id}/close")
@access("admin")
def close_ticket(ticket_id: UUID, request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        previous = _ticket(c, ticket_id)["status"]
        if previous == "closed":
            raise HTTPException(409, "Already closed")
        c.execute(text("UPDATE support_tickets SET status='closed', closed_at=now(), closed_by=:user WHERE id=:id"),
                  {"id": ticket_id, "user": s["user_id"]})
        audit.record(c, s["organization_id"], "support.ticket_close", actor_id=s["user_id"], target_type="support_ticket",
                     target_id=ticket_id, request=request, metadata={"previous": previous})
    return {"id": str(ticket_id), "status": "closed"}


@router.post("/templates", status_code=201)
@access("owner")
def create_template(data: TemplateCreate, request: Request):
    """The owner approves an answer by writing it; the agent may quote it verbatim."""
    s = request.state.session
    fields = {}
    for key, limit in (("topic", 80), ("question", 300), ("answer", 1500)):
        value = support.mask(getattr(data, key))[0] if key != "answer" else " ".join(
            line.strip() for line in getattr(data, key).replace("\r\n", "\n").split("\n")).strip()
        if not value or len(value) > limit:
            raise HTTPException(422, "Invalid request")
        fields[key] = value
    template_id = uuid4()
    with _tx(s["organization_id"]) as c:
        if c.scalar(text("SELECT count(*) FROM support_templates WHERE status='active'")) >= support.MAX_TEMPLATES:
            raise HTTPException(409, "Too many templates")
        c.execute(text("""INSERT INTO support_templates(id, organization_id, topic, question, answer, approved_by)
          VALUES (:id, :org, :topic, :question, :answer, :user)"""),
          {"id": template_id, "org": s["organization_id"], "user": s["user_id"]} | fields)
        audit.record(c, s["organization_id"], "support.template_create", actor_id=s["user_id"],
                     target_type="support_template", target_id=template_id, request=request,
                     metadata={"answer_chars": len(fields["answer"])})
    return {"id": str(template_id)} | fields


@router.post("/templates/{template_id}/retire")
@access("owner")
def retire_template(template_id: UUID, request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        status = c.scalar(text("SELECT status FROM support_templates WHERE id=:id FOR UPDATE"), {"id": template_id})
        if status is None:
            raise HTTPException(404, "Not found")
        if status != "active":
            raise HTTPException(409, "Already retired")
        c.execute(text("UPDATE support_templates SET status='retired', retired_at=now(), retired_by=:user WHERE id=:id"),
                  {"id": template_id, "user": s["user_id"]})
        audit.record(c, s["organization_id"], "support.template_retire", actor_id=s["user_id"],
                     target_type="support_template", target_id=template_id, request=request, metadata={})
    return {"id": str(template_id), "status": "retired"}


# ---- ONE-160: replies to Google reviews a connected app sent; the owner approves each, the app posts it -------------

class ReviewReply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    body: str = Field(min_length=1, max_length=app_reviews.MAX_BODY)


REPLY_ERRORS = {"not_found": 404, "body": 422, "no_app": 409, "queued": 409, "limit": 429, "not_queued": 409}


@router.post("/reviews/{review_id}/reply")
@access("owner")
def approve_review_reply(review_id: UUID, data: ReviewReply, request: Request):
    """The owner approves this text as the business's public reply; the review's app posts it on Google."""
    s = request.state.session
    try:
        with _tx(s["organization_id"]) as c:
            reply_id = app_reviews.queue(c, s["organization_id"], review_id, data.body, user_id=s["user_id"],
                                         request=request)
    except app_reviews.ReplyError as e:
        raise HTTPException(REPLY_ERRORS.get(e.code, 422), e.code) from None
    return {"id": str(reply_id), "status": "queued"}


@router.post("/reviews/{review_id}/reply/cancel")
@access("owner")
def cancel_review_reply(review_id: UUID, request: Request):
    s = request.state.session
    try:
        with _tx(s["organization_id"]) as c:
            outcome = app_reviews.cancel(c, s["organization_id"], review_id, user_id=s["user_id"], request=request)
    except app_reviews.ReplyError as e:
        raise HTTPException(REPLY_ERRORS.get(e.code, 422), e.code) from None
    return {"status": outcome}

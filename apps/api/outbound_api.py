"""Owner-approved e-mail from agent drafts (ONE-042, ADR-0005).

Flow: an admin or owner opens a Sales/CSKH or Marketing report, picks one draft, types the
recipient and edits the text -> POST /org/outbound/prepare creates a pending `outbound.email`
approval proposed by the agent that wrote the report -> only an owner approves it (main.py)
-> the worker sends it if the e-mail channel is on -> GET /org/outbound shows the result and the
owner records sent/failed for anything whose delivery is unknown (no automatic re-send).

The recipient and text are kept only in the approval payload (tenant RLS, admin+ to read);
audit metadata holds ids, counts and flags, never the address or the message.
"""
import os
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

import audit
import campaign
import consents
import one_outreach
import outbound_brevo as bulk
import outbound_email
import outbound_facebook as fb
import outbound_messenger as messenger
import outbound_wordpress as wp
from approvals import OUTBOUND_CHANNELS, action_hash, create_approval
from fastapi import APIRouter, HTTPException, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

router = APIRouter(prefix="/org/outbound")
ACTION_TYPE = "outbound.email"
TTL_HOURS = 24
DRAFT_KINDS = ("sales", "marketing", "customer_care")
# Field names of the subject and body in each report kind's drafts.
DRAFT_FIELDS = {"sales": ("subject", "message"), "marketing": ("title", "body"), "customer_care": ("subject", "reply")}
TIMEZONE = "Asia/Ho_Chi_Minh"
ROLES = {"viewer": 0, "operator": 1, "admin": 2, "owner": 3}


def access(role):
    # Same marker main.access sets; the security middleware enforces it before the route runs.
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _engine():
    from main import engine  # imported late: main includes this router
    return engine()


def can_read_payload(role):
    """Outbound payloads carry a customer's address and name: admin and above only."""
    return ROLES.get(role, -1) >= ROLES["admin"]


def redact(row, role):
    """Approval row as a viewer/operator may see it: outbound payload hidden."""
    if row["action_type"] in OUTBOUND_CHANNELS and not can_read_payload(role):
        return dict(row) | {"action_payload": {"hidden": True}}
    return dict(row)


class Prepare(BaseModel):
    model_config = ConfigDict(extra="forbid")
    report_id: UUID
    draft_index: int = Field(ge=0, le=99)
    to: str = Field(min_length=3, max_length=outbound_email.MAX_TO)
    subject: str = Field(default="", max_length=outbound_email.MAX_SUBJECT)
    body: str = Field(min_length=1, max_length=outbound_email.MAX_BODY)


class WordPressPrepare(BaseModel):
    model_config = ConfigDict(extra="forbid")
    report_id: UUID
    draft_index: int = Field(ge=0, le=99)
    title: str = Field(min_length=1, max_length=wp.MAX_TITLE)
    body: str = Field(min_length=1, max_length=wp.MAX_BODY)
    # Empty = publish as soon as the owner approves; otherwise 10 minutes to 30 days ahead.
    publish_at: AwareDatetime | None = None
    # ONE-050: the content calendar item this post fills; its campaign code goes with the post.
    plan_item_id: UUID | None = None


class FacebookPrepare(BaseModel):
    model_config = ConfigDict(extra="forbid")
    report_id: UUID
    draft_index: int = Field(ge=0, le=99)
    message: str = Field(min_length=1, max_length=fb.MAX_MESSAGE)
    # Empty = post as soon as the owner approves; otherwise 20 minutes to 29 days ahead.
    publish_at: AwareDatetime | None = None
    plan_item_id: UUID | None = None
    # ONE-050: a link to the organization's own website (the connected WordPress site), UTM added.
    link: str | None = Field(default=None, max_length=campaign.MAX_LINK)


class MessengerPrepare(BaseModel):
    model_config = ConfigDict(extra="forbid")
    report_id: UUID
    draft_index: int = Field(ge=0, le=99)
    message: str = Field(min_length=1, max_length=messenger.MAX_MESSAGE)


class BulkPrepare(BaseModel):
    model_config = ConfigDict(extra="forbid")
    report_id: UUID
    draft_index: int = Field(ge=0, le=99)
    subject: str = Field(min_length=1, max_length=bulk.MAX_SUBJECT - len(bulk.LABEL) - 1)
    body: str = Field(min_length=1, max_length=bulk.MAX_BODY)
    # Empty = every eligible person, if there are at most 200 of them.
    consent_ids: list[UUID] | None = Field(default=None, min_length=1, max_length=bulk.MAX_RECIPIENTS)


class Reconcile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    result: Literal["sent", "failed"]


def draft_text(kind, report, index):
    """(subject, body) of draft `index` in a stored report, or None."""
    drafts = report.get("drafts") if isinstance(report, dict) else None
    if not isinstance(drafts, list) or not 0 <= index < len(drafts) or not isinstance(drafts[index], dict):
        return None
    subject_key, body_key = DRAFT_FIELDS[kind]
    subject, body = drafts[index].get(subject_key), drafts[index].get(body_key)
    return (subject if isinstance(subject, str) else "", body if isinstance(body, str) else "")


@router.post("/prepare", status_code=201)
@access("admin")
def prepare(data: Prepare, request: Request):
    s = request.state.session
    org = s["organization_id"]
    payload_text = {"to": data.to.strip(), "subject": data.subject.strip(), "body": data.body}
    try:
        outbound_email.check_payload(payload_text)
    except ValueError:
        raise HTTPException(422, "Invalid request") from None
    with tenant_transaction(_engine(), TenantContext(org)) as c:
        report = c.execute(text("""SELECT id,task_id,agent_id,kind,report FROM agent_reports
          WHERE id=:id AND kind IN ('sales','marketing','customer_care')"""), {"id": data.report_id}).mappings().first()
        if report is None:
            raise HTTPException(404, "Not found")
        # ONE-057 PR2: lead replies go through /org/one-leads/{id}/reply/prepare, which fills the address.
        if isinstance(report["report"], dict) and report["report"].get("mode") == one_outreach.MODE:
            raise HTTPException(409, "Use the lead reply flow")
        original = draft_text(report["kind"], report["report"], data.draft_index)
        if original is None:
            raise HTTPException(404, "Not found")
        payload = payload_text | {"source": {"report_id": str(report["id"]), "draft_index": data.draft_index,
                                             "kind": report["kind"]}}
        digest = action_hash(ACTION_TYPE, payload)
        # One open request per identical message; the owner decides it or lets it expire.
        if c.scalar(text("""SELECT EXISTS(SELECT 1 FROM approvals WHERE action_type=:type AND action_hash=:hash
            AND status='pending' AND expires_at>now())"""), {"type": ACTION_TYPE, "hash": digest}):
            raise HTTPException(409, "Duplicate request")
        # The agent that wrote the draft proposes; a human owner decides (approvals CHECK
        # decided_by <> requested_by). Who prepared it is in the audit event below.
        row = create_approval(c, org, report["task_id"], ACTION_TYPE, payload, requested_by_type="agent",
                              requested_by=report["agent_id"], ttl_hours=TTL_HOURS)
        if row is None:
            raise HTTPException(409, "No policy version")
        audit.record(c, org, "outbound.prepare", actor_id=s["user_id"], target_type="approval", target_id=row["id"],
                     request=request, metadata={"action_type": ACTION_TYPE, "report_id": str(report["id"]),
                                                "report_kind": report["kind"], "draft_index": data.draft_index,
                                                "edited": (payload_text["subject"], payload_text["body"]) != original,
                                                "body_chars": len(payload_text["body"])})
    return dict(row)


def lead_reply_still_allowed(conn, to, lead_id):
    """ONE-057 PR2: when the owner approves a lead reply, the lead must still be open, not erased, have the
    same address, and the consent register must not block it. Raises HTTPException."""
    try:
        lead_id = str(UUID(str(lead_id)))
    except ValueError:
        raise HTTPException(409, "Invalid approval payload") from None
    row = conn.execute(text("""SELECT contact, contact_channel FROM one_leads WHERE id = CAST(:id AS uuid)
      AND erased_at IS NULL AND stage IN ('new', 'contacted', 'qualified', 'proposal')
      AND source = ANY(CAST(:sources AS text[]))"""),
      {"id": lead_id, "sources": list(one_outreach.REQUESTED_SOURCES)}).first()
    if row is None or row.contact_channel != "email" or row.contact != to:
        raise HTTPException(409, "Lead changed")
    try:
        if one_outreach.blocked(conn, to):
            raise HTTPException(409, "Address blocked by the consent register")
    except (consents.NotConfigured, consents.Invalid):
        raise HTTPException(409, "Consent register not configured") from None


def has_connection(conn, channel):
    return connection_id(conn, channel) is not None


def connection_id(conn, channel):
    """The organization's live connection of a channel, as a string, or None."""
    value = conn.scalar(text("""SELECT id FROM channel_connections
        WHERE channel=:channel AND status='active' AND deleted_at IS NULL"""), {"channel": channel})
    return None if value is None else str(value)


def check_decision(conn, org, approval):
    """Extra rules before an owner's approval of an outbound action becomes a send. Raises HTTPException."""
    channel = OUTBOUND_CHANNELS[approval["action_type"]]
    counted = True
    if approval["action_type"] == ACTION_TYPE:
        try:
            outbound_email.check_payload(approval["action_payload"])
        except ValueError:
            raise HTTPException(409, "Invalid approval payload") from None
        source = approval["action_payload"].get("source") or {}
        if "lead_id" in source:
            lead_reply_still_allowed(conn, approval["action_payload"]["to"], source["lead_id"])
    elif approval["action_type"] == wp.ACTION_TYPE:
        try:
            data = wp.check_payload(approval["action_payload"])
            if data["op"] == "publish":
                wp.check_schedule(data, datetime.now(UTC))
        except ValueError:
            raise HTTPException(409, "Invalid approval payload") from None
        # Taking a post back is never blocked by the daily limit (ADR-0006 L2).
        counted = data["op"] == "publish"
        current = connection_id(conn, wp.CHANNEL)
        if current is None:
            raise HTTPException(409, "No WordPress connection")
        # Review #111 L1: approved for one site, never sent to another.
        if current != data["connection_id"]:
            raise HTTPException(409, "WordPress connection changed")
    elif approval["action_type"] == fb.ACTION_TYPE:
        try:
            data = fb.check_payload(approval["action_payload"])
            if data["op"] == "publish":
                fb.check_schedule(data, datetime.now(UTC))
        except ValueError:
            raise HTTPException(409, "Invalid approval payload") from None
        counted = data["op"] == "publish"
        current = connection_id(conn, fb.CHANNEL)
        if current is None:
            raise HTTPException(409, "No Facebook connection")
        if current != data["connection_id"]:
            raise HTTPException(409, "Facebook connection changed")
    elif approval["action_type"] == messenger.ACTION_TYPE:
        try:
            data = messenger.check_payload(approval["action_payload"])
        except ValueError:
            raise HTTPException(409, "Invalid approval payload") from None
        current = connection_id(conn, messenger.CHANNEL)
        if current is None:
            raise HTTPException(409, "No Facebook connection")
        if current != data["connection_id"]:
            raise HTTPException(409, "Facebook connection changed")
        row = messenger.conversation(conn, data["conversation_id"])
        if row is None:
            raise HTTPException(409, "Conversation not found")
        # Approving later than this leaves the worker no time inside Messenger's 24-hour window.
        if conn.scalar(text("SELECT :closes - now() < make_interval(secs => :left)"),
                       {"closes": messenger.window_closes(row["last_customer_at"]),
                        "left": messenger.MIN_LEFT.total_seconds() / 2}):
            raise HTTPException(409, "Messenger window closed")
    elif approval["action_type"] == bulk.ACTION_TYPE:
        try:
            data = bulk.check_payload(approval["action_payload"])
        except ValueError:
            raise HTTPException(409, "Invalid approval payload") from None
        current = connection_id(conn, bulk.CHANNEL)
        if current is None:
            raise HTTPException(409, "No Brevo connection")
        if current != data["connection_id"]:
            raise HTTPException(409, "Brevo connection changed")
    # Serialise approvals of one organization so two at once cannot both pass the daily limit.
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('outbound-limit:' || :org,0))"), {"org": str(org)})
    if channel == bulk.CHANNEL:
        # ONE-053: the Brevo limit counts people, not batches.
        today = conn.scalar(text("""SELECT coalesce(sum(jsonb_array_length(a.action_payload->'consent_ids')), 0)
          FROM outbound_actions o JOIN approvals a ON a.id=o.approval_id WHERE o.channel=:channel
          AND o.created_at >= (date_trunc('day', now() AT TIME ZONE :tz) AT TIME ZONE :tz)"""),
          {"tz": TIMEZONE, "channel": channel})
        if today + len(approval["action_payload"]["consent_ids"]) > bulk.daily_limit(os.environ):
            raise HTTPException(409, "Daily outbound limit reached")
    elif counted:
        # ONE-046 (ADR-0006 D2): one daily limit per channel; withdrawals are not counted.
        # ONE-066: Messenger replies share the Page connection but have their own limit.
        message = approval["action_type"] == messenger.ACTION_TYPE
        limit = (messenger.daily_limit if message else {wp.CHANNEL: wp.daily_limit, fb.CHANNEL: fb.daily_limit}.get(
            channel, outbound_email.daily_limit))(os.environ)
        today = conn.scalar(text("""SELECT count(*) FROM outbound_actions o JOIN approvals a ON a.id=o.approval_id
          WHERE o.channel=:channel AND a.action_payload->>'op' IS DISTINCT FROM 'withdraw'
          AND (a.action_type = :message_type) = :message
          AND o.created_at >= (date_trunc('day', now() AT TIME ZONE :tz) AT TIME ZONE :tz)"""),
          {"tz": TIMEZONE, "channel": channel, "message_type": messenger.ACTION_TYPE, "message": message})
        if today >= limit:
            raise HTTPException(409, "Daily outbound limit reached")
    # A failed withdrawal may be approved again (review #111 L3): setting draft is safe to repeat.
    if conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM outbound_actions o JOIN approvals a ON a.id=o.approval_id
        WHERE a.action_type=:type AND a.action_hash=:hash AND o.created_at > now() - interval '24 hours'
        AND NOT (o.status='failed' AND a.action_payload->>'op'='withdraw'))"""),
        {"type": approval["action_type"], "hash": approval["action_hash"]}):
        raise HTTPException(409, "Duplicate outbound")
    # A post's slug is random, so its hash never repeats: compare title and text instead.
    if approval["action_type"] == wp.ACTION_TYPE and counted and conn.scalar(text("""SELECT EXISTS(
        SELECT 1 FROM outbound_actions o JOIN approvals a ON a.id=o.approval_id
        WHERE a.action_type=:type AND a.action_payload->>'op'='publish' AND a.action_payload->>'title'=:title
        AND a.action_payload->>'body'=:body AND o.created_at > now() - interval '24 hours')"""),
        {"type": wp.ACTION_TYPE, "title": approval["action_payload"]["title"],
         "body": approval["action_payload"]["body"]}):
        raise HTTPException(409, "Duplicate outbound")
    # Review #156 L1: one reply per customer message until the next sync; a failed one may be approved again.
    if approval["action_type"] == messenger.ACTION_TYPE:
        messenger.lock(conn, approval["action_payload"]["conversation_id"])
        row = messenger.conversation(conn, approval["action_payload"]["conversation_id"])
        if row is None or row["replied"]:
            raise HTTPException(409, "Already answered")
    # One reply text per conversation a day; a failed one may be approved again.
    if approval["action_type"] == messenger.ACTION_TYPE and conn.scalar(text("""SELECT EXISTS(
        SELECT 1 FROM outbound_actions o JOIN approvals a ON a.id=o.approval_id
        WHERE a.action_type=:type AND a.action_payload->>'conversation_id'=:conversation
        AND a.action_payload->>'message'=:message AND o.status <> 'failed' AND o.created_at > now() - interval '24 hours')"""),
        {"type": messenger.ACTION_TYPE, "conversation": approval["action_payload"]["conversation_id"],
         "message": approval["action_payload"]["message"]}):
        raise HTTPException(409, "Duplicate outbound")
    # The nonce makes each Facebook request unique: compare the text instead.
    if approval["action_type"] == fb.ACTION_TYPE and counted and conn.scalar(text("""SELECT EXISTS(
        SELECT 1 FROM outbound_actions o JOIN approvals a ON a.id=o.approval_id
        WHERE a.action_type=:type AND a.action_payload->>'op'='publish' AND a.action_payload->>'message'=:message
        AND o.status <> 'failed' AND o.created_at > now() - interval '24 hours')"""),
        {"type": fb.ACTION_TYPE, "message": approval["action_payload"]["message"]}):
        raise HTTPException(409, "Duplicate outbound")


def plan_item(c, item_id, channel):
    """(item id, campaign code) of a live calendar item of this channel, a new code without an item,
    or HTTPException. The item lock serialises two posts prepared from the same item."""
    if item_id is None:
        return None, campaign.new_code()
    row = c.execute(text("""SELECT id, channel, campaign, status FROM content_plan_items WHERE id=:id FOR UPDATE"""),
                    {"id": item_id}).mappings().first()
    if row is None:
        raise HTTPException(404, "Not found")
    if row["channel"] != channel or row["status"] != "planned":
        raise HTTPException(409, "Plan item not open for this channel")
    # One live post per item: a pending or approved one blocks another; a rejected or failed one does not.
    if c.scalar(text("""SELECT EXISTS(SELECT 1 FROM approvals a
        LEFT JOIN outbound_actions o ON o.organization_id = a.organization_id AND o.approval_id = a.id
        WHERE a.action_payload->'source'->>'plan_item_id' = :item AND a.action_payload->>'op' = 'publish'
          AND ((a.status = 'pending' AND a.expires_at > now())
               OR (a.status = 'approved' AND coalesce(o.status, 'pending') <> 'failed')))"""), {"item": str(item_id)}):
        raise HTTPException(409, "Plan item already has a post")
    return str(row["id"]), row["campaign"]


def site_host(c):
    """Host of the organization's connected WordPress site, or None."""
    config = c.scalar(text("""SELECT config FROM channel_connections WHERE channel=:ch AND deleted_at IS NULL"""),
                      {"ch": wp.CHANNEL})
    try:
        return wp.check_site(config.get("site_url"), config.get("username"))[1] if isinstance(config, dict) else None
    except wp.ConfigError:
        return None


@router.post("/wordpress/prepare", status_code=201)
@access("admin")
def prepare_wordpress(data: WordPressPrepare, request: Request):
    """ONE-046: one Marketing draft -> a pending outbound.wordpress approval. Nothing is posted here."""
    s = request.state.session
    org = s["organization_id"]
    now = datetime.now(UTC)
    payload_text = {"op": "publish", "title": data.title.strip(), "body": data.body.replace("\r\n", "\n"),
                    "slug": wp.slugify(data.title.strip()),
                    "publish_at": wp.format_time(data.publish_at) if data.publish_at else None}
    with tenant_transaction(_engine(), TenantContext(org)) as c:
        payload_text["connection_id"] = connection_id(c, wp.CHANNEL)
        if payload_text["connection_id"] is None:
            raise HTTPException(409, "No WordPress connection")
        try:
            wp.check_payload(payload_text)
            wp.check_schedule(payload_text, now)
        except ValueError:
            raise HTTPException(422, "Invalid request") from None
        report = c.execute(text("""SELECT id,task_id,agent_id,kind,report FROM agent_reports
          WHERE id=:id AND kind='marketing'"""), {"id": data.report_id}).mappings().first()
        if report is None:
            raise HTTPException(404, "Not found")
        original = draft_text(report["kind"], report["report"], data.draft_index)
        if original is None:
            raise HTTPException(404, "Not found")
        if c.scalar(text("""SELECT EXISTS(SELECT 1 FROM approvals WHERE action_type=:type AND status='pending'
            AND expires_at>now() AND action_payload->>'op'='publish' AND action_payload->>'title'=:title
            AND action_payload->>'body'=:body)"""),
            {"type": wp.ACTION_TYPE, "title": payload_text["title"], "body": payload_text["body"]}):
            raise HTTPException(409, "Duplicate request")
        item, code = plan_item(c, data.plan_item_id, wp.CHANNEL)
        source = {"report_id": str(report["id"]), "draft_index": data.draft_index, "kind": report["kind"]}
        payload = payload_text | {"campaign": code, "source": source | ({"plan_item_id": item} if item else {})}
        row = create_approval(c, org, report["task_id"], wp.ACTION_TYPE, payload, requested_by_type="agent",
                              requested_by=report["agent_id"], ttl_hours=wp.approval_ttl_hours(payload, now))
        if row is None:
            raise HTTPException(409, "No policy version")
        audit.record(c, org, "outbound.prepare", actor_id=s["user_id"], target_type="approval", target_id=row["id"],
                     request=request, metadata={"action_type": wp.ACTION_TYPE, "report_id": str(report["id"]),
                                                "report_kind": report["kind"], "draft_index": data.draft_index,
                                                "edited": (payload_text["title"], payload_text["body"]) != original,
                                                "plan_item": item is not None,
                                                "scheduled": payload_text["publish_at"] is not None,
                                                "body_chars": len(payload_text["body"])})
    return dict(row)


@router.post("/facebook/prepare", status_code=201)
@access("admin")
def prepare_facebook(data: FacebookPrepare, request: Request):
    """ONE-049: one Marketing draft -> a pending outbound.facebook_page approval. Nothing is posted here."""
    s = request.state.session
    org = s["organization_id"]
    now = datetime.now(UTC)
    payload_text = {"op": "publish", "message": data.message.replace("\r\n", "\n").strip(),
                    "publish_at": fb.format_time(data.publish_at) if data.publish_at else None, "nonce": fb.new_nonce()}
    with tenant_transaction(_engine(), TenantContext(org)) as c:
        payload_text["connection_id"] = connection_id(c, fb.CHANNEL)
        if payload_text["connection_id"] is None:
            raise HTTPException(409, "No Facebook connection")
        item, code = plan_item(c, data.plan_item_id, fb.CHANNEL)
        if data.link:
            # D5: the link carries the campaign code as UTM fields; the owner sees the final text when approving.
            host = site_host(c)
            if host is None:
                raise HTTPException(409, "No website connection")
            try:
                payload_text["message"] += "\n\n" + campaign.utm_link(data.link, host, fb.CHANNEL, code)
            except ValueError:
                raise HTTPException(422, "Invalid link") from None
        try:
            fb.check_payload(payload_text)
            fb.check_schedule(payload_text, now)
        except ValueError:
            raise HTTPException(422, "Invalid request") from None
        report = c.execute(text("""SELECT id,task_id,agent_id,kind,report FROM agent_reports
          WHERE id=:id AND kind='marketing'"""), {"id": data.report_id}).mappings().first()
        if report is None:
            raise HTTPException(404, "Not found")
        original = draft_text(report["kind"], report["report"], data.draft_index)
        if original is None:
            raise HTTPException(404, "Not found")
        if c.scalar(text("""SELECT EXISTS(SELECT 1 FROM approvals WHERE action_type=:type AND status='pending'
            AND expires_at>now() AND action_payload->>'op'='publish' AND action_payload->>'message'=:message)"""),
            {"type": fb.ACTION_TYPE, "message": payload_text["message"]}):
            raise HTTPException(409, "Duplicate request")
        source = {"report_id": str(report["id"]), "draft_index": data.draft_index, "kind": report["kind"]}
        payload = payload_text | {"campaign": code, "source": source | ({"plan_item_id": item} if item else {})}
        row = create_approval(c, org, report["task_id"], fb.ACTION_TYPE, payload, requested_by_type="agent",
                              requested_by=report["agent_id"], ttl_hours=fb.approval_ttl_hours(payload, now))
        if row is None:
            raise HTTPException(409, "No policy version")
        audit.record(c, org, "outbound.prepare", actor_id=s["user_id"], target_type="approval", target_id=row["id"],
                     request=request, metadata={"action_type": fb.ACTION_TYPE, "report_id": str(report["id"]),
                                                "report_kind": report["kind"], "draft_index": data.draft_index,
                                                "edited": payload_text["message"] != original[1],
                                                "link": bool(data.link), "plan_item": item is not None,
                                                "scheduled": payload_text["publish_at"] is not None,
                                                "body_chars": len(payload_text["message"])})
    return dict(row)


def chat_draft(report, index):
    """(conversation id, reply) of chat draft `index` in a stored Customer Care report, or None."""
    drafts = report.get("chat_drafts") if isinstance(report, dict) else None
    if not isinstance(drafts, list) or not 0 <= index < len(drafts) or not isinstance(drafts[index], dict):
        return None
    conversation, reply = drafts[index].get("conversation_id"), drafts[index].get("reply")
    if not isinstance(conversation, str) or not messenger.UUID.fullmatch(conversation):
        return None
    return conversation, reply if isinstance(reply, str) else ""


@router.post("/messenger/prepare", status_code=201)
@access("admin")
def prepare_messenger(data: MessengerPrepare, request: Request):
    """ONE-066: one Customer Care chat draft -> a pending outbound.facebook_message approval. Nothing is sent here."""
    s = request.state.session
    org = s["organization_id"]
    now = datetime.now(UTC)
    with tenant_transaction(_engine(), TenantContext(org)) as c:
        report = c.execute(text("""SELECT id,task_id,agent_id,kind,report FROM agent_reports
          WHERE id=:id AND kind='customer_care'"""), {"id": data.report_id}).mappings().first()
        draft = chat_draft(report["report"], data.draft_index) if report else None
        if draft is None:
            raise HTTPException(404, "Not found")
        conversation_id, original = draft
        payload_text = {"op": "message", "conversation_id": conversation_id,
                        "message": data.message.replace("\r\n", "\n").strip(), "nonce": messenger.new_nonce(),
                        "connection_id": connection_id(c, messenger.CHANNEL)}
        if payload_text["connection_id"] is None:
            raise HTTPException(409, "No Facebook connection")
        try:
            messenger.check_payload(payload_text)
        except ValueError:
            raise HTTPException(422, "Invalid request") from None
        messenger.lock(c, conversation_id)
        row = messenger.conversation(c, conversation_id)
        if row is None:
            raise HTTPException(404, "Not found")
        page = c.scalar(text("SELECT config->>'page_id' FROM channel_connections WHERE id=:id"),
                        {"id": payload_text["connection_id"]})
        if page != row["page_id"]:
            raise HTTPException(409, "Conversation of another Page")
        if messenger.window_closes(row["last_customer_at"]) - now < messenger.MIN_LEFT:
            raise HTTPException(409, "Messenger window closed")
        if row["pending"]:
            raise HTTPException(409, "Duplicate request")
        if row["replied"]:
            raise HTTPException(409, "Already answered")
        payload = payload_text | {"source": {"report_id": str(report["id"]), "draft_index": data.draft_index,
                                             "kind": report["kind"]}}
        approval = create_approval(c, org, report["task_id"], messenger.ACTION_TYPE, payload,
                                   requested_by_type="agent", requested_by=report["agent_id"],
                                   ttl_hours=messenger.approval_ttl_hours(row["last_customer_at"], now))
        if approval is None:
            raise HTTPException(409, "No policy version")
        audit.record(c, org, "outbound.prepare", actor_id=s["user_id"], target_type="approval",
                     target_id=approval["id"], request=request,
                     metadata={"action_type": messenger.ACTION_TYPE, "report_id": str(report["id"]),
                               "report_kind": report["kind"], "draft_index": data.draft_index,
                               "edited": payload_text["message"] != original,
                               "body_chars": len(payload_text["message"])})
    return dict(approval)


def eligible_consents(c, wanted):
    """Sorted ids of people who may get a bulk e-mail now, or HTTPException. `wanted` None = all of them."""
    rows = c.execute(text("""SELECT id::text FROM contact_consents WHERE channel='email' AND status='granted'
      AND erased_at IS NULL AND purpose='marketing' AND NOT (source = ANY(CAST(:excluded AS text[])))
      AND (CAST(:wanted AS uuid[]) IS NULL OR id = ANY(CAST(:wanted AS uuid[])))
      ORDER BY created_at, id LIMIT :cap"""),
      {"excluded": list(bulk.EXCLUDED_SOURCES), "wanted": None if wanted is None else [str(x) for x in wanted],
       "cap": bulk.MAX_RECIPIENTS + 1}).scalars().all()
    if wanted is not None and set(rows) != {str(x) for x in wanted}:
        raise HTTPException(422, "Recipients not eligible")
    if len(rows) > bulk.MAX_RECIPIENTS:
        raise HTTPException(422, "Too many recipients")
    if not rows:
        raise HTTPException(409, "No eligible recipients")
    return sorted(rows)


@router.post("/email-bulk/prepare", status_code=201)
@access("admin")
def prepare_bulk(data: BulkPrepare, request: Request):
    """ONE-053: one Marketing draft + up to 200 consenting people -> one pending outbound.email_bulk
    approval (Founder point 2). Nothing is sent here."""
    s = request.state.session
    org = s["organization_id"]
    with tenant_transaction(_engine(), TenantContext(org)) as c:
        connection = c.execute(text("""SELECT id, config FROM channel_connections
            WHERE channel=:channel AND status='active' AND deleted_at IS NULL"""), {"channel": bulk.CHANNEL}).mappings().first()
        if connection is None:
            raise HTTPException(409, "No Brevo connection")
        try:
            sender = bulk.check_sender(connection["config"])
        except bulk.ConfigError:
            raise HTTPException(409, "No Brevo connection") from None
        report = c.execute(text("""SELECT id,task_id,agent_id,kind,report FROM agent_reports
          WHERE id=:id AND kind='marketing'"""), {"id": data.report_id}).mappings().first()
        if report is None:
            raise HTTPException(404, "Not found")
        original = draft_text(report["kind"], report["report"], data.draft_index)
        if original is None:
            raise HTTPException(404, "Not found")
        source = {"report_id": str(report["id"]), "draft_index": data.draft_index, "kind": report["kind"]}
        payload = {"subject": bulk.labelled(data.subject), "body": data.body.replace("\r\n", "\n").strip(),
                   "footer": bulk.footer(sender), "consent_ids": eligible_consents(c, data.consent_ids),
                   "connection_id": str(connection["id"]), "source": source}
        try:
            bulk.check_payload(payload)
        except ValueError:
            raise HTTPException(422, "Invalid request") from None
        digest = action_hash(bulk.ACTION_TYPE, payload)
        if c.scalar(text("""SELECT EXISTS(SELECT 1 FROM approvals WHERE action_type=:type AND action_hash=:hash
            AND status='pending' AND expires_at>now())"""), {"type": bulk.ACTION_TYPE, "hash": digest}):
            raise HTTPException(409, "Duplicate request")
        row = create_approval(c, org, report["task_id"], bulk.ACTION_TYPE, payload, requested_by_type="agent",
                              requested_by=report["agent_id"], ttl_hours=TTL_HOURS)
        if row is None:
            raise HTTPException(409, "No policy version")
        audit.record(c, org, "outbound.prepare", actor_id=s["user_id"], target_type="approval", target_id=row["id"],
                     request=request, metadata={"action_type": bulk.ACTION_TYPE, "report_id": str(report["id"]),
                                                "report_kind": report["kind"], "draft_index": data.draft_index,
                                                "edited": (data.subject.strip(), payload["body"]) != original,
                                                "recipients": len(payload["consent_ids"]),
                                                "picked": data.consent_ids is not None,
                                                "body_chars": len(payload["body"])})
    return dict(row)


@router.get("/{action_id}/recipients")
@access("admin")
def bulk_recipients(action_id: UUID, request: Request):
    """ONE-053: result per person of one bulk e-mail (masked address only)."""
    with tenant_transaction(_engine(), TenantContext(request.state.session["organization_id"])) as c:
        if c.scalar(text("SELECT channel FROM outbound_actions WHERE id=:id"), {"id": action_id}) != bulk.CHANNEL:
            raise HTTPException(404, "Not found")
        rows = c.execute(text("""SELECT r.consent_id, r.status, r.error_code, r.updated_at, k.address_hint, k.label
          FROM bulk_email_recipients r JOIN contact_consents k ON k.id = r.consent_id
          WHERE r.action_id=:id ORDER BY r.created_at, r.consent_id"""), {"id": action_id}).mappings().all()
    counts = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {"counts": counts, "items": [dict(r) for r in rows]}


@router.post("/{action_id}/withdraw", status_code=201)
@access("admin")
def withdraw(action_id: UUID, request: Request):
    """ADR-0006 L2: ask to take a posted or scheduled post back (WordPress: to draft; Facebook: deleted).
    An owner approves it."""
    s = request.state.session
    org = s["organization_id"]
    with tenant_transaction(_engine(), TenantContext(org)) as c:
        row = c.execute(text("""SELECT o.id,o.status,o.channel,o.provider_message_id,a.task_id,a.action_payload,
            a.requested_by_type,a.requested_by FROM outbound_actions o JOIN approvals a ON a.id=o.approval_id
          WHERE o.id=:id"""), {"id": action_id}).mappings().first()
        if row is None or row["channel"] not in (wp.CHANNEL, fb.CHANNEL) or row["action_payload"].get("op") != "publish":
            raise HTTPException(404, "Not found")
        module = wp if row["channel"] == wp.CHANNEL else fb
        post_id = row["provider_message_id"]
        if row["status"] != "sent" or not post_id:
            raise HTTPException(409, "Not posted")
        if module is wp and (not post_id.isdigit() or len(post_id) > 15):
            raise HTTPException(409, "Not posted")
        if module is fb and not fb.POST_ID.fullmatch(post_id):
            raise HTTPException(409, "Not posted")
        if c.scalar(text("""SELECT EXISTS(SELECT 1 FROM approvals a LEFT JOIN outbound_actions o ON o.approval_id=a.id
            WHERE a.action_type=:type AND a.action_payload->>'target_action_id'=:target
            AND ((a.status='pending' AND a.expires_at>now()) OR o.status IN ('pending','sending','sent','needs_reconciliation')))"""),
            {"type": module.ACTION_TYPE, "target": str(action_id)}):
            raise HTTPException(409, "Withdrawal already requested")
        # The withdrawal goes to the site or Page the post was published on (review #111 L1).
        target_connection = row["action_payload"].get("connection_id")
        if target_connection != connection_id(c, module.CHANNEL):
            raise HTTPException(409, "WordPress connection changed" if module is wp else "Facebook connection changed")
        payload = {"op": "withdraw", "post_id": int(post_id) if module is wp else post_id,
                   "target_action_id": str(action_id), "connection_id": target_connection}
        approval = create_approval(c, org, row["task_id"], module.ACTION_TYPE, payload,
                                   requested_by_type=row["requested_by_type"], requested_by=row["requested_by"],
                                   ttl_hours=TTL_HOURS)
        if approval is None:
            raise HTTPException(409, "No policy version")
        audit.record(c, org, "outbound.withdraw_request", actor_id=s["user_id"], target_type="outbound_action",
                     target_id=action_id, request=request,
                     metadata={"approval_id": str(approval["id"]), "channel": module.CHANNEL})
    return dict(approval)


@router.get("")
@access("admin")
def list_outbound(request: Request, limit: int = 50, offset: int = 0):
    if not 1 <= limit <= 100 or offset < 0:
        raise HTTPException(422, "Invalid filter")
    with tenant_transaction(_engine(), TenantContext(request.state.session["organization_id"])) as c:
        rows = c.execute(text("""SELECT o.id,o.approval_id,o.channel,o.status,o.attempts,o.last_error_code,o.delivery_mode,
            o.created_at,o.updated_at,a.task_id,a.decided_at,a.action_type,o.provider_message_id,
            a.action_payload->>'op' AS op,a.action_payload->>'publish_at' AS publish_at,
            coalesce(a.action_payload->>'to', CASE WHEN o.channel='wordpress' THEN 'WordPress'
                     WHEN a.action_type='outbound.facebook_message' THEN 'Messenger'
                     WHEN o.channel='facebook_page' THEN 'Facebook'
                     WHEN o.channel='brevo' THEN jsonb_array_length(a.action_payload->'consent_ids') || ' người nhận' END) AS recipient,
            coalesce(a.action_payload->>'subject', a.action_payload->>'title', left(a.action_payload->>'message', 80),
                     CASE WHEN a.action_payload->>'op'='withdraw' THEN 'Gỡ bài #' || (a.action_payload->>'post_id') END) AS subject
          FROM outbound_actions o JOIN approvals a ON a.id=o.approval_id
          ORDER BY o.created_at DESC,o.id LIMIT :limit OFFSET :offset"""), {"limit": limit, "offset": offset}).mappings()
        return [dict(r) for r in rows]


@router.post("/{action_id}/reconcile")
@access("owner")
def reconcile(action_id: UUID, data: Reconcile, request: Request):
    """The owner checked the mailbox: record whether an action of unknown outcome was delivered."""
    s = request.state.session
    org = s["organization_id"]
    with tenant_transaction(_engine(), TenantContext(org)) as c:
        row = c.execute(text("SELECT id,status,last_error_code FROM outbound_actions WHERE id=:id FOR UPDATE"),
                        {"id": action_id}).mappings().first()
        if row is None:
            raise HTTPException(404, "Not found")
        if row["status"] != "needs_reconciliation":
            raise HTTPException(409, "Not awaiting reconciliation")
        c.execute(text("""UPDATE outbound_actions SET status=:status,last_error_code=:error,updated_at=clock_timestamp()
          WHERE id=:id"""), {"id": action_id, "status": data.result,
                             "error": None if data.result == "sent" else "owner_marked_failed"})
        audit.record(c, org, "outbound.reconcile", actor_id=s["user_id"], target_type="outbound_action",
                     target_id=action_id, request=request,
                     metadata={"result": data.result, "previous_error": row["last_error_code"]})
    return {"id": str(action_id), "status": data.result}

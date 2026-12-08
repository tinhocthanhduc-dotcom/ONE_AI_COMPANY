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
from typing import Literal
from uuid import UUID

import audit
import outbound_email
from approvals import OUTBOUND_CHANNELS, action_hash, create_approval
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

router = APIRouter(prefix="/org/outbound")
ACTION_TYPE = "outbound.email"
TTL_HOURS = 24
DRAFT_KINDS = ("sales", "marketing")
# Field names of the subject and body in each report kind's drafts.
DRAFT_FIELDS = {"sales": ("subject", "message"), "marketing": ("title", "body")}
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
          WHERE id=:id AND kind IN ('sales','marketing')"""), {"id": data.report_id}).mappings().first()
        if report is None:
            raise HTTPException(404, "Not found")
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


def check_decision(conn, org, approval):
    """Extra rules before an owner's approval of an outbound action becomes a send. Raises HTTPException."""
    if approval["action_type"] == ACTION_TYPE:
        try:
            outbound_email.check_payload(approval["action_payload"])
        except ValueError:
            raise HTTPException(409, "Invalid approval payload") from None
    # Serialise approvals of one organization so two at once cannot both pass the daily limit.
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('outbound-limit:' || :org,0))"), {"org": str(org)})
    limit = outbound_email.daily_limit(os.environ)
    today = conn.scalar(text("""SELECT count(*) FROM outbound_actions
      WHERE created_at >= (date_trunc('day', now() AT TIME ZONE :tz) AT TIME ZONE :tz)"""), {"tz": TIMEZONE})
    if today >= limit:
        raise HTTPException(409, "Daily outbound limit reached")
    if conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM outbound_actions o JOIN approvals a ON a.id=o.approval_id
        WHERE a.action_type=:type AND a.action_hash=:hash AND o.created_at > now() - interval '24 hours')"""),
        {"type": approval["action_type"], "hash": approval["action_hash"]}):
        raise HTTPException(409, "Duplicate outbound")


@router.get("")
@access("admin")
def list_outbound(request: Request, limit: int = 50, offset: int = 0):
    if not 1 <= limit <= 100 or offset < 0:
        raise HTTPException(422, "Invalid filter")
    with tenant_transaction(_engine(), TenantContext(request.state.session["organization_id"])) as c:
        rows = c.execute(text("""SELECT o.id,o.approval_id,o.channel,o.status,o.attempts,o.last_error_code,o.delivery_mode,
            o.created_at,o.updated_at,a.task_id,a.decided_at,
            a.action_payload->>'to' AS recipient,a.action_payload->>'subject' AS subject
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

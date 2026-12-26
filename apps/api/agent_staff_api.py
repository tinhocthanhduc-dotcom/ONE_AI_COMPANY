"""HTTP routes of "AI làm thay" (ONE-139, DATA-CONTRACT §98). Owner only: the drafts name customers and amounts.

- GET /org/agent-staff: departments that can be handed to AI (on/off, cases on the agent, cases with nobody), the
  messages the agents prepared, waiting for the owner to send, and the owner's calls ("Anh gọi hôm nay", ONE-140).
- POST /org/agent-staff/departments: turn "AI làm thay" on or off for a department; on runs one pass at once.
- POST /org/agent-staff/drafts/decide: the owner sent these messages (the cases move to their next step), or does
  those steps himself (the cases go to him). At most 50 at a time.
- POST /org/agent-staff/drafts/{id}/edit: the owner rewrites a message before sending it (ONE-146).
- POST /org/agent-staff/drafts/{id}/redraft: AI writes it again from today's data (ONE-146).
- POST /org/agent-staff/drafts/{id}/zalo: the owner sends this message through the sending app's Zalo (ONE-153);
  POST /org/agent-staff/drafts/{id}/zalo-cancel takes it back before the app took it.
- GET /org/agent-staff/wordings: the templates' sentences, the changes ONE proposes from the messages the owner rewrote,
  and those in use (ONE-229); POST /org/agent-staff/wordings: he changes one sentence; POST
  /org/agent-staff/wordings/{id}: he uses a change (in his own words if he likes) or turns it off.
Nothing here sends anything outside ONE itself: the connected app takes queued messages (POST /ext/v1/outbox/take).
"""
from typing import Literal
from uuid import UUID

import agent_staff
import app_outbox
import wording
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from tenant import TenantContext, tenant_transaction

router = APIRouter()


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


class Department(BaseModel):
    model_config = ConfigDict(extra="forbid")
    department: Literal[tuple(agent_staff.SWITCHES)]
    enabled: bool


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    body: str = Field(min_length=1, max_length=agent_staff.MAX_BODY)


ERRORS = {"not_found": 404, "decided": 409, "stale": 409, "step": 409, "no_data": 409, "body": 422, "queued": 409,
          "no_app": 409, "many_apps": 409, "no_source": 409, "no_customer": 409, "limit": 429, "not_queued": 409,
          "paused": 409, "ids": 422, "old_amount": 409, "old_data": 409}


def _draft_op(fn, request, draft_id, *args):
    s = request.state.session
    try:
        with _tx(s["organization_id"]) as c:
            return {"result": fn(c, s["organization_id"], draft_id, *args, user_id=s["user_id"], request=request)}
    except (agent_staff.DraftError, app_outbox.OutboxError) as e:
        raise HTTPException(ERRORS.get(e.code, 409), e.code) from None


class ZaloSend(BaseModel):
    model_config = ConfigDict(extra="forbid")
    body: str | None = Field(default=None, min_length=1, max_length=agent_staff.MAX_BODY)


class Decide(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[UUID] = Field(min_length=1, max_length=agent_staff.MAX_DECIDE)
    decision: Literal[agent_staff.DECISIONS]


@router.get("/org/agent-staff")
@access("owner")
def overview(request: Request):
    with _tx(request.state.session["organization_id"]) as c:
        try:
            sender = app_outbox.sending_app(c)
        except app_outbox.OutboxError:
            sender = None
        return {"departments": agent_staff.overview(c), "drafts": agent_staff.pending(c),
                "zalo_app": sender["name"] if sender else None,
                "calls": agent_staff.call_list(c, request.state.session["user_id"]),
                "calls_per_day": agent_staff.CALLS_PER_DAY, "calls_today": agent_staff.calls_today(c)}


@router.post("/org/agent-staff/departments")
@access("owner")
def set_department(body: Department, request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        agent_staff.set_enabled(c, s["organization_id"], body.department, body.enabled, actor_id=s["user_id"],
                                request=request)
        result = agent_staff.run(c, s["organization_id"]) if body.enabled else {}
    return {"department": body.department, "enabled": body.enabled,
            "to_agent": result.get("to_agent", 0), "to_owner": result.get("to_owner", 0),
            "drafted": result.get("drafted", 0)}


@router.post("/org/agent-staff/drafts/decide")
@access("owner")
def decide(body: Decide, request: Request):
    s = request.state.session
    if len(set(body.ids)) != len(body.ids):
        raise HTTPException(422, "ids")
    with _tx(s["organization_id"]) as c:
        return agent_staff.decide_many(c, s["organization_id"], body.ids, body.decision, user_id=s["user_id"],
                                       request=request)


@router.post("/org/agent-staff/drafts/{draft_id}/edit")
@access("owner")
def edit(draft_id: UUID, body: Edit, request: Request):
    return _draft_op(agent_staff.edit, request, draft_id, body.body)


@router.post("/org/agent-staff/drafts/{draft_id}/redraft")
@access("owner")
def redraft(draft_id: UUID, request: Request):
    return _draft_op(agent_staff.redraft, request, draft_id)


@router.post("/org/agent-staff/drafts/{draft_id}/zalo")
@access("owner")
def send_zalo(draft_id: UUID, request: Request, body: ZaloSend | None = None):
    """ONE-153: the owner approves this message to go out through the sending app's Zalo. body: the text in the box
    he sees; a changed text is saved first (review #324 L1)."""
    s = request.state.session
    try:
        with _tx(s["organization_id"]) as c:
            outbox_id = app_outbox.queue(c, s["organization_id"], draft_id, user_id=s["user_id"],
                                         body=body.body if body else None, request=request)
    except (agent_staff.DraftError, app_outbox.OutboxError) as e:
        raise HTTPException(ERRORS.get(e.code, 409), e.code) from None
    return {"result": "queued", "id": str(outbox_id)}


class ZaloMany(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[UUID] = Field(min_length=1, max_length=agent_staff.MAX_DECIDE)


@router.post("/org/agent-staff/drafts/zalo")
@access("owner")
def send_zalo_many(body: ZaloMany, request: Request):
    """ONE-195 (A1): the owner sends the ticked drafts through the sending app's Zalo in one go (saved text).
    Drafts that cannot go stay with him; the answer counts them by reason."""
    s = request.state.session
    if len(set(body.ids)) != len(body.ids):
        raise HTTPException(422, "ids")
    try:
        with _tx(s["organization_id"]) as c:
            return app_outbox.queue_many(c, s["organization_id"], body.ids, user_id=s["user_id"], request=request)
    except app_outbox.OutboxError as e:
        raise HTTPException(ERRORS.get(e.code, 409), e.code) from None


@router.post("/org/agent-staff/drafts/{draft_id}/zalo-cancel")
@access("owner")
def cancel_zalo(draft_id: UUID, request: Request):
    return _draft_op(app_outbox.cancel, request, draft_id)


# ---- ONE-229: the wording of the templates ----

WORDING_ERRORS = {"not_found": 404, "changed": 409}


class Rewrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template: Literal[tuple(wording.TITLES)]
    before: str = Field(min_length=1, max_length=agent_staff.MAX_BODY)
    after: str = Field(max_length=wording.MAX_TO)


class Use(BaseModel):
    model_config = ConfigDict(extra="forbid")
    on: bool
    after: str | None = Field(default=None, max_length=wording.MAX_TO)


def _wording(request, fn):
    s = request.state.session
    try:
        with _tx(s["organization_id"]) as c:
            return {"result": fn(c, s["organization_id"], s["user_id"])}
    except wording.WordingError as e:
        raise HTTPException(WORDING_ERRORS.get(e.code, 422), e.code) from None


@router.get("/org/agent-staff/wordings")
@access("owner")
def wordings(request: Request):
    with _tx(request.state.session["organization_id"]) as c:
        return wording.overview(c)


@router.post("/org/agent-staff/wordings")
@access("owner")
def rewrite_wording(body: Rewrite, request: Request):
    return _wording(request, lambda c, org, user: wording.rewrite(c, org, body.template, body.before, body.after,
                                                                  user_id=user, request=request))


@router.post("/org/agent-staff/wordings/{wording_id}")
@access("owner")
def use_wording(wording_id: UUID, body: Use, request: Request):
    return _wording(request, lambda c, org, user: wording.decide(c, org, wording_id, body.on, after=body.after,
                                                                 user_id=user, request=request))

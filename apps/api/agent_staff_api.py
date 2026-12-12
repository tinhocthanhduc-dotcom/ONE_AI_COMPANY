"""HTTP routes of "AI làm thay" (ONE-139, DATA-CONTRACT §98). Owner only: the drafts name customers and amounts.

- GET /org/agent-staff: departments that can be handed to AI (on/off, cases on the agent, cases with nobody), the
  messages the agents prepared, waiting for the owner to send, and the owner's calls ("Anh gọi hôm nay", ONE-140).
- POST /org/agent-staff/departments: turn "AI làm thay" on or off for a department; on runs one pass at once.
- POST /org/agent-staff/drafts/decide: the owner sent these messages (the cases move to their next step), or does
  those steps himself (the cases go to him). At most 50 at a time.
- POST /org/agent-staff/drafts/{id}/edit: the owner rewrites a message before sending it (ONE-145).
- POST /org/agent-staff/drafts/{id}/redraft: AI writes it again from today's data (ONE-145).
Nothing here sends anything outside ONE.
"""
from typing import Literal
from uuid import UUID

import agent_staff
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
    department: Literal[tuple(agent_staff.DEPARTMENT_ROLES)]
    enabled: bool


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    body: str = Field(min_length=1, max_length=agent_staff.MAX_BODY)


ERRORS = {"not_found": 404, "decided": 409, "stale": 409, "step": 409, "no_data": 409, "body": 422}


def _draft_op(fn, request, draft_id, *args):
    s = request.state.session
    try:
        with _tx(s["organization_id"]) as c:
            return {"result": fn(c, s["organization_id"], draft_id, *args, user_id=s["user_id"], request=request)}
    except agent_staff.DraftError as e:
        raise HTTPException(ERRORS.get(e.code, 409), e.code) from None


class Decide(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[UUID] = Field(min_length=1, max_length=agent_staff.MAX_DECIDE)
    decision: Literal[agent_staff.DECISIONS]


@router.get("/org/agent-staff")
@access("owner")
def overview(request: Request):
    with _tx(request.state.session["organization_id"]) as c:
        return {"departments": agent_staff.overview(c), "drafts": agent_staff.pending(c),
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

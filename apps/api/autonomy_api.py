"""HTTP routes of "Tự quyền (A+)" (ONE-149, DATA-CONTRACT §101). Owner only.

- GET /org/autonomy: rules (any status, newest first), what the rules took today, limits.
- POST /org/autonomy/rules: the department agent proposes a rule; it waits on Chờ duyệt (approval autonomy.rule).
- POST /org/autonomy/rules/{id}/pause: stop one active rule.
- POST /org/autonomy/stop-all: "Dừng tất cả tự quyền".
Channel dry_run only records; channel app_zalo (ONE-225) queues messages for the connected sales app.
"""
from typing import Literal
from uuid import UUID

import autonomy
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from tenant import TenantContext, tenant_transaction

router = APIRouter()

ERRORS = {"not_found": 404, "not_active": 409, "no_agent": 409, "no_policy": 409, "template": 409, "rule": 409, "running": 409,
          "hash": 409, "no_app": 409, "many_apps": 409, "no_source": 409, "app_old": 409}


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _tx(org):
    import main  # imported late: main includes this router
    return tenant_transaction(main.engine(), TenantContext(org))


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal[tuple(autonomy.KINDS)]
    channel: Literal[autonomy.CHANNELS] = "dry_run"
    daily_limit: int = Field(strict=True, ge=1, le=autonomy.MAX_DAILY)
    max_amount_minor: int = Field(strict=True, ge=1, le=autonomy.MAX_AMOUNT_MINOR)
    send_from_hour: int = Field(default=autonomy.FIRST_HOUR, strict=True, ge=autonomy.FIRST_HOUR,
                                le=autonomy.LAST_HOUR - 1)
    send_to_hour: int = Field(default=autonomy.LAST_HOUR, strict=True, ge=autonomy.FIRST_HOUR + 1,
                              le=autonomy.LAST_HOUR)
    valid_days: int = Field(default=autonomy.MAX_DAYS, strict=True, ge=1, le=autonomy.MAX_DAYS)


def _fail(e):
    raise HTTPException(ERRORS.get(e.code, 422), e.code) from None


@router.get("/org/autonomy")
@access("owner")
def overview(request: Request):
    with _tx(request.state.session["organization_id"]) as c:
        return autonomy.overview(c)


@router.post("/org/autonomy/rules", status_code=201)
@access("owner")
def propose(body: Rule, request: Request):
    s = request.state.session
    try:
        with _tx(s["organization_id"]) as c:
            rule = autonomy.propose(c, s["organization_id"], user_id=s["user_id"], request=request,
                                    **body.model_dump())
            return {"id": str(rule["id"]), "approval_id": str(rule["approval_id"]), "status": rule["status"]}
    except autonomy.RuleError as e:
        _fail(e)


@router.post("/org/autonomy/rules/{rule_id}/pause")
@access("owner")
def pause(rule_id: UUID, request: Request):
    s = request.state.session
    try:
        with _tx(s["organization_id"]) as c:
            autonomy.pause(c, s["organization_id"], rule_id, user_id=s["user_id"], request=request)
            return {"id": str(rule_id), "status": "paused"}
    except autonomy.RuleError as e:
        _fail(e)


@router.post("/org/autonomy/stop-all")
@access("owner")
def stop_all(request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        return {"paused": autonomy.stop_all(c, s["organization_id"], user_id=s["user_id"], request=request)}

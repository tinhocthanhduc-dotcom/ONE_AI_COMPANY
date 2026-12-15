"""HTTP routes of the "Tin gửi đi" page and the apps' switch checks (ONE-161, DATA-CONTRACT §110).

- GET /org/send-switches: admin+; the master switch and each kind (own and effective state).
- POST /org/send-switches: owner; {kind, enabled}. Audited.
- GET /org/sent-today: admin+; today's messages (ONE's queued ones and those the apps reported) with counts.
- GET /ext/v1/send-switches: key with scope sends.log; {kind: may send now} for every kind. The app asks before each
  round and sends nothing to customers when it cannot ask.
- POST /ext/v1/sent-log: key with scope sends.log; what the app sent (or blocked/failed, with a reason code).
"""
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

import connected_apps
import connected_apps_api
import send_switches
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt

router = APIRouter()
access = connected_apps_api.access
_tx = connected_apps_api._tx
# A reported time may be this far ahead of ONE's clock (clock drift) or this old (the app was offline).
AHEAD = timedelta(minutes=10)
BEHIND = timedelta(days=7)


class SwitchSet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal[send_switches.ALL]
    enabled: bool


class SentItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=send_switches.REF_RE.pattern, max_length=80)
    kind: Literal[tuple(send_switches.KINDS)]
    channel: Literal[send_switches.CHANNELS]
    status: Literal[send_switches.STATUSES]
    reason: str | None = Field(default=None, pattern=send_switches.REASON_RE.pattern, max_length=30)
    customer_code: str | None = Field(default=None, min_length=1, max_length=200)
    recipients: StrictInt | None = Field(default=None, ge=0, le=1_000_000)
    at: AwareDatetime


class SentLog(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[SentItem] = Field(max_length=send_switches.MAX_ITEMS)


@router.get("/org/send-switches")
@access("admin")
def list_switches(request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        return send_switches.view(c)


@router.post("/org/send-switches")
@access("owner")
def set_switch(data: SwitchSet, request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        send_switches.set_switch(c, s["organization_id"], data.kind, data.enabled, user_id=s["user_id"],
                                 request=request)
        return send_switches.view(c)


@router.get("/org/sent-today")
@access("admin")
def sent_today(request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        return send_switches.today(c)


def _log_app(request: Request):
    return connected_apps_api.authenticate(request, "sends.log", "app-sends-ip")


async def _log_body(request: Request, app: Annotated[dict, Depends(_log_app)]):
    return await connected_apps_api._body(request, SentLog)


@router.get("/ext/v1/send-switches")
@access("public")
def app_switches(app: Annotated[dict, Depends(_log_app)]):
    """{"switches": {kind: may send now}}. Read before each round; a kind missing from the answer is off."""
    with _tx(app["organization_id"]) as c:
        live = send_switches.effective(c)
        connected_apps.touch(c, app["app_id"])
    return {"switches": live}


@router.post("/ext/v1/sent-log")
@access("public")
def app_sent_log(app: Annotated[dict, Depends(_log_app)], data: Annotated[SentLog, Depends(_log_body)]):
    now = datetime.now(UTC)
    items = [i.model_dump() for i in data.items]
    if any(not now - BEHIND <= i["at"] <= now + AHEAD for i in items):
        raise HTTPException(422, "at")
    org = app["organization_id"]
    with _tx(org) as c:
        try:
            out = send_switches.record(c, org, app["app_id"], items)
        except send_switches.Invalid as error:
            raise HTTPException(422, str(error)) from None
        connected_apps.touch(c, app["app_id"])
    return out

"""HTTP routes of connected department apps (ONE-114, DATA-CONTRACT §87).

- GET /org/apps: owner; the organization's apps (never the key or its hash) with their open Việc count.
- POST /org/apps: owner; connect an app. The answer carries the key once; ONE keeps only its hash.
- POST /org/apps/{id}/revoke: owner; final. The Việc of the app's open items are cancelled.
- POST /org/apps/{id}/scopes: owner (ONE-121); change an active app's scopes, the key stays.
- /org/app-briefs (ONE-121, admin+): work handed to an app (app_briefs): list with results, suggest, create, send, cancel.
  Only the owner sends a brief that carries a budget (ONE-125); an admin may draft one.
- GET /ext/v1/briefs, POST /ext/v1/briefs/{id}/accept: key with scope briefs.read; the app's sent briefs.
- POST /ext/v1/briefs/{id}/state: key with scope briefs.read (ONE-181); where the app's record for an accepted brief
  stands (planning, running, paused, ended, reviewed). "ended" lets ONE give its verdict without waiting for the due day.
- POST /ext/v1/results: key with scope results.write; the app's monthly figures per record (app_briefs.sync_results).
- POST /ext/v1/inquiries: key with scope inquiries.write (ONE-127); new inquiries of the app's channels
  (app_inquiries.record): each new item opens an inquiry and its five-minute case, an answered one moves to replied.
- GET /ext/v1/content-plan?month=YYYY-MM&channel=video|zalo_oa|google_business, POST /ext/v1/content-plan/{id}/accept: key with
  scope content.read (ONE-156, Zalo OA posts ONE-159); the month's planned videos or OA posts and which record of the
  app took each (content_plan.for_app). POST .../{id}/skip and .../{id}/unskip {app_ref}: the app that took the item
  marks it skipped or planned again (content_plan.app_set_status); any other app or reference gets 404, restoring an
  item the owner skipped gets 409 owner_skipped (ONE-188).
  ONE-190: channel may also be wordpress or facebook_page; POST .../{id}/posted {app_ref, url?} (content_plan.mark_posted):
  the app that took the item says it posted it, with the https link when it has one.
- POST /ext/v1/content-plan/stats {day, items: [{id, app_ref, metrics}]}: key with scope results.write (ONE-191); the
  app's running totals of today or yesterday for the plan items it took (plan_daily.record), one row per item and day.
- GET /ext/v1/morning-brief: key with scope reports.read (ONE-158); today's stored morning brief as one Zalo text that
  the sales app sends to the company's directors (briefing.zalo_text), 404 not_ready before 07:45.
- POST /ext/v1/reviews: key with scope reviews.write (ONE-160); the Google reviews the app read (app_reviews.record).
- POST /ext/v1/review-replies/take, POST /ext/v1/review-replies/{id}/result: key with scope reviews.reply (ONE-160);
  replies the owner approved, posted on Google by the app.
- POST /ext/v1/followups/take, POST /ext/v1/followups/{id}/result: key with scope messages.send (ONE-164); the review
  asks after a repair that the sales app sends as one ZNS (review_asks.take_followups / report_followup).
- POST /ext/v1/tasks/sync: no session; "Authorization: Bearer <app key>" with scope tasks.write. The app sends its
  full list of waiting items; ONE opens and closes Việc to match (connected_apps.sync). Limited per address; a
  refused key is logged, not audited (it names no organization).
"""
import json
import logging
from datetime import date
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import action_plans
import app_briefs
import app_decisions
import app_inquiries
import app_notes
import app_outbox
import app_reviews
import app_schedule
import biz_metrics
import briefing
import connected_apps
import content_plan
import kpis
import plan_daily
import processes
import review_asks
import staff_targets
import system_health
from client_ip import client_ip
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    ValidationError,
    model_validator,
)
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

router = APIRouter()
LOGGER = logging.getLogger("one.connected_apps")
PER_IP_MINUTE = 30
# ONE-216: an app reads the plan per channel and month, then accepts and reports item by item: up to five channels a day
# over two months in one run.
CONTENT_PER_IP_MINUTE = 600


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


class AppCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    department: Literal[processes.DEPARTMENTS]
    base_url: str = Field(min_length=8, max_length=200)
    scopes: list[Literal[connected_apps.SCOPES]] = Field(min_length=1, max_length=len(connected_apps.SCOPES))


class AppTask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=80)
    kind: str = Field(min_length=1, max_length=30)
    title: str = Field(min_length=1, max_length=500)
    path: str = Field(min_length=1, max_length=300)
    due_at: AwareDatetime | None = None
    owner_needed: bool = False
    department: Literal[processes.DEPARTMENTS] | None = None
    # ONE-207: one-click actions the app allows on this item (the owner presses them on ONE).
    actions: list[Literal[connected_apps.ACTIONS]] = Field(default_factory=list, max_length=len(connected_apps.ACTIONS))


class TaskSync(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[AppTask] = Field(max_length=connected_apps.MAX_ITEMS)
    # ONE-115 (review DICH-VU-SEO #184 L2): false when the app had more waiting items than it could send; ONE then
    # opens and keeps but closes nothing, so a cut-off item is never closed by mistake.
    complete: bool = True


class AppInquiry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=80, pattern=f"^{connected_apps.EXT_ID_RE.pattern}$")
    source: str = Field(min_length=1, max_length=20)
    detail: str = Field(default="", max_length=100)
    received_at: AwareDatetime
    campaign_code: str | None = Field(default=None, max_length=40)
    need: str = Field(default="", max_length=2000)
    replied_at: AwareDatetime | None = None


class InquirySync(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[AppInquiry] = Field(max_length=app_inquiries.MAX_ITEMS)


class ScopesSet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scopes: list[Literal[connected_apps.SCOPES]] = Field(min_length=1, max_length=len(connected_apps.SCOPES))


class CustomerSourceSet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: UUID | None


class BriefCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    app_id: UUID
    title: str = Field(min_length=1, max_length=app_briefs.MAX_TITLE)
    products: str = Field(default="", max_length=app_briefs.MAX_PRODUCTS)
    note: str = Field(default="", max_length=app_briefs.MAX_NOTE)
    goal_inquiries: int = Field(default=0, ge=0, le=app_briefs.MAX_GOAL)
    goal_orders: int = Field(default=0, ge=0, le=app_briefs.MAX_GOAL)
    budget_minor: int = Field(default=0, ge=0, le=app_briefs.MAX_BUDGET)
    start_on: date
    due_on: date


class BriefAccept(BaseModel):
    model_config = ConfigDict(extra="forbid")
    app_ref: str = Field(min_length=1, max_length=80)


class ContentSkip(BriefAccept):
    # ONE-240: absent from an app of before.
    reason: Literal[content_plan.SKIP_REASONS] | None = None


class ScheduledPost(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: date
    channel: Literal[app_schedule.CHANNELS]
    topic: str = Field(min_length=1, max_length=app_schedule.MAX_TOPIC)


class AppSchedule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: date = Field(alias="from")
    days: int = Field(ge=1, le=app_schedule.MAX_DAYS)
    items: list[ScheduledPost] = Field(max_length=app_schedule.MAX_ITEMS)
    off: list[Literal[app_schedule.OFF]] = Field(default_factory=list, max_length=len(app_schedule.OFF))


class ContentPosted(BaseModel):
    model_config = ConfigDict(extra="forbid")
    app_ref: str = Field(min_length=1, max_length=80)
    url: str | None = Field(default=None, min_length=9, max_length=500)  # None: posted without a link


class PlanStats(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: date
    items: list[dict] = Field(max_length=plan_daily.MAX_ITEMS)


class BriefState(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: Literal[app_briefs.APP_STATES]


class ResultItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=80)
    kind: str = Field(min_length=1, max_length=30)
    title: str = Field(min_length=1, max_length=500)
    month: str = Field(min_length=7, max_length=7)
    brief_id: str | None = Field(default=None, max_length=36)
    metrics: dict[str, StrictInt] = Field(max_length=app_briefs.MAX_METRICS)


class AppNote(BaseModel):
    """ONE-206: the app analyst's note of one week (ADR-0009 chỗ 6)."""
    model_config = ConfigDict(extra="forbid")
    kind: Literal["week"]
    period: date
    text: str = Field(min_length=1, max_length=4000)


class DecisionResult(BaseModel):
    """ONE-207: the app's result of an owner decision it took."""
    model_config = ConfigDict(extra="forbid")
    ok: bool
    error: str | None = Field(default=None, max_length=40)


class ResultSync(BaseModel):
    model_config = ConfigDict(extra="forbid")
    months: list[str] = Field(min_length=1, max_length=app_briefs.MAX_MONTHS)
    items: list[ResultItem] = Field(max_length=app_briefs.MAX_RESULTS)


def _app(r):
    out = dict(r)
    out["id"] = str(out["id"])
    out["department_name"] = processes.DEPARTMENT_NAMES.get(out["department"], out["department"])
    return out


@router.get("/org/apps")
@access("owner")
def list_apps(request: Request):
    with _tx(request.state.session["organization_id"]) as c:
        rows = c.execute(text("""SELECT a.id, a.name, a.department, a.base_url, a.key_hint, a.scopes, a.status,
            a.created_at, a.revoked_at, a.last_used_at, a.customer_source_id,
            (SELECT count(*) FROM app_tasks t WHERE t.app_id = a.id AND t.status = 'open') AS open_tasks
          FROM connected_apps a ORDER BY (a.status = 'active') DESC, a.created_at DESC, a.id LIMIT 100""")).mappings()
        apps = [_app(r) for r in rows]
        sources = [{"id": str(r.id), "name": r.name, "kind": r.kind} for r in c.execute(text(
            """SELECT id, name, kind FROM data_sources WHERE status = 'active' AND entity = 'customers'
              ORDER BY name, id LIMIT 100"""))]
    return {"apps": apps, "scopes": list(connected_apps.SCOPES), "sources": sources,
            "departments": [{"key": k, "name": v} for k, v in processes.DEPARTMENT_NAMES.items()]}


@router.post("/org/apps", status_code=201)
@access("owner")
def create_app(data: AppCreate, request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        try:
            app_id, key = connected_apps.connect(c, s["organization_id"], name=data.name, department=data.department,
                                                 url=data.base_url, scopes=data.scopes, user_id=s["user_id"])
        except connected_apps.Invalid as error:
            raise HTTPException(422, str(error)) from None
    return {"id": str(app_id), "key": key}


@router.post("/org/apps/{app_id}/revoke")
@access("owner")
def revoke_app(app_id: UUID, request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        if not connected_apps.revoke(c, s["organization_id"], app_id, user_id=s["user_id"]):
            raise HTTPException(404, "Not found")
    return {"id": str(app_id), "status": "revoked"}


@router.post("/org/apps/{app_id}/scopes")
@access("owner")
def set_scopes(app_id: UUID, data: ScopesSet, request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        try:
            if not connected_apps.set_scopes(c, s["organization_id"], app_id, data.scopes, user_id=s["user_id"]):
                raise HTTPException(404, "Not found")
        except connected_apps.Invalid as error:
            raise HTTPException(422, str(error)) from None
    return {"id": str(app_id), "scopes": sorted(set(data.scopes))}


@router.post("/org/apps/{app_id}/customer-source")
@access("owner")
def set_customer_source(app_id: UUID, data: CustomerSourceSet, request: Request):
    """ONE-153 (review #324 M1): the data source whose customer codes are the app's own codes. Messages go out only
    to customers synced from it."""
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        try:
            if not connected_apps.set_customer_source(c, s["organization_id"], app_id, data.source_id,
                                                      user_id=s["user_id"]):
                raise HTTPException(404, "Not found")
        except connected_apps.Invalid as error:
            raise HTTPException(422, str(error)) from None
    return {"id": str(app_id), "customer_source_id": str(data.source_id) if data.source_id else None}


def _org_today(org):
    with biz_metrics.snapshot_transaction(_main().engine(), TenantContext(org)) as c:
        return kpis.today_in(biz_metrics._timezone(c))


def _brief_month(raw, today):
    try:
        month = app_briefs.parse_month(raw) if raw else today.replace(day=1)
    except app_briefs.Invalid:
        raise HTTPException(422, "month") from None
    current = today.replace(day=1)
    if not app_briefs.add_months(current, -app_briefs.READ_BACK_MONTHS) <= month <= app_briefs.add_months(current, 2):
        raise HTTPException(422, "month")
    return month


@router.get("/org/app-briefs")
@access("admin")
def list_briefs(request: Request, month: str | None = Query(default=None, max_length=7)):
    org = request.state.session["organization_id"]
    today = _org_today(org)
    first = _brief_month(month, today)
    with _tx(org) as c:
        apps = [{"id": str(r["id"]), "name": r["name"], "department": r["department"]} for r in c.execute(text(
            """SELECT id, name, department FROM connected_apps WHERE status='active' AND 'briefs.read' = ANY(scopes)
               ORDER BY name, id""")).mappings()]
        return {"month": first.isoformat()[:7], "today": today.isoformat(), "apps": apps,
                "briefs": app_briefs.list_briefs(c, first), "results": app_briefs.results_of(c, first),
                "products": app_briefs.product_names(c)}


@router.get("/org/app-briefs/suggest")
@access("admin")
def suggest_briefs(request: Request, month: str | None = Query(default=None, max_length=7)):
    org = request.state.session["organization_id"]
    keywords, products, today = content_plan.topic_sources(_main().engine(), org)
    first = _brief_month(month, today)
    with _tx(org) as c:
        target = kpis.targets_of(c, first).get("marketing.inquiries")
    return {"month": first.isoformat()[:7], "inquiries_target": target["target"] if target else None,
            "suggestions": app_briefs.suggestions(keywords, products, first, today, target["target"] if target else 0)}


@router.post("/org/app-briefs", status_code=201)
@access("admin")
def create_brief(data: BriefCreate, request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        try:
            return app_briefs.create(c, s["organization_id"], data.app_id, data.model_dump(), user_id=s["user_id"])
        except app_briefs.Invalid as error:
            raise HTTPException(422, str(error)) from None


@router.post("/org/app-briefs/{brief_id}/{op}")
@access("admin")
def change_brief(brief_id: UUID, op: Literal["send", "cancel"], request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        if op == "send" and s["role"] != "owner" and c.scalar(
                text("SELECT budget_minor > 0 FROM app_briefs WHERE id=:id AND status='draft'"), {"id": brief_id}):
            raise HTTPException(403, "owner")  # ONE-125: money goes out only when the owner says so
        brief = (app_briefs.send if op == "send" else app_briefs.cancel)(c, s["organization_id"], brief_id,
                                                                          user_id=s["user_id"])
        if brief is None:
            raise HTTPException(409 if c.scalar(text("SELECT 1 FROM app_briefs WHERE id=:id"), {"id": brief_id})
                                else 404, "state")
    return brief


def authenticate(request, scope, bucket, limit=PER_IP_MINUTE):
    """The active app for the request's key with `scope`, else 401 (429 past the per-address limit)."""
    ip = client_ip(request) or "unknown"
    if not _main().allowed((bucket, ip), limit):
        raise HTTPException(429, "Too many requests")
    with _main().engine().connect() as c:
        app = connected_apps.lookup(c, request.headers.get("authorization", ""))
    if app is None or scope not in app["scopes"]:
        LOGGER.info("connected app refused")
        raise HTTPException(401, "Unauthorized")
    return app


def _tasks_app(request: Request):
    # A dependency: the key is checked before the body is read and validated.
    return authenticate(request, "tasks.write", "app-tasks-ip")


async def _task_sync(request: Request, app: Annotated[dict, Depends(_tasks_app)]):
    """Read and validate the body only after the key passed (review #247 L2: a bad key with broken JSON is 401)."""
    try:
        return TaskSync.model_validate_json(await request.body())
    except ValidationError:
        raise HTTPException(422, "Invalid request") from None


@router.post("/ext/v1/tasks/sync")
@access("public")
def sync_tasks(app: Annotated[dict, Depends(_tasks_app)], data: Annotated[TaskSync, Depends(_task_sync)]):
    org = app["organization_id"]
    items = [i.model_dump() for i in data.items]
    with _tx(org) as c:
        try:
            counts = connected_apps.sync(c, org, app, items, complete=data.complete)
        except connected_apps.Invalid as error:
            raise HTTPException(422, str(error)) from None
    return counts


@router.post("/ext/v1/task-decisions/take")
@access("public")
def take_decisions(app: Annotated[dict, Depends(_tasks_app)]):
    """ONE-207: owner decisions made on ONE for this app's items, to carry out in the app."""
    org = app["organization_id"]
    with _tx(org) as c:
        items = app_decisions.take(c, app)
        connected_apps.touch(c, app["app_id"])
    return {"items": items}


async def _decision_body(request: Request, app: Annotated[dict, Depends(_tasks_app)]):
    return await _body(request, DecisionResult)


@router.post("/ext/v1/task-decisions/{decision_id}/result")
@access("public")
def decision_result(decision_id: UUID, app: Annotated[dict, Depends(_tasks_app)],
                    data: Annotated[DecisionResult, Depends(_decision_body)]):
    org = app["organization_id"]
    with _tx(org) as c:
        try:
            status = app_decisions.report(c, org, app, decision_id, data.ok, data.error)
        except app_decisions.Refused as error:
            raise HTTPException(error.status, error.code) from None
    return {"id": str(decision_id), "status": status}


def _briefs_app(request: Request):
    return authenticate(request, "briefs.read", "app-briefs-ip")


def _results_app(request: Request):
    return authenticate(request, "results.write", "app-results-ip")


async def _body(request, model):
    try:
        return model.model_validate_json(await request.body())
    except ValidationError:
        raise HTTPException(422, "Invalid request") from None


async def _accept_body(request: Request, app: Annotated[dict, Depends(_briefs_app)]):
    return await _body(request, BriefAccept)


async def _state_body(request: Request, app: Annotated[dict, Depends(_briefs_app)]):
    return await _body(request, BriefState)


async def _result_body(request: Request, app: Annotated[dict, Depends(_results_app)]):
    return await _body(request, ResultSync)


@router.get("/ext/v1/briefs")
@access("public")
def app_read_briefs(app: Annotated[dict, Depends(_briefs_app)]):
    with _tx(app["organization_id"]) as c:
        return {"briefs": app_briefs.for_app(c, app)}


@router.post("/ext/v1/briefs/{brief_id}/accept")
@access("public")
def app_accept_brief(brief_id: UUID, app: Annotated[dict, Depends(_briefs_app)],
                     data: Annotated[BriefAccept, Depends(_accept_body)]):
    org = app["organization_id"]
    with _tx(org) as c:
        try:
            return {"id": str(brief_id), "status": app_briefs.accept(c, org, app, brief_id, data.app_ref)}
        except app_briefs.Invalid as error:
            code = {"not_found": 404, "conflict": 409}.get(str(error), 422)
            raise HTTPException(code, str(error)) from None


@router.post("/ext/v1/briefs/{brief_id}/state")
@access("public")
def app_brief_state(brief_id: UUID, app: Annotated[dict, Depends(_briefs_app)],
                    data: Annotated[BriefState, Depends(_state_body)]):
    org = app["organization_id"]
    with _tx(org) as c:
        try:
            return {"id": str(brief_id), "state": app_briefs.set_app_state(c, org, app, brief_id, data.state)}
        except app_briefs.Invalid as error:
            code = {"not_found": 404, "conflict": 409}.get(str(error), 422)
            raise HTTPException(code, str(error)) from None


@router.post("/ext/v1/results")
@access("public")
def app_sync_results(app: Annotated[dict, Depends(_results_app)], data: Annotated[ResultSync, Depends(_result_body)]):
    org = app["organization_id"]
    today = _org_today(org)
    with _tx(org) as c:
        try:
            return app_briefs.sync_results(c, org, app, data.months, [i.model_dump() for i in data.items], today)
        except app_briefs.Invalid as error:
            raise HTTPException(422, str(error)) from None


def _content_app(request: Request):
    return authenticate(request, "content.read", "app-content-ip", CONTENT_PER_IP_MINUTE)


async def _content_accept_body(request: Request, app: Annotated[dict, Depends(_content_app)]):
    return await _body(request, BriefAccept)


@router.get("/ext/v1/content-plan")
@access("public")
def app_read_content_plan(app: Annotated[dict, Depends(_content_app)],
                          month: str = Query(min_length=7, max_length=7),
                          channel: Literal["wordpress", "facebook_page", "video", "zalo_oa", "google_business"] = Query()):
    org = app["organization_id"]
    this_month = _org_today(org).replace(day=1)
    try:
        first = content_plan.parse_month(month)
    except ValueError:
        raise HTTPException(422, "month") from None
    if not content_plan.add_months(this_month, -1) <= first <= content_plan.add_months(this_month,
                                                                                         content_plan.MAX_MONTHS_AHEAD):
        raise HTTPException(422, "month")
    with _tx(org) as c:
        items = content_plan.for_app(c, app, first, channel)
        connected_apps.touch(c, app["app_id"])
        return {"month": month, "channel": channel, "items": items}


@router.post("/ext/v1/content-plan/{item_id}/accept")
@access("public")
def app_accept_content(item_id: UUID, app: Annotated[dict, Depends(_content_app)],
                       data: Annotated[BriefAccept, Depends(_content_accept_body)]):
    org = app["organization_id"]
    with _tx(org) as c:
        try:
            status = content_plan.accept(c, org, app, item_id, data.app_ref, connected_apps.EXT_ID_RE)
        except content_plan.Refused as error:
            code = {"not_found": 404, "conflict": 409, "skipped": 409}.get(str(error), 422)
            raise HTTPException(code, str(error)) from None
        connected_apps.touch(c, app["app_id"])
        return {"id": str(item_id), "status": status}


def _app_content_status(item_id, app, data, status, reason=None):
    org = app["organization_id"]
    with _tx(org) as c:
        try:
            status = content_plan.app_set_status(c, org, app, item_id, data.app_ref, status, connected_apps.EXT_ID_RE,
                                                 reason)
        except content_plan.Refused as error:
            code = {"not_found": 404, "owner_skipped": 409}.get(str(error), 422)
            raise HTTPException(code, str(error)) from None
        connected_apps.touch(c, app["app_id"])
        return {"id": str(item_id), "status": status}


async def _content_skip_body(request: Request, app: Annotated[dict, Depends(_content_app)]):
    return await _body(request, ContentSkip)


async def _schedule_body(request: Request, app: Annotated[dict, Depends(_content_app)]):
    return await _body(request, AppSchedule)


@router.post("/ext/v1/schedule")
@access("public")
def app_send_schedule(app: Annotated[dict, Depends(_content_app)], data: Annotated[AppSchedule, Depends(_schedule_body)]):
    """ONE-240: the posts the app planned by itself for the coming days, and the channels closed to ONE's work. Replaces
    what the app sent before."""
    org = app["organization_id"]
    if abs((data.start - _org_today(org)).days) > 1:
        raise HTTPException(422, "from")
    with _tx(org) as c:
        try:
            stored = app_schedule.record(c, org, app["app_id"], data.start, data.days,
                                         [i.model_dump() for i in data.items], data.off)
        except app_schedule.Invalid as error:
            raise HTTPException(422, str(error)) from None
        connected_apps.touch(c, app["app_id"])
        return {"stored": stored}


async def _content_posted_body(request: Request, app: Annotated[dict, Depends(_content_app)]):
    return await _body(request, ContentPosted)


@router.post("/ext/v1/content-plan/{item_id}/posted")
@access("public")
def app_posted_content(item_id: UUID, app: Annotated[dict, Depends(_content_app)],
                       data: Annotated[ContentPosted, Depends(_content_posted_body)]):
    org = app["organization_id"]
    with _tx(org) as c:
        try:
            posted_at = content_plan.mark_posted(c, org, app, item_id, data.app_ref, data.url,
                                                 connected_apps.EXT_ID_RE)
        except content_plan.Refused as error:
            code = {"not_found": 404, "skipped": 409}.get(str(error), 422)
            raise HTTPException(code, str(error)) from None
        connected_apps.touch(c, app["app_id"])
        return {"id": str(item_id), "posted_at": posted_at.isoformat()}


async def _stats_body(request: Request, app: Annotated[dict, Depends(_results_app)]):
    return await _body(request, PlanStats)


async def _note_body(request: Request, app: Annotated[dict, Depends(_results_app)]):
    return await _body(request, AppNote)


@router.post("/ext/v1/notes")
@access("public")
def app_note(app: Annotated[dict, Depends(_results_app)], data: Annotated[AppNote, Depends(_note_body)]):
    org = app["organization_id"]
    today = _org_today(org)
    with _tx(org) as c:
        try:
            out = app_notes.record(c, org, app, data.kind, data.period, data.text, today)
        except app_notes.Refused as error:
            raise HTTPException(422, str(error)) from None
        connected_apps.touch(c, app["app_id"])
        return out


@router.post("/ext/v1/content-plan/stats")
@access("public")
def app_plan_stats(app: Annotated[dict, Depends(_results_app)], data: Annotated[PlanStats, Depends(_stats_body)]):
    org = app["organization_id"]
    today = _org_today(org)
    with _tx(org) as c:
        try:
            saved, ignored = plan_daily.record(c, org, app, data.day, today, data.items)
        except plan_daily.Refused as error:
            raise HTTPException(422, str(error)) from None
        connected_apps.touch(c, app["app_id"])
        return {"day": data.day.isoformat(), "saved": saved, "ignored": ignored}


@router.post("/ext/v1/content-plan/{item_id}/skip")
@access("public")
def app_skip_content(item_id: UUID, app: Annotated[dict, Depends(_content_app)],
                     data: Annotated[ContentSkip, Depends(_content_skip_body)]):
    return _app_content_status(item_id, app, data, "skipped", data.reason)


@router.post("/ext/v1/content-plan/{item_id}/unskip")
@access("public")
def app_unskip_content(item_id: UUID, app: Annotated[dict, Depends(_content_app)],
                       data: Annotated[BriefAccept, Depends(_content_accept_body)]):
    return _app_content_status(item_id, app, data, "planned")


def _inquiries_app(request: Request):
    return authenticate(request, "inquiries.write", "app-inquiries-ip")


async def _inquiry_body(request: Request, app: Annotated[dict, Depends(_inquiries_app)]):
    return await _body(request, InquirySync)


@router.post("/ext/v1/inquiries")
@access("public")
def app_send_inquiries(app: Annotated[dict, Depends(_inquiries_app)],
                       data: Annotated[InquirySync, Depends(_inquiry_body)]):
    org = app["organization_id"]
    with _tx(org) as c:
        try:
            counts = app_inquiries.record(c, org, app, [i.model_dump() for i in data.items])
        except app_inquiries.Invalid as error:
            raise HTTPException(422, str(error)) from None
        connected_apps.touch(c, app["app_id"])
    return counts


# ---- ONE-153: messages the owner approved, sent by the app (scope messages.send) ---------------------------------

class OutboxResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    result: Literal[app_outbox.RESULTS]
    app_ref: str | None = Field(default=None, max_length=60)
    reason: Literal[tuple(app_outbox.SKIPS)] | None = None

    @model_validator(mode="after")
    def _why(self):
        if (self.result == "skipped") != (self.reason is not None):
            raise ValueError("reason")
        return self


class OutboxTake(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(default=app_outbox.TAKE, ge=0, le=1000)  # the app's room left today; TAKE a call at most


def _sender_app(request: Request):
    return authenticate(request, "messages.send", "app-outbox-ip")


async def _outbox_body(request: Request, app: Annotated[dict, Depends(_sender_app)]):
    return await _body(request, OutboxResult)


async def _take_body(request: Request, app: Annotated[dict, Depends(_sender_app)]):
    return await _body(request, OutboxTake) if await request.body() else OutboxTake()


@router.post("/ext/v1/outbox/take")
@access("public")
def app_take_outbox(app: Annotated[dict, Depends(_sender_app)], data: Annotated[OutboxTake, Depends(_take_body)]):
    """Messages to send now. Each item: id, customer_code, kind, text. Send each id at most once. POST because taking
    marks the messages claimed (review #324 I3)."""
    org = app["organization_id"]
    with _tx(org) as c:
        items = app_outbox.take(c, app["app_id"], limit=data.limit)
        connected_apps.touch(c, app["app_id"])
    return {"items": items}


class Reaction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    kind: Literal[tuple(app_outbox.REACTIONS)]


class Reactions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[Reaction] = Field(max_length=50)


async def _reactions_body(request: Request, app: Annotated[dict, Depends(_sender_app)]):
    return await _body(request, Reactions)


@router.post("/ext/v1/outbox/reactions")
@access("public")
def app_outbox_reactions(app: Annotated[dict, Depends(_sender_app)], data: Annotated[Reactions, Depends(_reactions_body)]):
    """ONE-225: customers who complained or asked for no more messages after a message of ONE. The app calls this before
    every take, with an empty list when there is nothing: without a recent call no rule of the owner sends."""
    org = app["organization_id"]
    with _tx(org) as c:
        return {"recorded": app_outbox.record_reactions(c, org, app["app_id"], [i.model_dump() for i in data.items])}


@router.post("/ext/v1/outbox/{outbox_id}/result")
@access("public")
def app_outbox_result(outbox_id: UUID, app: Annotated[dict, Depends(_sender_app)],
                      data: Annotated[OutboxResult, Depends(_outbox_body)]):
    org = app["organization_id"]
    try:
        with _tx(org) as c:
            return {"status": app_outbox.report(c, org, app["app_id"], outbox_id, data.result, data.app_ref,
                                                   data.reason)}
    except app_outbox.OutboxError as e:
        raise HTTPException(404 if e.code == "not_found" else 409, e.code) from None


# ---- ONE-164: review asks after a repair, sent by the sales app as ZNS (scope messages.send) ---------------------

class FollowupResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    result: Literal[tuple(review_asks.ZNS_RESULTS)]


async def _followup_body(request: Request, app: Annotated[dict, Depends(_sender_app)]):
    return await _body(request, FollowupResult)


@router.post("/ext/v1/followups/take")
@access("public")
def app_take_followups(app: Annotated[dict, Depends(_sender_app)]):
    """Customers ONE picked for the ZNS "Hỏi thăm sau sửa chữa và mời đánh giá". Each item: id, customer_code,
    ticket_external_id, completed_at; each id is handed out once. {"paused": true} while the owner pauses the kind."""
    org = app["organization_id"]
    with _tx(org) as c:
        items = review_asks.take_followups(c, app["app_id"])
        connected_apps.touch(c, app["app_id"])
    return {"paused": True, "items": []} if items is None else {"paused": False, "items": items}


@router.post("/ext/v1/followups/{ask_id}/result")
@access("public")
def app_followup_result(ask_id: UUID, app: Annotated[dict, Depends(_sender_app)],
                        data: Annotated[FollowupResult, Depends(_followup_body)]):
    org = app["organization_id"]
    try:
        with _tx(org) as c:
            return {"status": review_asks.report_followup(c, org, app["app_id"], ask_id, data.result)}
    except review_asks.Invalid as e:
        raise HTTPException(404 if str(e) == "not_found" else 409, str(e)) from None


# ---- ONE-158: the owner's morning brief, read by the sales app to send to the owner's Zalo (scope reports.read) ---

def _reports_app(request: Request):
    return authenticate(request, "reports.read", "app-reports-ip")


@router.get("/ext/v1/morning-brief")
@access("public")
def app_morning_brief(app: Annotated[dict, Depends(_reports_app)]):
    """Today's stored morning brief (Vietnam day, written at 07:45) as one Zalo text; 404 not_ready before that.
    Read-only: the app sends it to the company's own directors, never to a customer."""
    org = app["organization_id"]
    day = briefing.now_vn().astimezone(ZoneInfo(briefing.TZ)).date()
    with _tx(org) as c:
        row = briefing.latest(c, "morning", day)
        connected_apps.touch(c, app["app_id"])
    if row is None:
        raise HTTPException(404, "not_ready")
    document = row["document"] if isinstance(row["document"], dict) else json.loads(row["document"])
    return {"day": day.isoformat(), "text": briefing.zalo_text(document)}


@router.get("/ext/v1/health-alert")
@access("public")
def app_health_alert(app: Annotated[dict, Depends(_reports_app)]):
    """ONE-220: what is broken in ONE now, for the sales app to tell the company's own directors on Zalo. The app also
    speaks up when ONE does not answer at all. Read-only; [] when nothing urgent is wrong."""
    with _tx(app["organization_id"]) as c:
        connected_apps.touch(c, app["app_id"])
        return {"problems": system_health.urgent(c)}



@router.get("/ext/v1/plan-alert")
@access("public")
def app_plan_alert(app: Annotated[dict, Depends(_reports_app)]):
    """ONE-240: the plans that wait for the owner, for the sales app to tell the company's own directors on Zalo (once
    per key; a second key on the last day). Counts only; approving stays on ONE."""
    with _tx(app["organization_id"]) as c:
        connected_apps.touch(c, app["app_id"])
        return {"plans": action_plans.alerts(c)}


# ---- ONE-204: the targets ONE shared among the sales people, read by the sales app (scope targets.read) ------------

def _targets_app(request: Request):
    return authenticate(request, "targets.read", "app-targets-ip")


@router.get("/ext/v1/staff-targets")
@access("public")
def app_staff_targets(app: Annotated[dict, Depends(_targets_app)],
                      month: Annotated[str, Query(pattern=r"^20[0-9]{2}-(0[1-9]|1[0-2])$")]):
    """Each person's targets of `month` by seller code (ADR-0009 D4 chỗ 1: ONE splits, the sales app writes them in its
    own KPI table). Read-only; no name or e-mail."""
    org = app["organization_id"]
    first = date(int(month[:4]), int(month[5:]), 1)
    with _tx(org) as c:
        items = staff_targets.for_app(c, first)
        connected_apps.touch(c, app["app_id"])
    return {"month": month, "items": items}


# ---- ONE-160: Google reviews the marketing app reads, and the replies the owner approved (reviews.write/.reply) ------

class AppReview(BaseModel):
    """One Google review as the app read it. The reviewer's name and photo are not accepted (extra fields refused)."""
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,200}$")
    location: str = Field(pattern=r"^accounts/[0-9]{1,30}/locations/[0-9]{1,30}$", max_length=80)
    rating: StrictInt = Field(ge=1, le=5)
    comment: str | None = Field(default=None, max_length=app_reviews.MAX_COMMENT)
    created_at: AwareDatetime
    replied: bool = False
    replied_at: AwareDatetime | None = None
    reply_state: Literal["PENDING", "APPROVED", "REJECTED"] | None = None


class ReviewSync(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[AppReview] = Field(max_length=app_reviews.MAX_ITEMS)


class ReplyResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    result: Literal[app_reviews.RESULTS]
    error: str | None = Field(default=None, pattern=r"^[a-z0-9_]{1,40}$")


def _reviews_app(request: Request):
    return authenticate(request, "reviews.write", "app-reviews-ip")


def _replier_app(request: Request):
    return authenticate(request, "reviews.reply", "app-replies-ip")


async def _review_body(request: Request, app: Annotated[dict, Depends(_reviews_app)]):
    return await _body(request, ReviewSync)


async def _reply_result_body(request: Request, app: Annotated[dict, Depends(_replier_app)]):
    return await _body(request, ReplyResult)


@router.post("/ext/v1/reviews")
@access("public")
def app_send_reviews(app: Annotated[dict, Depends(_reviews_app)], data: Annotated[ReviewSync, Depends(_review_body)]):
    org = app["organization_id"]
    with _tx(org) as c:
        try:
            counts = app_reviews.record(c, org, app, [i.model_dump() for i in data.items])
        except app_reviews.ReplyError as error:
            raise HTTPException(422, error.code) from None
        connected_apps.touch(c, app["app_id"])
    return counts


@router.post("/ext/v1/review-replies/take")
@access("public")
def app_take_review_replies(app: Annotated[dict, Depends(_replier_app)]):
    """Replies to post now. Each item: id, review_id (Google's), location, text. Post with updateReply (a second
    post of the same id replaces the reply with the same text), then report the result."""
    org = app["organization_id"]
    with _tx(org) as c:
        items = app_reviews.take(c, app["app_id"])
        connected_apps.touch(c, app["app_id"])
    return {"items": items}


@router.post("/ext/v1/review-replies/{reply_id}/result")
@access("public")
def app_review_reply_result(reply_id: UUID, app: Annotated[dict, Depends(_replier_app)],
                            data: Annotated[ReplyResult, Depends(_reply_result_body)]):
    org = app["organization_id"]
    try:
        with _tx(org) as c:
            return {"status": app_reviews.report(c, org, app["app_id"], reply_id, data.result, data.error)}
    except app_reviews.ReplyError as e:
        raise HTTPException(404 if e.code == "not_found" else 409, e.code) from None

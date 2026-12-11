"""HTTP routes of Google Ads plans (ONE-102, DATA-CONTRACT §82). Nothing here calls Google or spends money.

- GET /org/ad-plans/suggest: admin+, a draft from the shop's data (not saved).
- POST /org/ad-plans: admin+ saves a plan; the owner's approval case opens.
- GET /org/ad-plans: admin+ list with spend so far, and the monthly report (spend vs new customers from Google Ads).
- POST /org/ad-plans/{id}/decide: OWNER ONLY, approve (cap = daily × days) or reject (reason).
- POST /org/ad-plans/{id}/status: admin+, running (created in Google Ads) or stopped.
- POST /org/ad-plans/{id}/spend: admin+, one week's spend from Google Ads.
"""
from datetime import date
from typing import Literal
from uuid import UUID

import ads
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

router = APIRouter()
CODES = {"not_found": 404, "final": 409, "not_approved": 409, "not_running": 409}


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


def _fail(error):
    code = str(error)
    raise HTTPException(CODES.get(code, 422), code) from None


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    area: str = Field(default="", max_length=100)
    keywords: list[str] = Field(min_length=1, max_length=ads.MAX_KEYWORDS)
    headlines: list[str] = Field(min_length=3, max_length=15)
    descriptions: list[str] = Field(min_length=2, max_length=4)
    landing_url: str = Field(max_length=300)
    daily_budget_minor: int
    days: int


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approve", "reject"]
    note: str = Field(default="", max_length=300)


class Status(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["running", "stopped"]


class Spend(BaseModel):
    model_config = ConfigDict(extra="forbid")
    week_start: date
    spend_minor: int = Field(ge=0, le=10_000_000_000)
    clicks: int = Field(default=0, ge=0, le=100_000_000)
    impressions: int = Field(default=0, ge=0, le=1_000_000_000)


def _row(r):
    out = dict(r)
    for k in ("id", "decided_by", "created_by"):
        if out.get(k) is not None:
            out[k] = str(out[k])
    return out


@router.get("/org/ad-plans/suggest")
@access("admin")
def suggest_plan(request: Request):
    with _tx(request.state.session["organization_id"]) as c:
        try:
            return ads.suggest(c)
        except ads.Invalid as error:  # a draft is a help: never a 500
            _fail(error)


@router.post("/org/ad-plans", status_code=201)
@access("admin")
def create_plan(data: Plan, request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        try:
            plan_id, case_id = ads.create(c, s["organization_id"], s["user_id"], data.model_dump())
        except ads.Invalid as error:
            _fail(error)
    return {"id": str(plan_id), "case_id": str(case_id), "cap_minor": data.daily_budget_minor * data.days}


@router.get("/org/ad-plans")
@access("admin")
def list_plans(request: Request):
    with _tx(request.state.session["organization_id"]) as c:
        rows = c.execute(text("""SELECT p.id, p.name, p.area, p.keywords, p.headlines, p.descriptions, p.landing_url,
            p.daily_budget_minor, p.days, p.status, p.decided_at, p.decision_note, p.approved_cap_minor, p.started_on,
            p.stopped_on, p.created_at, coalesce(sp.spent, 0) AS spent_minor, coalesce(sp.clicks, 0) AS clicks,
            sp.last_week
          FROM ad_plans p LEFT JOIN (SELECT plan_id, sum(spend_minor) AS spent, sum(clicks) AS clicks,
            max(week_start) AS last_week FROM ad_spend GROUP BY plan_id) sp ON sp.plan_id = p.id
          ORDER BY p.created_at DESC LIMIT :limit"""), {"limit": ads.MAX_LIST}).mappings().all()
        report = ads.report(c)
    plans = []
    for r in rows:
        item = _row(r)
        item["spent_minor"], item["clicks"] = int(item["spent_minor"]), int(item["clicks"])
        item["over_cap"] = item["approved_cap_minor"] is not None and item["spent_minor"] > item["approved_cap_minor"]
        plans.append(item)
    return {"plans": plans, "report": report}


@router.post("/org/ad-plans/{plan_id}/decide")
@access("owner")
def decide_plan(plan_id: UUID, data: Decision, request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        try:
            cap = ads.decide(c, s["organization_id"], plan_id, s["user_id"], data.decision, data.note)
        except ads.Invalid as error:
            _fail(error)
    return {"id": str(plan_id), "decision": data.decision, "cap_minor": cap}


@router.post("/org/ad-plans/{plan_id}/status")
@access("admin")
def plan_status(plan_id: UUID, data: Status, request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        try:
            ads.set_status(c, s["organization_id"], plan_id, s["user_id"], data.status)
        except ads.Invalid as error:
            _fail(error)
    return {"id": str(plan_id), "status": data.status}


@router.post("/org/ad-plans/{plan_id}/spend")
@access("admin")
def plan_spend(plan_id: UUID, data: Spend, request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        try:
            result = ads.record_spend(c, s["organization_id"], plan_id, s["user_id"], data.week_start,
                                      data.spend_minor, data.clicks, data.impressions)
        except ads.Invalid as error:
            _fail(error)
    return {"id": str(plan_id)} | result

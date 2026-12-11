"""Monthly goals and department KPIs over HTTP (ONE-079, ADR-0007 D4, C02).

Reading is admin+ (sales and debt figures). Setting a goal, a KPI target or running the CEO split is owner only:
goals belong to the owner (D4) and an agent never changes them. Notes are masked like support messages; audit
metadata holds keys and amounts only.
"""
from typing import Literal

import biz_metrics
import kpis
import staff_targets
import support
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from tenant import TenantContext, tenant_transaction

router = APIRouter(prefix="/org/goals")
MONTH = r"^\d{4}-\d{2}$"


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _engine():
    from main import engine  # imported late: main includes this router
    return engine()


class GoalSet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: Literal[tuple(kpis.GOALS)]
    target_minor: int = Field(ge=0, le=kpis.MAX_MINOR)
    note: str = Field(default="", max_length=300)


class TargetSet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: Literal[tuple(k.key for k in kpis.CATALOG)]
    target: int = Field(ge=0, le=kpis.MAX_MINOR)


def _refuse(error):
    raise HTTPException({"month": 422, "no_goals": 409}.get(error.code, 422), error.code)


def _month(raw, today, *, write):
    try:
        month = kpis.parse_month(raw)
        kpis.check_month(month, today, write=write)
    except kpis.KpiError as e:
        _refuse(e)
    return month


def _today(org):
    with biz_metrics.snapshot_transaction(_engine(), TenantContext(org)) as c:
        return kpis.today_in(biz_metrics._timezone(c))


@router.get("/{month}")
@access("admin")
def get_month(month: str, request: Request):
    org = request.state.session["organization_id"]
    with biz_metrics.snapshot_transaction(_engine(), TenantContext(org)) as c:
        today = kpis.today_in(biz_metrics._timezone(c))
        return kpis.build(c, org, _month(month, today, write=False), today)


@router.post("/{month}/goal")
@access("owner")
def set_goal(month: str, data: GoalSet, request: Request):
    s = request.state.session
    org = s["organization_id"]
    m = _month(month, _today(org), write=True)
    note, _ = support.mask(data.note)
    with tenant_transaction(_engine(), TenantContext(org)) as c:
        kpis.set_goal(c, org, m, data.key, data.target_minor, " ".join(note.split()), actor_id=s["user_id"],
                      request=request)
    return {"month": month, "key": data.key, "target_minor": data.target_minor}


@router.post("/{month}/target")
@access("owner")
def set_target(month: str, data: TargetSet, request: Request):
    s = request.state.session
    org = s["organization_id"]
    m = _month(month, _today(org), write=True)
    with tenant_transaction(_engine(), TenantContext(org)) as c:
        kpis.set_target(c, org, m, data.key, data.target, actor_id=s["user_id"], request=request)
    return {"month": month, "key": data.key, "target": data.target}


@router.post("/{month}/split")
@access("owner")
def split(month: str, request: Request):
    """CEO split: formula targets from the owner's goals and the three previous months, then each person's share of
    the sales targets (ONE-120)."""
    s = request.state.session
    org = s["organization_id"]
    with biz_metrics.snapshot_transaction(_engine(), TenantContext(org)) as c:
        m = _month(month, kpis.today_in(biz_metrics._timezone(c)), write=True)
        base = kpis.baseline(c, org, m)
        sellers = staff_targets.history(c, m, biz_metrics._timezone(c))
    with tenant_transaction(_engine(), TenantContext(org)) as c:
        try:
            written, kept, skipped = kpis.split(c, org, m, base, actor_id=s["user_id"], request=request)
        except kpis.KpiError as e:
            _refuse(e)
        # ONE-120: the sales targets go on to each person of the sales department.
        people = staff_targets.split(c, org, m, sellers, actor_id=s["user_id"], request=request)
    return {"month": month, "written": written, "kept_owner": kept, "skipped": skipped, "baseline": base,
            "people": people}

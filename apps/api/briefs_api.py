"""The CEO's daily briefs over HTTP (ONE-082, ADR-0007 C04 PR1). Admin+ (sales, debt and case figures).

GET /org/briefs?kind=morning|evening[&day=YYYY-MM-DD]: the stored brief (latest, or of that day), the days
that have one, and the CEO agent's latest summary of that brief (ONE-083; words only, no figures) or null. GET /org/briefs/live/{kind}: the same brief computed now, not stored (to check figures during the
day). Read-only; nothing is sent outside and no model is called.
"""
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request

import biz_metrics
import briefing
import ceo_brief
from tenant import TenantContext

router = APIRouter(prefix="/org/briefs")


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _engine():
    from main import engine  # imported late: main includes this router
    return engine()


@router.get("")
@access("admin")
def get_brief(request: Request, kind: Literal[tuple(briefing.KINDS)] = "morning",
              day: Annotated[date | None, Query()] = None):
    org = request.state.session["organization_id"]
    with biz_metrics.snapshot_transaction(_engine(), TenantContext(org)) as c:
        row = briefing.latest(c, kind, day)
        available = briefing.days(c)
        summary = ceo_brief.latest_summary(c, kind, row["day"]) if row else None
    if row is None:
        return {"brief": None, "days": available, "summary": None}
    return {"brief": row["document"] | {"stored_at": row["created_at"].isoformat()}, "days": available,
            "summary": summary}


@router.get("/live/{kind}")
@access("admin")
def live_brief(kind: str, request: Request):
    if kind not in briefing.KINDS:
        raise HTTPException(422, "kind")
    org = request.state.session["organization_id"]
    with biz_metrics.snapshot_transaction(_engine(), TenantContext(org)) as c:
        return {"brief": briefing.build(c, org, kind, briefing.now_vn().date()) | {"live": True}}

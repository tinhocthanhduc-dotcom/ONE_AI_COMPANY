"""ONE-239 (ADR-0010 luật 3): the one gate between ONE's plans and the department apps (DATA-CONTRACT §161).

ONE reads, analyses and proposes; the apps run on their own. What ONE plans by itself for an app (the month plan's
content items and people's sales targets, the weekly top-up's items) is written as a proposal: content items with status
'proposed', targets tied to the plan. The apps read neither. The owner opens the plan, unticks the lines he does not
want and approves; only then the rest becomes visible to the apps. A plan he refuses, or does not answer by
`expires_on`, is void: its items are skipped, its targets withdrawn, and nothing of it is ever handed over.

What a person does in ONE (making a plan, changing the pace, setting a target, sending a campaign or a message) is that
person's own decision and goes the way it always did.

GET lists the waiting plans and the last decided ones (admin and up); POST decides (owner only).
"""
from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import app_schedule
import audit
import biz_metrics
import cases
import process_switches
import processes
import staff_targets
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

router = APIRouter()
PROCESS_OF = {"month": "month_plan", "topup": "topup_plan"}
SUBJECT = "auto_plan"
MAX_ITEMS = 500  # a month holds at most about 150 items
RECENT = 10


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _engine():
    from main import engine  # imported late: main includes this router
    return engine()


# ---- the worker's side -------------------------------------------------------------------------------------------

def start(c, org, kind, period_start, expires_on):
    """The id of the pending plan of this period; None when that plan is decided already. A pass that died half way finds
    the same plan again, unless the owner answered it (or it ran out) in the meantime: then nothing is added to it."""
    c.execute(text("""INSERT INTO action_plans(id, organization_id, kind, period_start, expires_on)
      VALUES (:id, :org, :k, :p, :e) ON CONFLICT (organization_id, kind, period_start) DO NOTHING"""),
              {"id": uuid4(), "org": org, "k": kind, "p": period_start, "e": expires_on})
    return c.scalar(text("SELECT id FROM action_plans WHERE kind = :k AND period_start = :p AND status = 'pending'"),
                    {"k": kind, "p": period_start})


def counts(c, plan_id):
    """(content items, people's targets) of the plan that wait for the owner."""
    return tuple(c.execute(text("""SELECT
        (SELECT count(*) FROM content_plan_items WHERE action_plan_id = :id AND status = 'proposed'),
        (SELECT count(*) FROM staff_targets WHERE action_plan_id = :id AND source = 'formula'
          AND NOT (basis->>'rule' IN ('unset', 'left')))"""), {"id": plan_id}).one())


def close_if_empty(c, plan_id):
    """A plan with nothing for the apps needs no approval. True when it was closed."""
    if any(counts(c, plan_id)):
        return False
    c.execute(text("UPDATE action_plans SET status = 'empty', decided_at = now() WHERE id = :id AND status = 'pending'"),
              {"id": plan_id})
    return True


def expire(engine, org, now=None):
    """Void the plans not answered by their last day. Returns how many."""
    with tenant_transaction(engine, TenantContext(org)) as c:
        today = _today(c, now)
        ids = c.execute(text("""SELECT id FROM action_plans WHERE status = 'pending' AND expires_on < :today
          ORDER BY id FOR UPDATE"""), {"today": today}).scalars().all()
        for plan_id in ids:
            c.execute(text("UPDATE action_plans SET status = 'expired', decided_at = now() WHERE id = :id"), {"id": plan_id})
            dropped = _void(c, plan_id)
            _close_case(c, org, plan_id, None, "Quá hạn duyệt: kế hoạch hết hiệu lực, không giao app việc nào.", "not_needed")
            audit.record(c, org, "action_plan.expire", actor_type="system", target_type="action_plan", target_id=plan_id,
                         metadata={"items_dropped": dropped})
        return len(ids)


def _today(c, now=None):
    tz = ZoneInfo(biz_metrics._timezone(c))
    return (now or datetime.now(tz)).astimezone(tz).date()


def _skip(c, where, params):
    return c.execute(text(f"""UPDATE content_plan_items SET status = 'skipped', broadcast = false, updated_at = now()
      WHERE action_plan_id = :id AND status = 'proposed' {where}"""), params).rowcount


def _void(c, plan_id):
    dropped = _skip(c, "", {"id": plan_id})
    staff_targets.withdraw_plan(c, plan_id)
    return dropped


def _close_case(c, org, plan_id, user_id, note, outcome):
    row = c.execute(text("""SELECT * FROM cases WHERE process_key = ANY(:p) AND subject_type = :s AND subject_ref = :r
      AND status = 'open' FOR UPDATE"""), {"p": list(PROCESS_OF.values()), "s": SUBJECT, "r": str(plan_id)}).mappings().first()
    if row is not None:
        cases.advance(c, org, row, processes.DONE, actor_type="user" if user_id else "system", actor_id=user_id,
                      note=note, outcome_code=outcome)


# ---- the owner's side --------------------------------------------------------------------------------------------

def waiting(c):
    """How many plans wait for the owner (morning page, brief)."""
    return int(c.scalar(text("SELECT count(*) FROM action_plans WHERE status = 'pending'")))


def alerts(c, now=None):
    """[{key, text}]: a reminder per waiting plan, and another one on its last day (ONE-240; the app sends each key once)."""
    today, out = _today(c, now), []
    for r in c.execute(text("""SELECT id, kind, period_start, expires_on FROM action_plans
      WHERE status = 'pending' AND expires_on >= :t ORDER BY expires_on, id"""), {"t": today}).all():
        items, targets = counts(c, r.id)
        if not items and not targets:
            continue
        last = r.expires_on == today
        name = (f"Kế hoạch tháng {r.period_start:%m/%Y}" if r.kind == "month"
                else f"Kế hoạch giao bù tuần {r.period_start:%d/%m}")
        what = " và ".join([f"{items} mục nội dung"] * bool(items) + ["chỉ tiêu nhân viên"] * bool(targets))
        until = ("HÔM NAY là hạn duyệt cuối, không duyệt thì kế hoạch tự bỏ" if last
                 else f"hạn duyệt {r.expires_on:%d/%m}")
        out.append({"key": f"plan:{r.id}" + (":last" if last else ""), "text": f"{name}: {what}, {until}"})
    return out


def _plan(row):
    return {"id": str(row["id"]), "kind": row["kind"], "period_start": row["period_start"].isoformat(),
            "expires_on": row["expires_on"].isoformat(), "status": row["status"], "with_targets": row["with_targets"],
            "decided_at": row["decided_at"], "created_at": row["created_at"]}


def build(c):
    """{pending: [plan + items + targets], recent: [plan + handed, dropped]}."""
    pending, recent, own = [], [], app_schedule.ahead(c)
    for row in c.execute(text("""SELECT * FROM action_plans WHERE status = 'pending' ORDER BY expires_on, id""")).mappings():
        items = c.execute(text("""SELECT id, planned_on, channel, topic, keyword, product, key_message, broadcast
          FROM content_plan_items WHERE action_plan_id = :id AND status = 'proposed' ORDER BY planned_on, channel, id"""),
                          {"id": row["id"]}).mappings()
        pending.append(_plan(row) | {
            "items": [dict(i) | {"id": str(i["id"]), "planned_on": i["planned_on"].isoformat(),
                                 "clash": own.clash(i["channel"], i["planned_on"])} for i in items],
            "targets": staff_targets.of_plan(c, row["id"])})
    for row in c.execute(text("""SELECT p.*,
          (SELECT count(*) FROM content_plan_items i WHERE i.action_plan_id = p.id AND i.status = 'planned') AS handed,
          (SELECT count(*) FROM content_plan_items i WHERE i.action_plan_id = p.id AND i.status = 'skipped'
            AND NOT i.skipped_by_app) AS dropped,
          (SELECT coalesce(jsonb_object_agg(w.why, w.n), '{}'::jsonb) FROM (
            SELECT coalesce(i.skip_reason, 'other') AS why, count(*) AS n FROM content_plan_items i
            WHERE i.action_plan_id = p.id AND i.skipped_by_app GROUP BY 1) w) AS app_dropped
        FROM action_plans p WHERE p.status NOT IN ('pending', 'empty') ORDER BY p.decided_at DESC, p.id LIMIT :n"""),
                         {"n": RECENT}).mappings():
        recent.append(_plan(row) | {"handed": int(row["handed"]), "dropped": int(row["dropped"]),
                                    "app_dropped": row["app_dropped"]})
    return {"pending": pending, "recent": recent}


class Refused(Exception):
    """'not_found', 'closed' (decided already), 'expired' (its last day passed), 'nothing' (no line left to approve)."""


def decide(c, org, plan_id, decision, *, items=(), targets=False, user_id, request=None, now=None):
    """The owner's answer to a waiting plan. approve: the ticked `items` (and the people's `targets`) go to the apps, the
    others and those whose day has passed are skipped. reject: nothing does."""
    row = c.execute(text("SELECT * FROM action_plans WHERE id = :id FOR UPDATE"), {"id": plan_id}).mappings().first()
    if row is None:
        raise Refused("not_found")
    if row["status"] != "pending":
        raise Refused("closed")
    today = _today(c, now)
    if row["expires_on"] < today:
        raise Refused("expired")  # the worker voids it on its next pass
    handed = 0
    with_targets = bool(targets) and counts(c, plan_id)[1] > 0
    if decision == "approve":
        handed = c.execute(text("""UPDATE content_plan_items SET status = 'planned', updated_at = now()
          WHERE action_plan_id = :id AND status = 'proposed' AND planned_on >= :today
            AND id = ANY(CAST(:items AS uuid[]))"""),
                           {"id": plan_id, "today": today, "items": [str(i) for i in items]}).rowcount
        if not handed and not with_targets:
            raise Refused("nothing")
        dropped = _skip(c, "", {"id": plan_id})
        if not with_targets:
            staff_targets.withdraw_plan(c, plan_id)
    else:
        with_targets = False
        dropped = _void(c, plan_id)
    c.execute(text("""UPDATE action_plans SET status = :s, with_targets = :t, decided_by = :u, decided_at = now()
      WHERE id = :id"""), {"s": "approved" if decision == "approve" else "rejected", "t": with_targets, "u": user_id,
                           "id": plan_id})
    note = (f"Đã duyệt: giao app {handed} mục nội dung" + (", chỉ tiêu nhân viên" if with_targets else "")
            + (f"; bỏ {dropped} mục." if dropped else ".")) if decision == "approve" else "Chủ không duyệt: không giao app việc nào."
    _close_case(c, org, plan_id, user_id, note, "completed" if decision == "approve" else "not_needed")
    audit.record(c, org, f"action_plan.{decision}", actor_id=user_id, target_type="action_plan", target_id=plan_id,
                 request=request, metadata={"kind": row["kind"], "period": row["period_start"].isoformat(),
                                            "items": handed, "items_dropped": dropped, "targets": with_targets})
    return {"status": "approved" if decision == "approve" else "rejected", "items": handed, "dropped": dropped,
            "targets": with_targets}


class Decide(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approve", "reject"]
    items: list[UUID] = Field(default_factory=list, max_length=MAX_ITEMS)
    targets: bool = False


@router.get("/org/action-plans")
@access("admin")
def list_plans(request: Request):
    with biz_metrics.snapshot_transaction(_engine(), TenantContext(request.state.session["organization_id"])) as c:
        return build(c) | {"auto_plan": process_switches.on(c, process_switches.AUTO_PLAN)}


@router.post("/org/action-plans/{plan_id}/decide")
@access("owner")
def decide_plan(plan_id: UUID, data: Decide, request: Request):
    s = request.state.session
    org = s["organization_id"]
    try:
        with tenant_transaction(_engine(), TenantContext(org)) as c:
            return decide(c, org, plan_id, data.decision, items=data.items, targets=data.targets, user_id=s["user_id"],
                          request=request)
    except Refused as error:
        code = str(error)
        raise HTTPException({"not_found": 404, "nothing": 422}.get(code, 409), code) from None

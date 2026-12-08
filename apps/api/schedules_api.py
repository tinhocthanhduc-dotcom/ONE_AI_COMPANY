"""HTTP API of agent schedules (ONE-039). Read and write: admin and above.

A schedule only creates internal tasks when it fires (scheduler.py); no route here runs an agent, sends,
pays or requests an approval.
"""
import json
from typing import Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import audit
import scheduler
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

router = APIRouter(prefix="/org/schedules")
COLUMNS = """id, kind, agent_id, title, input, period, cadence, weekday, month_day, hour, minute, status, next_run_at,
  last_run_at, last_task_id, last_outcome, created_by, version, created_at, updated_at"""


def access(role):
    # Same marker main.access sets; the security middleware enforces it before the route runs.
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _engine():
    from main import engine  # imported late: main adds these routes
    return engine()


def _tx(org):
    return tenant_transaction(_engine(), TenantContext(org))


def _view(row, tz):
    item = dict(row)
    item["when"] = scheduler.describe(row, tz)
    item["timezone"] = tz
    item["next_run_local"] = row["next_run_at"].astimezone(ZoneInfo(tz)).isoformat() if row["next_run_at"] else None
    return item


ACTIONS = {"active": "resume", "paused": "pause", "deleted": "delete"}


class StatusChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["active", "paused", "deleted"]


@router.get("")
@access("admin")
def list_schedules(request: Request):
    org = request.state.session["organization_id"]
    with _tx(org) as c:
        tz = scheduler.timezone(c)
        rows = c.execute(text(f"""SELECT {COLUMNS} FROM agent_schedules WHERE status <> 'deleted'
          ORDER BY created_at, id""")).mappings().all()
        return [_view(r, tz) for r in rows]


@router.post("", status_code=201)
@access("admin")
def create_schedule(body: dict, request: Request):
    try:
        data = scheduler.ScheduleCreate.model_validate(body)
    except ValidationError:
        raise HTTPException(422, "Invalid schedule") from None
    s = request.state.session
    org = s["organization_id"]
    with _tx(org) as c:
        c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": f"schedules:{org}"})
        if c.scalar(text("SELECT count(*) FROM agent_schedules WHERE status <> 'deleted'")) >= scheduler.MAX_SCHEDULES:
            raise HTTPException(409, "Too many schedules")
        agent_id = None
        if data.kind == "agent":
            try:
                agent_id = UUID(data.agent_id)
            except ValueError:
                raise HTTPException(422, "Invalid agent") from None
            role = c.scalar(text("SELECT role_key FROM agents WHERE id=:id AND status='active'"), {"id": agent_id})
            if role is None:
                raise HTTPException(422, "Invalid agent")
            try:
                scheduler.validate_template(role, data.input, data.period)
            except (ValueError, TypeError):
                raise HTTPException(422, "Invalid input") from None
        tz = scheduler.timezone(c)
        now = c.scalar(text("SELECT clock_timestamp()"))
        next_at = scheduler.next_run(data.cadence, data.hour, data.minute, data.weekday, data.month_day, now, tz)
        row = c.execute(text(f"""INSERT INTO agent_schedules(id, organization_id, kind, agent_id, title, input, period, cadence,
            weekday, month_day, hour, minute, next_run_at, created_by)
          VALUES (:id, :org, :kind, :agent, :title, CAST(:input AS jsonb), :period, :cadence, :weekday, :month_day,
            :hour, :minute, :next, :user) RETURNING {COLUMNS}"""),
                        {"id": uuid4(), "org": org, "kind": data.kind, "agent": agent_id, "title": data.title.strip(),
                         "input": json.dumps(data.input, ensure_ascii=False), "period": data.period, "cadence": data.cadence,
                         "weekday": data.weekday, "month_day": data.month_day, "hour": data.hour, "minute": data.minute,
                         "next": next_at, "user": s["user_id"]}).mappings().one()
        audit.record(c, org, "schedule.create", actor_id=s["user_id"], target_type="agent_schedule", target_id=row["id"],
                     request=request, metadata={"kind": data.kind, "cadence": data.cadence, "agent_id": agent_id,
                                                "period": data.period, "next_run_at": next_at.isoformat()})
        return _view(row, tz)


@router.post("/{schedule_id}/status")
@access("admin")
def change_status(schedule_id: UUID, data: StatusChange, request: Request):
    s = request.state.session
    org = s["organization_id"]
    with _tx(org) as c:
        row = c.execute(text(f"SELECT {COLUMNS} FROM agent_schedules WHERE id=:id AND status <> 'deleted' FOR UPDATE"),
                        {"id": schedule_id}).mappings().first()
        if row is None:
            raise HTTPException(404, "Not found")
        tz = scheduler.timezone(c)
        next_at = None
        if data.status == "active":
            now = c.scalar(text("SELECT clock_timestamp()"))
            # Resuming starts from the next slot; slots passed while paused are not run.
            next_at = row["next_run_at"] if row["status"] == "active" else scheduler.next_run(
                row["cadence"], row["hour"], row["minute"], row["weekday"], row["month_day"], now, tz)
        updated = c.execute(text(f"""UPDATE agent_schedules SET status=:status, next_run_at=:next, version=version+1,
            updated_at=clock_timestamp() WHERE id=:id RETURNING {COLUMNS}"""),
                            {"status": data.status, "next": next_at, "id": schedule_id}).mappings().one()
        audit.record(c, org, "schedule." + ACTIONS[data.status],
                     actor_id=s["user_id"], target_type="agent_schedule", target_id=schedule_id, request=request,
                     metadata={"from": row["status"], "to": data.status})
        return _view(updated, tz)


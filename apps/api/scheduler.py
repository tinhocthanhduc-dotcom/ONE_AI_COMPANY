"""Schedules that create agent tasks, or reminders for a person, at a local time (ONE-039).

Times follow the timezone in the organization's business profile. A due schedule creates at most one task per
slot (idempotency key per schedule and slot), and none when the agent is suspended, the schedule's previous task
is still open, the budget could not pay for a run, or the person who created it is no longer an active admin.
A schedule only creates internal tasks: nothing is sent out, paid or put up for approval here.
"""
import hashlib
import json
from datetime import UTC, date, datetime, time, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import text

import audit
import biz_metrics
import budget
import ceo_brief
import customer_care_agent
import engineering_agent
import finance_agent
import marketing_agent
import operations_agent
import product_agent
import sales_agent
import strategy_agent
from tenant import TenantContext, tenant_transaction

MAX_SCHEDULES = 50  # per organization, not counting deleted ones
MAX_PER_PASS = 20  # schedules handled for one organization in one worker pass
LATE_LIMIT = timedelta(hours=12)  # a slot missed by more than this is skipped, not run late
# Idempotency keys of scheduled tasks start with this; POST /org/tasks refuses it.
KEY_PREFIX = "schedule:"
OPEN_STATES = ("draft", "ready", "running", "blocked", "review", "changes")
PERIOD_ROLES = frozenset({"finance", "auditor"})
# Template keys each agent role takes from a schedule; dates are filled in when the schedule fires.
ROLE_INPUT = {
    "research": frozenset({"question"}),
    "ceo": frozenset({"goal", "brief"}),
    "finance": frozenset({"question"}),
    "auditor": frozenset({"question"}),
    "sales": frozenset({"lead_days", "default_cycle_days", "max_customers", "offer", "note", "one_leads", "max_leads"}),
    "marketing": frozenset({"topic", "formats", "max_drafts", "keywords", "use_top_products", "product_days", "note"}),
    "operations": frozenset({"sales_days", "cover_days", "target_days", "slow_days", "max_items", "note"}),
    "strategy": frozenset({"horizon", "lookback_months", "max_goals", "focus"}),
    "product": frozenset({"review_days", "max_ideas", "focus"}),
    "engineering": frozenset({"review_days", "max_ideas", "focus"}),
    "customer_care": frozenset({"max_tickets", "max_reviews", "note"}),
}
REQUIRED_TEXT = {"research": "question", "ceo": "goal"}
PERIODS = ("yesterday", "last_7_days", "previous_month", "month_to_date")


class ScheduleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str = Field(pattern="^(agent|reminder)$")
    agent_id: str | None = None
    title: str = Field(min_length=1, max_length=200)
    input: dict = Field(default_factory=dict)
    period: str | None = None
    cadence: str = Field(pattern="^(daily|weekly|monthly)$")
    weekday: int | None = Field(default=None, ge=1, le=7)
    month_day: int | None = Field(default=None, ge=1, le=28)
    hour: int = Field(ge=0, le=23)
    minute: int = Field(ge=0, le=59)

    @model_validator(mode="after")
    def shape(self):
        if not self.title.strip():
            raise ValueError("title required")
        if (self.cadence == "weekly") != (self.weekday is not None):
            raise ValueError("weekday goes with a weekly cadence")
        if (self.cadence == "monthly") != (self.month_day is not None):
            raise ValueError("month_day goes with a monthly cadence")
        if self.period is not None and self.period not in PERIODS:
            raise ValueError("unknown period")
        if self.kind == "reminder" and (self.agent_id is not None or self.input or self.period is not None):
            raise ValueError("a reminder has no agent, input or period")
        if self.kind == "agent" and self.agent_id is None:
            raise ValueError("agent_id required")
        if len(json.dumps(self.input, ensure_ascii=False).encode()) > 8192:
            raise ValueError("input too large")
        return self


def validate_template(role, template, period):
    """Raise ValueError unless the template and period fit the agent role (checked again when it fires)."""
    allowed = ROLE_INPUT.get(role)
    if allowed is None:
        raise ValueError("this agent role cannot be scheduled")
    if set(template) - allowed:
        raise ValueError("input has fields this agent does not take")
    if (role in PERIOD_ROLES) != (period is not None):
        raise ValueError("finance and auditor need a period; other agents take none")
    field = REQUIRED_TEXT.get(role)
    if role == "ceo" and "brief" in template:
        field = None  # ONE-083: a brief summary takes no goal (checked by ceo_brief.parse_input below)
    if field is not None:
        value = template.get(field)
        if not isinstance(value, str) or not value.strip() or len(value) > 500:
            raise ValueError(f"{field} required")
    build_input(role, template, period, date(2026, 1, 15))


def period_range(period, slot_day):
    """(from, to) of the data period, relative to the local day the schedule fires."""
    if period == "yesterday":
        day = slot_day - timedelta(days=1)
        return day, day
    if period == "last_7_days":
        return slot_day - timedelta(days=7), slot_day - timedelta(days=1)
    if period == "previous_month":
        end = slot_day.replace(day=1) - timedelta(days=1)
        return end.replace(day=1), end
    if period == "month_to_date":
        return slot_day.replace(day=1), slot_day
    raise ValueError("unknown period")


def build_input(role, template, period, slot_day):
    """Task input for one run; validated with the agent's own parser so a bad template never reaches the worker."""
    data = dict(template)
    if role in PERIOD_ROLES:
        start, end = period_range(period, slot_day)
        data |= {"from": start.isoformat(), "to": end.isoformat()}
        finance_agent.parse_input(data)
    elif role == "sales":
        data["as_of"] = slot_day.isoformat()
        sales_agent.parse_input(data)
    elif role == "operations":
        data["as_of"] = slot_day.isoformat()
        operations_agent.parse_input(data)
    elif role == "marketing":
        marketing_agent.parse_input(data)
    elif role == "strategy":
        data["as_of"] = slot_day.isoformat()
        strategy_agent.parse_input(data)
    elif role == "product":
        data["as_of"] = slot_day.isoformat()
        product_agent.parse_input(data)
    elif role == "engineering":
        engineering_agent.parse_input(data)
    elif role == "customer_care":
        customer_care_agent.parse_input(data)
    elif role == "ceo" and "brief" in data:
        ceo_brief.parse_input(data)
    return data


def _local_slot(day, hour, minute, zone):
    return datetime.combine(day, time(hour, minute), tzinfo=zone)


def next_run(cadence, hour, minute, weekday, month_day, after, tz):
    """First slot strictly after `after` (aware), as UTC. Slots are wall-clock times in timezone `tz`."""
    zone = ZoneInfo(tz)
    local = after.astimezone(zone)
    day = local.date()
    for _ in range(3):
        if cadence == "daily":
            candidates = [day + timedelta(days=i) for i in range(3)]
        elif cadence == "weekly":
            start = day + timedelta(days=(weekday - day.isoweekday()) % 7)
            candidates = [start, start + timedelta(days=7)]
        else:
            first = date(day.year, day.month, month_day)
            following = (day.replace(day=28) + timedelta(days=4)).replace(day=month_day)
            candidates = [first, following]
        for candidate in candidates:
            slot = _local_slot(candidate, hour, minute, zone)
            if slot > after:
                return slot.astimezone(UTC)
        day = candidates[-1] + timedelta(days=1)
    raise ValueError("no next slot")


def timezone(conn):
    """The business profile's timezone (validated against Python and PostgreSQL), else Asia/Ho_Chi_Minh."""
    return biz_metrics._timezone(conn)


def describe(row, tz):
    """Short Vietnamese description of when a schedule runs, for the web page."""
    at = f"{row['hour']:02d}:{row['minute']:02d}"
    if row["cadence"] == "daily":
        return f"hằng ngày {at}"
    if row["cadence"] == "weekly":
        name = "Chủ nhật" if row["weekday"] == 7 else f"thứ {row['weekday'] + 1}"
        return f"{name} hằng tuần {at}"
    return f"ngày {row['month_day']} hằng tháng {at}"


def _title(template, slot_day):
    previous = (slot_day.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    if "{date}" in template or "{prev_month}" in template:
        title = template.replace("{date}", slot_day.isoformat()).replace("{prev_month}", previous)
    else:
        title = f"{template} · {slot_day.isoformat()}"
    return title[:500]


def _skip(conn, org, row, reason, next_at, now, *, pause=False):
    conn.execute(text("""UPDATE agent_schedules SET last_run_at=:now, last_outcome=:reason, next_run_at=:next,
      status=CASE WHEN :pause THEN 'paused' ELSE status END, version=version+1, updated_at=clock_timestamp()
      WHERE id=:id"""), {"now": now, "reason": reason, "next": None if pause else next_at, "pause": pause, "id": row["id"]})
    audit.record(conn, org, "schedule.skip", actor_type="system", target_type="agent_schedule", target_id=row["id"],
                 metadata={"reason": reason, "slot": row["next_run_at"].isoformat(), "paused": pause})
    return reason


def fire(conn, org, row, now):
    """Handle one due, locked schedule row. Returns 'created' or the skip reason."""
    tz = timezone(conn)
    slot = row["next_run_at"]
    next_at = next_run(row["cadence"], row["hour"], row["minute"], row["weekday"], row["month_day"], max(now, slot), tz)
    if now - slot > LATE_LIMIT:
        return _skip(conn, org, row, "missed", next_at, now)
    creator = conn.scalar(text("""SELECT role FROM memberships WHERE user_id=:u AND status='active' AND deleted_at IS NULL"""),
                          {"u": row["created_by"]})
    if creator not in ("admin", "owner"):
        return _skip(conn, org, row, "creator_inactive", next_at, now, pause=True)
    role = None
    if row["kind"] == "agent":
        role = conn.scalar(text("SELECT role_key FROM agents WHERE id=:id AND status='active'"), {"id": row["agent_id"]})
        if role is None:
            return _skip(conn, org, row, "agent_inactive", next_at, now)
    if row["last_task_id"] is not None and conn.scalar(text("SELECT state = ANY(:open) FROM tasks WHERE id=:id"),
                                                      {"id": row["last_task_id"], "open": list(OPEN_STATES)}):
        return _skip(conn, org, row, "previous_open", next_at, now)
    slot_day = slot.astimezone(ZoneInfo(tz)).date()
    task_input = {}
    if role is not None:
        try:
            task_input = build_input(role, row["input"], row["period"], slot_day)
        except (ValueError, KeyError, TypeError):
            return _skip(conn, org, row, "invalid_input", next_at, now)
        if not budget.available(conn, org, row["agent_id"]):
            return _skip(conn, org, row, "budget", next_at, now)
    payload = {"schedule_id": str(row["id"]), "slot": slot.isoformat(), "input": task_input}
    request_hash = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    params = {"id": uuid4(), "org": org, "title": _title(row["title"], slot_day),
              "input": json.dumps(task_input, ensure_ascii=False), "agent": row["agent_id"],
              "assignee_type": "agent" if row["kind"] == "agent" else "user",
              "assignee": None if row["kind"] == "agent" else row["created_by"], "user": row["created_by"],
              "key": f"{KEY_PREFIX}{row['id']}:{slot.isoformat()}", "hash": request_hash}
    task = conn.execute(text("""INSERT INTO tasks(id,organization_id,title,input,state,assignee_type,assignee_id,agent_id,
        created_by,idempotency_key,request_hash)
      VALUES (:id,:org,:title,CAST(:input AS jsonb),'ready',:assignee_type,:assignee,:agent,:user,:key,:hash)
      ON CONFLICT (organization_id,idempotency_key) DO NOTHING RETURNING id"""), params).scalar()
    if task is not None:
        audit.record(conn, org, "task.create", actor_type="system", target_type="task", target_id=task,
                     metadata={"schedule_id": str(row["id"]), "state": "ready"})
    else:
        # Same slot already handled: only a task this schedule made counts. Anything else holding the key is
        # not ours (the task API refuses the prefix; this is defence in depth) and must not pass as created.
        existing = conn.execute(text("SELECT id, request_hash, agent_id, created_by FROM tasks WHERE idempotency_key=:key"),
                                params).mappings().one()
        if (existing["request_hash"], existing["agent_id"], existing["created_by"]) != (request_hash, row["agent_id"], row["created_by"]):
            return _skip(conn, org, row, "conflict", next_at, now)
        task = existing["id"]
    conn.execute(text("""UPDATE agent_schedules SET last_run_at=:now, last_outcome='created', last_task_id=:task,
      next_run_at=:next, version=version+1, updated_at=clock_timestamp() WHERE id=:id"""),
                 {"now": now, "task": task, "next": next_at, "id": row["id"]})
    audit.record(conn, org, "schedule.fire", actor_type="system", target_type="agent_schedule", target_id=row["id"],
                 metadata={"task_id": str(task), "slot": slot.isoformat()})
    return "created"


def run_due(engine, org, now=None):
    """Fire the organization's due schedules, one transaction each. Returns the outcomes."""
    outcomes = []
    for _ in range(MAX_PER_PASS):
        with tenant_transaction(engine, TenantContext(org)) as conn:
            if not conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM organizations WHERE id=:id AND status='active'
                AND deleted_at IS NULL)"""), {"id": org}):
                return outcomes
            instant = now or conn.scalar(text("SELECT clock_timestamp()"))
            row = conn.execute(text("""SELECT * FROM agent_schedules WHERE status='active' AND next_run_at <= :now
              ORDER BY next_run_at, id FOR UPDATE SKIP LOCKED LIMIT 1"""), {"now": instant}).mappings().first()
            if row is None:
                return outcomes
            outcomes.append(fire(conn, org, row, instant))
    return outcomes


def due_organizations(engine):
    with engine.connect() as conn:
        return conn.execute(text("SELECT organization_id FROM schedule_due_organizations()")).scalars().all()

"""Helpers shared by the ONE-041 agents (Strategy, Product, Engineering).

- int_param / text_param: task input checks with one error type, before any read or model call.
- plain: model text may hold no digits (figures come from code), no link, no price or amount in words.
- store: one report per run in agent_reports, only for an active agent of the expected role, with the
  run's measured cost; audit gets the counts the caller passes, never model text.
"""
import json
from datetime import date
from uuid import uuid4

import audit
import biz_metrics
import text_guard
from finance_agent import _no_digits
from model_gateway import ClaimedRun, RunUnavailable, _active_run
from sqlalchemy import text
from tenant import tenant_transaction

MAX_REPORT_BYTES = 60000


def int_param(clean_input, key, defaults, limits):
    value = clean_input.get(key, defaults[key])
    low, high = limits[key]
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{key} must be a whole number {low}-{high}")
    return value


def text_param(clean_input, key, limit):
    value = clean_input.get(key, "")
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f"{key} must be text of at most {limit} characters")
    return value.strip()


def as_of_param(clean_input):
    value = clean_input.get("as_of")
    if value is None:
        return None
    try:
        day = date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("as_of must be YYYY-MM-DD") from exc
    if not biz_metrics.MIN_DATE <= day <= biz_metrics.MAX_DATE:
        raise ValueError("as_of out of range")
    return day


def plain(value):
    _no_digits(value)
    text_guard.no_link(value)
    return text_guard.no_price(value)


def plain_items(values, max_chars):
    for item in values:
        if not item or len(item) > max_chars:
            raise ValueError(f"items must be 1-{max_chars} characters")
        plain(item)
    return values


def store(engine, context: ClaimedRun, role_key, kind, data, redacted, metadata):
    body = json.dumps(data, ensure_ascii=False, sort_keys=True)
    if len(body.encode()) > MAX_REPORT_BYTES:
        raise ValueError("report too large")
    with tenant_transaction(engine, context.tenant) as conn:
        run = _active_run(conn, context)
        if conn.scalar(text("SELECT role_key FROM agents WHERE id=:id AND status='active'"), {"id": context.agent_id}) != role_key:
            raise RunUnavailable(f"agent is not an active {role_key} agent")
        actual = int(conn.scalar(text("""SELECT coalesce(sum(amount_minor),0) FROM usage_ledger
          WHERE task_run_id=:run AND kind='actual'"""), {"run": context.run_id}))
        report_id = uuid4()
        conn.execute(text("""INSERT INTO agent_reports(id,organization_id,task_id,task_run_id,agent_id,kind,report,actual_minor)
          VALUES (:id,:org,:task,:run,:agent,:kind,CAST(:report AS jsonb),:actual)"""),
          {"id": report_id, "org": context.tenant.organization_id, "task": run["task_id"], "run": context.run_id,
           "agent": context.agent_id, "kind": kind, "report": body, "actual": actual})
        audit.record(conn, context.tenant.organization_id, "agent.report_created", actor_type="agent",
                     actor_id=context.agent_id, target_type="task", target_id=run["task_id"],
                     metadata={"report_id": str(report_id), "kind": kind, "redacted_values": redacted,
                               "actual_minor": actual} | metadata)
    return report_id

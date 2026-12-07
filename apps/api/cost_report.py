"""Read-only AI cost report. Call with a tenant-scoped transaction."""
from datetime import date, timedelta

from budget import check_consistency
from sqlalchemy import text

TIMEZONE = "Asia/Ho_Chi_Minh"
MAX_DAYS = 92
MAX_ROWS = 500
WARNING_PERCENT = 80
MIN_DATE = date(2000, 1, 1)
MAX_DATE = date(2100, 12, 31)

# Fixed SQL fragments; the client only picks a key, never SQL text.
GROUPS = {
    "day": ("c.day::text", "NULL::text", "key"),
    "agent": ("coalesce(c.agent_id::text,'unassigned')", "max(c.role_key)", "actual_minor DESC,key"),
    "task": ("c.task_id::text", "NULL::text", "actual_minor DESC,key"),
    "model": ("c.provider||'/'||c.model", "NULL::text", "actual_minor DESC,key"),
}

_CALLS = f"""WITH calls AS (
  SELECT r.call_id,r.provider,r.model,r.amount_minor AS reserved,
    (r.created_at AT TIME ZONE '{TIMEZONE}')::date AS day,
    a.amount_minor AS actual,a.tokens_in,a.tokens_out,(rel.id IS NOT NULL) AS released,
    tr.task_id,tr.agent_id,ag.role_key,(tr.error_code='usage_unknown') AS usage_unknown
  FROM usage_ledger r
  JOIN task_runs tr ON tr.organization_id=r.organization_id AND tr.id=r.task_run_id
  LEFT JOIN agents ag ON ag.organization_id=tr.organization_id AND ag.id=tr.agent_id
  LEFT JOIN usage_ledger a ON a.organization_id=r.organization_id AND a.call_id=r.call_id AND a.kind='actual'
  LEFT JOIN usage_ledger rel ON rel.organization_id=r.organization_id AND rel.call_id=r.call_id AND rel.kind='release'
  WHERE r.kind='reserve'
    AND r.created_at >= (CAST(:start AS date)::timestamp AT TIME ZONE '{TIMEZONE}')
    AND r.created_at < (CAST(:stop AS date)::timestamp AT TIME ZONE '{TIMEZONE}')
)"""

_METRICS = """coalesce(sum(c.actual),0)::bigint AS actual_minor,
  coalesce(sum(CASE WHEN NOT c.released THEN c.reserved ELSE 0 END),0)::bigint AS open_reserved_minor,
  count(*)::bigint AS calls,
  coalesce(sum(c.tokens_in),0)::bigint AS tokens_in,
  coalesce(sum(c.tokens_out),0)::bigint AS tokens_out,
  count(*) FILTER (WHERE NOT c.released AND c.usage_unknown)::bigint AS unknown_usage_calls"""


def validate_range(start, end, group_by):
    if group_by not in GROUPS:
        raise ValueError("invalid group_by")
    if not isinstance(start, date) or not isinstance(end, date) or start > end:
        raise ValueError("invalid range")
    if start < MIN_DATE or end > MAX_DATE:
        raise ValueError("date out of range")
    if (end - start).days + 1 > MAX_DAYS:
        raise ValueError("range too long")


def _tenant(conn, org):
    if conn.scalar(text("SELECT current_setting('app.organization_id', true)")) != str(org):
        raise ValueError("tenant mismatch")


def _status(row):
    used = row["spent_minor"] + row["reserved_minor"]
    if row["overrun_at"] is not None:
        return "overrun"
    if row["spent_minor"] > row["limit_minor"]:
        return "exceeded"
    if used * 100 >= row["limit_minor"] * WARNING_PERCENT:
        return "warning"
    return "ok"


def current_budgets(conn):
    rows = conn.execute(text(f"""SELECT id,scope,scope_id,period,period_start,limit_minor,reserved_minor,spent_minor,overrun_at
      FROM budget_accounts
      WHERE (period='day' AND period_start=(now() AT TIME ZONE '{TIMEZONE}')::date)
         OR (period='month' AND period_start=date_trunc('month',now() AT TIME ZONE '{TIMEZONE}')::date)
      ORDER BY CASE scope WHEN 'org' THEN 0 WHEN 'business_unit' THEN 1 ELSE 2 END,scope_id,period""")).mappings().all()
    result = []
    for row in rows:
        item = dict(row)
        item["remaining_minor"] = max(row["limit_minor"] - row["spent_minor"] - row["reserved_minor"], 0)
        item["status"] = _status(row)
        result.append(item)
    return result


def build_report(conn, org, start, end, group_by="day"):
    _tenant(conn, org)
    validate_range(start, end, group_by)
    # Defense in depth: the report must never write ledger, budget or audit rows.
    conn.execute(text("SET LOCAL transaction_read_only = on"))
    key, label, order = GROUPS[group_by]
    params = {"start": start, "stop": end + timedelta(days=1), "limit": MAX_ROWS + 1}
    # One statement, one snapshot: totals are the sum of the same groups the rows come from.
    result = conn.execute(text(f"""{_CALLS},
      grouped AS (SELECT {key} AS key,{label} AS label,{_METRICS} FROM calls c GROUP BY 1),
      ranked AS (SELECT *,row_number() OVER (ORDER BY {order}) AS n FROM grouped)
      SELECT 0::bigint AS n,'total' AS part,NULL::text AS key,NULL::text AS label,
        coalesce(sum(actual_minor),0)::bigint AS actual_minor,coalesce(sum(open_reserved_minor),0)::bigint AS open_reserved_minor,
        coalesce(sum(calls),0)::bigint AS calls,coalesce(sum(tokens_in),0)::bigint AS tokens_in,
        coalesce(sum(tokens_out),0)::bigint AS tokens_out,coalesce(sum(unknown_usage_calls),0)::bigint AS unknown_usage_calls
      FROM grouped
      UNION ALL
      SELECT n,'row',key,label,actual_minor,open_reserved_minor,calls,tokens_in,tokens_out,unknown_usage_calls
      FROM ranked WHERE n <= :limit
      ORDER BY n"""), params).mappings().all()
    totals = next({k: v for k, v in r.items() if k not in ("n", "part", "key", "label")} for r in result if r["part"] == "total")
    rows = [{k: v for k, v in r.items() if k not in ("n", "part")} for r in result if r["part"] == "row"]
    return {
        "currency": "VND",
        "timezone": TIMEZONE,
        "from": start,
        "to": end,
        "group_by": group_by,
        "totals": totals,
        "rows": rows[:MAX_ROWS],
        "truncated": len(rows) > MAX_ROWS,
        "budgets": current_budgets(conn),
        "consistency_issues": len(check_consistency(conn, org)),
    }

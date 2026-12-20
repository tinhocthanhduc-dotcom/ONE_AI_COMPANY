"""ONE-205 (ADR-0009 chỗ 2): the month's profit and loss as the organization's own management app keeps it.

Profit has one source. An organization whose management app sends its P&L (the app API source, entity pl_months,
GET /one/v1/pl-monthly of THANHDUC-APP) sees the app's gross and net profit in ONE, labelled with where they come
from; ONE does not compute them again. ONE's own `profit` (ONE-171: revenue - marketplace fees - cost of goods) is
for marketplace shops without such an app.

Read-only, in the tenant's snapshot; amounts are whole đồng. When several live sources send the same month (a second
app, or a source re-created), the most recently synced row wins.
"""
from datetime import date

from sqlalchemy import text

FIELDS = ("revenue_minor", "cost_minor", "gross_minor", "payroll_minor", "expenses_minor", "other_minor",
          "before_owner_minor", "owner_salary_minor", "net_minor", "cash_net_minor")

_SQL = """SELECT DISTINCT ON (p.month) p.month, {fields}, p.as_of, p.synced_at
  FROM biz_pl_months p
  JOIN data_sources ds ON ds.id = p.source_id AND ds.deleted_at IS NULL
  WHERE p.month BETWEEN :first AND :last
  ORDER BY p.month, p.synced_at DESC, p.id"""


def _row(r):
    out = {"month": r["month"].strftime("%Y-%m"), **{f: (int(r[f]) if r[f] is not None else None) for f in FIELDS}}
    out["gross_percent"] = (r["gross_minor"] * 100 // r["revenue_minor"]) if r["revenue_minor"] else None
    out["as_of"] = r["as_of"].isoformat() if r["as_of"] else None
    out["synced_at"] = r["synced_at"].isoformat()
    return out


def months(conn, first: date, last: date):
    """{"YYYY-MM": figures} for the months between first and last (first days of months), app months only."""
    sql = _SQL.format(fields=", ".join("p." + f for f in FIELDS))
    rows = conn.execute(text(sql), {"first": first, "last": last}).mappings().all()
    return {r["month"].strftime("%Y-%m"): _row(r) for r in rows}


def month(conn, start: date):
    """Figures of one month (start = its first day), or None when no app sent that month."""
    return months(conn, start, start).get(start.strftime("%Y-%m"))

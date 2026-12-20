"""Monthly revenue up/down and a plan for next month (ONE-095; owner's request 10/12/2026).

For a month (default: the current one, month-to-date) the page shows:
- revenue, orders and customers of the last MONTHS months, from the synced orders (not cancelled, live sources);
- the change against the previous month: same number of days when the month is still running, else full months;
- the customers and products that moved most (up and down), so the owner sees where revenue came from or went;
- for the current month only, three suggested revenue goals for next month with their rule, computed from the
  last BASE_MONTHS full months. The owner picks one (or types another) on the Goals page; nothing is set here.

Every figure is computed by code, read-only, in the tenant's snapshot; no model is called.
"""
from datetime import timedelta

import app_pl
import biz_metrics
import kpis
import sales_agent
from sqlalchemy import text

MONTHS = 12
BASE_MONTHS = 3
MOVERS = 5
GROW_PERCENT = 10
ROUND_TO = 100_000  # suggestions are rounded to 100.000 đ

_WIN = """o.ordered_at >= (CAST(:{a} AS date)::timestamp AT TIME ZONE :tz)
  AND o.ordered_at < (CAST(:{b} AS date)::timestamp AT TIME ZONE :tz)"""
_OK = f"""{biz_metrics._LIVE.format(t="o")} AND NOT {biz_metrics._CANCELLED_SQL.format(col="o.status")}"""


def _params(tz, **dates):
    return {"tz": tz, "cancelled": list(biz_metrics.CANCELLED), **dates}


def _series(conn, tz, first, stop):
    rows = conn.execute(text(f"""SELECT to_char(date_trunc('month', o.ordered_at AT TIME ZONE :tz), 'YYYY-MM') AS m,
        count(*) AS orders, coalesce(sum(o.total_minor), 0) AS revenue_minor, count(DISTINCT o.customer_id) AS customers
      FROM biz_orders o WHERE {_WIN.format(a="a", b="b")} AND {_OK} GROUP BY 1"""),
                        _params(tz, a=first, b=stop)).mappings().all()
    return {r["m"]: {"orders": int(r["orders"]), "revenue_minor": int(r["revenue_minor"]),
                     "customers": int(r["customers"])} for r in rows}


def _total(conn, tz, a, b):
    return int(conn.scalar(text(f"""SELECT coalesce(sum(o.total_minor), 0) FROM biz_orders o
      WHERE {_WIN.format(a="a", b="b")} AND {_OK}"""), _params(tz, a=a, b=b)))


_CUSTOMERS = f"""WITH cur AS (SELECT o.customer_id AS k, sum(o.total_minor) AS r FROM biz_orders o
    WHERE {_WIN.format(a="a0", b="a1")} AND {_OK} AND o.customer_id IS NOT NULL GROUP BY 1),
  prev AS (SELECT o.customer_id AS k, sum(o.total_minor) AS r FROM biz_orders o
    WHERE {_WIN.format(a="b0", b="b1")} AND {_OK} AND o.customer_id IS NOT NULL GROUP BY 1),
  d AS (SELECT coalesce(cur.k, prev.k) AS k, coalesce(cur.r, 0) AS now, coalesce(prev.r, 0) AS before
    FROM cur FULL JOIN prev ON prev.k = cur.k)
  SELECT d.k, d.now, d.before, c.display_name AS label FROM d
  LEFT JOIN biz_customers c ON c.id = d.k AND {biz_metrics._LIVE.format(t="c")}
  WHERE d.now <> d.before ORDER BY (d.now - d.before) {{dir}}, d.k LIMIT :n"""

_PRODUCTS = f"""WITH lines AS (SELECT l.product_id AS k, l.line_total_minor AS r, o.ordered_at
    FROM biz_order_lines l JOIN biz_orders o ON o.organization_id = l.organization_id AND o.id = l.order_id
    WHERE {_OK} AND {biz_metrics._LIVE.format(t="l")} AND l.product_id IS NOT NULL
      AND o.ordered_at >= (CAST(:b0 AS date)::timestamp AT TIME ZONE :tz)
      AND o.ordered_at < (CAST(:a1 AS date)::timestamp AT TIME ZONE :tz)),
  d AS (SELECT k,
      coalesce(sum(r) FILTER (WHERE ordered_at >= (CAST(:a0 AS date)::timestamp AT TIME ZONE :tz)), 0) AS now,
      coalesce(sum(r) FILTER (WHERE ordered_at < (CAST(:b1 AS date)::timestamp AT TIME ZONE :tz)), 0) AS before
    FROM lines GROUP BY k)
  SELECT d.k, d.now, d.before, p.name AS label FROM d
  LEFT JOIN biz_products p ON p.id = d.k AND {biz_metrics._LIVE.format(t="p")}
  WHERE d.now <> d.before ORDER BY (d.now - d.before) {{dir}}, d.k LIMIT :n"""


def _movers(conn, sql, params):
    out = {}
    for name, direction in (("up", "DESC"), ("down", "ASC")):
        rows = conn.execute(text(sql.format(dir=direction)), params | {"n": MOVERS}).mappings().all()
        out[name] = [{"label": sales_agent._display(r["label"] or "", 80) or None, "now_minor": int(r["now"]),
                      "before_minor": int(r["before"]), "change_minor": int(r["now"]) - int(r["before"])}
                     for r in rows if (int(r["now"]) > int(r["before"])) == (name == "up")]
    return out


def _percent(now, before):
    return None if not before else round((now - before) * 100 / before)


def _round(value):
    return max(0, (value + ROUND_TO // 2) // ROUND_TO * ROUND_TO)


def suggestions(series, current):
    """Three goals for the month after `current` from the BASE_MONTHS full months before it. Pure function."""
    base = [series.get(kpis.add_months(current, -i).strftime("%Y-%m"), {}).get("revenue_minor", 0)
            for i in range(1, BASE_MONTHS + 1)]
    full = [series.get(kpis.add_months(current, -i).strftime("%Y-%m"), {}).get("revenue_minor", 0)
            for i in range(1, MONTHS)]
    if not any(base):
        return []
    avg = sum(base) // BASE_MONTHS
    return [
        {"key": "keep", "label": f"Giữ mức trung bình {BASE_MONTHS} tháng", "target_minor": _round(avg)},
        {"key": "grow", "label": f"Tăng {GROW_PERCENT}% so với trung bình {BASE_MONTHS} tháng",
         "target_minor": _round(avg * (100 + GROW_PERCENT) // 100)},
        {"key": "best", "label": f"Bằng tháng cao nhất trong {MONTHS - 1} tháng qua", "target_minor": _round(max(full))},
    ]


def build(conn, org, month, today):
    biz_metrics._tenant(conn, org)
    tz = biz_metrics._timezone(conn)
    current = today.replace(day=1)
    running = month == current
    nxt = kpis.add_months(month, 1)
    first = kpis.add_months(month, -(MONTHS - 1))
    stop = today + timedelta(days=1) if running else nxt
    series = _series(conn, tz, first, stop)
    # ONE-205: the management app's P&L of each month, when it sends one (profit is not computed here).
    pl = app_pl.months(conn, first, month)
    months = []
    for i in range(MONTHS):
        m = kpis.add_months(first, i).strftime("%Y-%m")
        app = pl.get(m)
        months.append({"month": m, **series.get(m, {"orders": 0, "revenue_minor": 0, "customers": 0}),
                       "app_gross_minor": app["gross_minor"] if app else None,
                       "app_net_minor": app["net_minor"] if app else None})
    prev = kpis.add_months(month, -1)
    if running:  # same number of days in the previous month (capped at its last day)
        days = (stop - month).days
        prev_stop = min(prev + timedelta(days=days), month)
    else:
        prev_stop = month
    now = series.get(month.strftime("%Y-%m"), {}).get("revenue_minor", 0)
    before = _total(conn, tz, prev, prev_stop)
    params = _params(tz, a0=month, a1=stop, b0=prev, b1=prev_stop)
    goal = kpis.goals_of(conn, nxt).get("revenue") if running else None
    return {
        "month": month.strftime("%Y-%m"), "running": running, "as_of": today.isoformat(),
        "months": months,
        "app_pl": pl.get(month.strftime("%Y-%m")),
        "compare": {"now_minor": now, "before_minor": before, "change_minor": now - before,
                    "change_percent": _percent(now, before), "before_from": prev.isoformat(),
                    "before_to": (prev_stop - timedelta(days=1)).isoformat()},
        "customers": _movers(conn, _CUSTOMERS, params),
        "products": _movers(conn, _PRODUCTS, params),
        "next": {"month": nxt.strftime("%Y-%m"), "suggestions": suggestions(series, current) if running else [],
                 "goal_minor": goal["target_minor"] if goal else None},
    }

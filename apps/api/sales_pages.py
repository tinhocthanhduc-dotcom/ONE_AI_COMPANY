"""Sales pages for every client of ONE (ONE-116; DATA-CONTRACT §88): quotes, recent orders, repurchase.

Read-only views over data ONE already has:
- `funnel(conn, process_key, month, tz)`: the open cases of one sales process (P2 quote or P1 repurchase) with their
  step and the latest quote total, plus what the month brought: opened, closed with an order and the money of those
  orders, closes without an order by reason, and the close rate. Money closed by the order data and money an admin
  typed when closing by hand are kept apart (review #239 I1).
- `orders(conn, days, customer_code, tz)`: the latest synced orders of live sources with their customer, and the
  count and total of the window (cancelled orders listed, not counted).

Admin+ only (customer names and amounts). Nothing here writes.
"""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import biz_metrics
import processes
import quote_p2
import repurchase_p1
import sales_agent
from sqlalchemy import text

PROCESSES = {"quote": quote_p2.PROCESS_KEY, "repurchase": repurchase_p1.PROCESS_KEY}
MAX_OPEN = 200
ORDER_DAYS = (7, 30, 90)
MAX_ORDERS = 200


def month_range(month, tz):
    zone = ZoneInfo(tz)
    start = date(month.year, month.month, 1)
    stop = date(start.year + (start.month == 12), start.month % 12 + 1, 1)
    return datetime.combine(start, datetime.min.time(), tzinfo=zone), datetime.combine(stop, datetime.min.time(), tzinfo=zone)


def _step_title(process_key, step_key):
    process = processes.REGISTRY.get(process_key)
    step = process.step(step_key) if process is not None and step_key else None
    return step.title if step is not None else (step_key or "")


def funnel(conn, process_key, month, tz):
    start, stop = month_range(month, tz)
    rows = conn.execute(text(f"""SELECT c.id, c.title, c.step_key, c.step_started_at, c.step_due_at, c.created_at,
        c.subject_type, c.escalation, (c.step_due_at < now()) AS overdue,
        CASE c.assignee_type WHEN 'user' THEN (SELECT d.display_name FROM org_member_directory() d WHERE d.user_id = c.assignee_id)
          WHEN 'agent' THEN (SELECT a.role_key FROM agents a WHERE a.id = c.assignee_id) END AS assignee_label,
        (SELECT bc.display_name FROM biz_customers bc WHERE c.subject_type = 'customer' AND bc.id::text = c.subject_ref
           AND {biz_metrics._LIVE.format(t="bc")} ORDER BY bc.synced_at DESC LIMIT 1) AS customer,
        (SELECT q.total_minor FROM case_quotes q WHERE q.case_id = c.id ORDER BY q.created_at DESC, q.id LIMIT 1) AS quote_minor
      FROM cases c WHERE c.process_key = :p AND c.status = 'open'
      ORDER BY c.escalation DESC, c.step_due_at NULLS LAST, c.created_at, c.id LIMIT :limit"""),
                        {"p": process_key, "limit": MAX_OPEN}).mappings().all()
    m = conn.execute(text("""SELECT
        count(*) FILTER (WHERE status = 'open') AS open_now,
        count(*) FILTER (WHERE created_at >= :start AND created_at < :stop) AS opened,
        count(*) FILTER (WHERE status = 'done' AND outcome_code = 'ordered' AND closed_at >= :start AND closed_at < :stop) AS ordered,
        coalesce(sum(outcome_amount_minor) FILTER (WHERE status = 'done' AND outcome_code = 'ordered' AND closed_by IS NULL
          AND closed_at >= :start AND closed_at < :stop), 0) AS money_minor,
        coalesce(sum(outcome_amount_minor) FILTER (WHERE status = 'done' AND outcome_code = 'ordered' AND closed_by IS NOT NULL
          AND closed_at >= :start AND closed_at < :stop), 0) AS manual_money_minor
      FROM cases WHERE process_key = :p"""), {"p": process_key, "start": start, "stop": stop}).mappings().one()
    lost = {r.outcome_code: int(r.n) for r in conn.execute(text("""SELECT outcome_code, count(*) AS n FROM cases
        WHERE process_key = :p AND status = 'done' AND outcome_code IS NOT NULL AND outcome_code NOT IN ('ordered', 'not_needed')
          AND closed_at >= :start AND closed_at < :stop GROUP BY outcome_code ORDER BY outcome_code"""),
        {"p": process_key, "start": start, "stop": stop})}
    ordered, lost_total = int(m["ordered"]), sum(lost.values())
    decided = ordered + lost_total
    open_rows = [{
        "id": str(r["id"]), "title": sales_agent._display(r["title"], 200),
        "customer": sales_agent._display(r["customer"]) if r["customer"] else None,
        "step_key": r["step_key"], "step_title": _step_title(process_key, r["step_key"]),
        "step_due_at": r["step_due_at"], "created_at": r["created_at"], "overdue": bool(r["overdue"]),
        "escalation": int(r["escalation"]), "assignee_label": r["assignee_label"],
        "quote_minor": int(r["quote_minor"]) if r["quote_minor"] is not None else None,
    } for r in rows]
    return {
        "month": month.strftime("%Y-%m"), "process": process_key,
        "open": open_rows, "open_now": int(m["open_now"]),
        "open_quote_minor": sum(r["quote_minor"] or 0 for r in open_rows),
        "opened": int(m["opened"]), "ordered": ordered, "lost": lost, "lost_total": lost_total,
        "close_rate_percent": round(ordered * 100 / decided) if decided else None,
        "money_minor": int(m["money_minor"]), "manual_money_minor": int(m["manual_money_minor"]),
    }


def orders(conn, days, customer_code, tz):
    since = datetime.now(ZoneInfo(tz)) - timedelta(days=days)
    params = {"since": since, "cancelled": list(biz_metrics.CANCELLED), "limit": MAX_ORDERS, "code": customer_code or ""}
    where = f"""o.ordered_at >= :since AND {biz_metrics._LIVE.format(t="o")}
      AND (:code = '' OR EXISTS (SELECT 1 FROM biz_customers k WHERE k.id = o.customer_id AND k.code = :code))"""
    cancelled = biz_metrics._CANCELLED_SQL.format(col="o.status")
    totals = conn.execute(text(f"""SELECT count(*) FILTER (WHERE NOT {cancelled}) AS n,
        coalesce(sum(o.total_minor) FILTER (WHERE NOT {cancelled}), 0) AS total_minor,
        count(*) FILTER (WHERE {cancelled}) AS cancelled,
        count(DISTINCT o.customer_id) FILTER (WHERE NOT {cancelled}) AS customers
      FROM biz_orders o WHERE {where}"""), params).mappings().one()
    rows = conn.execute(text(f"""SELECT o.id, o.external_id, o.ordered_at, o.status, o.total_minor, o.channel,
        {cancelled} AS cancelled, c.code AS customer_code, c.display_name AS customer
      FROM biz_orders o LEFT JOIN biz_customers c ON c.organization_id = o.organization_id AND c.id = o.customer_id
      WHERE {where} ORDER BY o.ordered_at DESC, o.id LIMIT :limit"""), params).mappings().all()
    n = int(totals["n"])
    return {
        "days": days, "customer_code": customer_code or "",
        "count": n, "total_minor": int(totals["total_minor"]), "cancelled": int(totals["cancelled"]),
        "customers": int(totals["customers"]), "average_minor": int(totals["total_minor"]) // n if n else 0,
        "orders": [{
            "id": str(r["id"]), "code": sales_agent._display(r["external_id"], 60), "ordered_at": r["ordered_at"],
            "status": sales_agent._display(r["status"], 50) if r["status"] else "",
            "channel": sales_agent._display(r["channel"], 60) if r["channel"] else "",
            "total_minor": int(r["total_minor"]), "cancelled": bool(r["cancelled"]),
            "customer_code": sales_agent._display(r["customer_code"], 60) if r["customer_code"] else "",
            "customer": sales_agent._display(r["customer"]) if r["customer"] else "",
        } for r in rows],
        "truncated": len(rows) == MAX_ORDERS,
    }

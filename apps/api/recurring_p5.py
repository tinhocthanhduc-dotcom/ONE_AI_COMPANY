"""Recurring ink deliveries (ONE-087, ADR-0007 C07; docs/company/PROCESSES.md P5).

The business has ink contracts but no fixed schedule: a delivery happens when the customer calls. ONE therefore
infers, for each customer x product, a cycle from the synced order lines (at least MIN_ORDERS order days, a median
gap between MIN_CYCLE and MAX_CYCLE days, gaps not too irregular) and keeps it in recurring_plans:

- a new pair is "suggested"; the owner confirms it once ("active"), may set the cycle (basis "owner"), pause or
  dismiss it (AUTO_ACTIVATE turns suggestions on directly);
- every pass refreshes the last order day and next due day from the data (the cycle too, unless the owner set it);
- an active plan due within LEAD_DAYS gets a case "Giao mực": call the customer to confirm -> deliver and create
  the order in the business's software -> wait for that order in the synced data (closes "delivered" at any step)
  -> after WAIT_ORDER without it, the owner looks. The person closes "did not need" with a reason on the call step.

ONE sends nothing to customers and never writes back to the source.
"""
import statistics
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from uuid import uuid4
from zoneinfo import ZoneInfo

import biz_metrics
import cases
import processes
import sales_agent
import support
from processes import DONE, CheckResult, Process, Step
from sqlalchemy import text

PROCESS_KEY = "ink"
SUBJECT = "plan"
MIN_ORDERS = 3  # distinct order days of the same product
MIN_CYCLE, MAX_CYCLE = 7, 180
MAX_SPREAD_PCT = 50  # spread of the gaps around the median (median absolute deviation / median)
LOOKBACK_DAYS = 730
LEAD_DAYS = 3
LAPSED_CYCLES = 3  # no purchase for 3 cycles: the customer stopped; no more cases (review #200 I1)
MAX_PAIRS = 2000
OPEN_PER_PASS = 20
MAX_OPEN = 60
AUTO_ACTIVATE = False  # the owner confirms each suggested plan once (decision pending: see DATA-CONTRACT §72)
WAIT_ORDER = timedelta(days=2)
STAFF_LOST = ("no_need", "bought_elsewhere", "not_reached")
OUTCOMES = ("delivered", *STAFF_LOST, "not_needed")


def delivered(conn, row):
    """Close when the customer has a live, not cancelled order with the plan's product since the case was opened."""
    plan = conn.execute(text("""SELECT customer_id, product_id, status FROM recurring_plans
      WHERE id = CAST(:id AS uuid)"""), {"id": row["subject_ref"]}).mappings().first()
    if plan is None or plan["status"] != "active":  # review #200 L1: paused or dismissed by the owner
        return CheckResult(DONE, "Gói định kỳ không còn chạy.", "not_needed")
    total = conn.scalar(text(f"""SELECT sum(l.line_total_minor) FROM biz_order_lines l
      JOIN biz_orders o ON o.organization_id = l.organization_id AND o.id = l.order_id
      WHERE o.customer_id = :c AND l.product_id = :p AND o.ordered_at >= :since
        AND NOT {biz_metrics._CANCELLED_SQL.format(col="o.status")}
        AND {biz_metrics._LIVE.format(t="o")} AND {biz_metrics._LIVE.format(t="l")}"""),
                        {"c": plan["customer_id"], "p": plan["product_id"], "since": row["created_at"] - timedelta(days=1),
                         "cancelled": list(biz_metrics.CANCELLED)})
    if total is not None:
        return CheckResult(DONE, "Đã có đơn mực kỳ này trong dữ liệu nguồn.", "delivered", int(total))
    return None


def after_delivery(conn, row):
    result = delivered(conn, row)
    if result is not None:
        return result
    now = conn.scalar(text("SELECT clock_timestamp()"))
    if now >= row["step_started_at"] + WAIT_ORDER:
        return CheckResult("owner", "Đã báo giao nhưng 2 ngày chưa thấy đơn trong phần mềm bán hàng.")
    return None


H = timedelta(hours=1)
INK = processes.register(Process(
    key=PROCESS_KEY, version=1, title="Giao mực định kỳ", outcomes=OUTCOMES,
    steps=(
        Step("confirm", "Gọi khách xác nhận kỳ giao mực (loại, số lượng, giờ giao)", "service", "person",
             timedelta(hours=24), ("deliver", DONE), check=delivered, check_every=H, staff_outcomes=STAFF_LOST),
        Step("deliver", "Giao, thay mực và tạo đơn trong phần mềm bán hàng", "service", "person", timedelta(hours=48),
             ("wait_order",), check=delivered, check_every=H),
        Step("wait_order", "Chờ đơn kỳ này xuất hiện trong dữ liệu (2 ngày)", "service", "A", None, ("owner",),
             check=after_delivery, check_every=H),
        Step("owner", "Chủ xem: đã giao nhưng chưa có đơn", "owner", "C", timedelta(hours=24), (DONE,),
             check=delivered, check_every=H, assign_to="owner"),
    ),
))


def _spread_pct(gaps, median):
    deviation = statistics.median(abs(g - median) for g in gaps)
    return min(1000, round(100 * deviation / median)) if median else 1000


def infer(conn, org, today):
    """Create or refresh plans from the order lines; returns (suggested_new, refreshed)."""
    rows = conn.execute(text(f"""WITH l AS (
        SELECT o.customer_id, l.product_id, (o.ordered_at AT TIME ZONE :tz)::date AS d, sum(l.quantity) AS q
        FROM biz_order_lines l JOIN biz_orders o ON o.organization_id = l.organization_id AND o.id = l.order_id
        WHERE o.customer_id IS NOT NULL AND l.product_id IS NOT NULL AND l.quantity > 0
          AND NOT {biz_metrics._CANCELLED_SQL.format(col="o.status")}
          AND {biz_metrics._LIVE.format(t="o")} AND {biz_metrics._LIVE.format(t="l")}
          AND o.ordered_at >= (CAST(:start AS date)::timestamp AT TIME ZONE :tz)
        GROUP BY 1, 2, 3)
      SELECT customer_id, product_id, array_agg(d ORDER BY d) AS days, array_agg(q ORDER BY d) AS qty
      FROM l GROUP BY 1, 2 HAVING count(*) >= 2 ORDER BY max(d) DESC, customer_id, product_id LIMIT :limit"""),
                        {"tz": biz_metrics._timezone(conn), "start": today - timedelta(days=LOOKBACK_DAYS), "limit": MAX_PAIRS,
                         "cancelled": list(biz_metrics.CANCELLED)}).mappings().all()
    plans = {(r["customer_id"], r["product_id"]): r for r in conn.execute(text(
        "SELECT * FROM recurring_plans")).mappings()}
    new = refreshed = 0
    for r in rows:
        days = list(r["days"])
        gaps = [(b - a).days for a, b in pairwise(days)]
        median = statistics.median(gaps)
        quantity = Decimal(str(statistics.median([Decimal(str(q)) for q in r["qty"]])))
        spread = _spread_pct(gaps, median)
        cycle = max(MIN_CYCLE, min(MAX_CYCLE, round(median)))
        plan = plans.get((r["customer_id"], r["product_id"]))
        if plan is None:
            lapsed = (today - days[-1]).days > 2 * cycle
            if (len(days) < MIN_ORDERS or not MIN_CYCLE <= median <= MAX_CYCLE or spread > MAX_SPREAD_PCT or lapsed):
                continue
            conn.execute(text("""INSERT INTO recurring_plans(id, organization_id, customer_id, product_id, cycle_days,
                quantity, last_order_on, next_due, orders_seen, spread_pct, status)
              VALUES (:id, :org, :c, :p, :cycle, :q, :last, :due, :n, :spread, :status)"""),
                         {"id": uuid4(), "org": org, "c": r["customer_id"], "p": r["product_id"], "cycle": cycle,
                          "q": quantity, "last": days[-1], "due": days[-1] + timedelta(days=cycle), "n": len(days),
                          "spread": spread, "status": "active" if AUTO_ACTIVATE else "suggested"})
            new += 1
            continue
        if plan["basis"] == "owner":
            cycle = plan["cycle_days"]
        if (plan["last_order_on"], plan["cycle_days"], plan["orders_seen"]) == (days[-1], cycle, len(days)):
            continue
        conn.execute(text("""UPDATE recurring_plans SET cycle_days=:cycle, quantity=:q, last_order_on=:last,
            next_due=:due, orders_seen=:n, spread_pct=:spread, updated_at=now(), version=version+1 WHERE id=:id"""),
                     {"id": plan["id"], "cycle": cycle, "q": quantity, "last": days[-1],
                      "due": days[-1] + timedelta(days=cycle), "n": len(days), "spread": spread})
        refreshed += 1
    return new, refreshed


def _vnd(minor):
    return f"{int(minor):,}".replace(",", ".") + " đ"


def open_due(conn, org, *, today=None, limit=OPEN_PER_PASS):
    """Open a delivery case for active plans due within LEAD_DAYS; returns how many were opened."""
    today = today or local_today(conn)
    room = MAX_OPEN - int(conn.scalar(text("SELECT count(*) FROM cases WHERE process_key=:p AND status='open'"),
                                      {"p": PROCESS_KEY}))
    if room <= 0:
        return 0
    rows = conn.execute(text(f"""SELECT r.id, r.cycle_days, r.next_due, r.quantity, c.display_name, p.name AS product
      FROM recurring_plans r
      JOIN biz_customers c ON c.id = r.customer_id AND {biz_metrics._LIVE.format(t="c")}
      JOIN biz_products p ON p.id = r.product_id AND {biz_metrics._LIVE.format(t="p")}
      WHERE r.status = 'active' AND r.next_due <= :until
        AND r.last_order_on >= CAST(:today AS date) - CAST(:lapsed AS integer) * r.cycle_days
        AND NOT EXISTS (SELECT 1 FROM cases k WHERE k.process_key = :proc AND k.subject_type = :s
          AND k.subject_ref = r.id::text
          AND (k.status = 'open' OR k.created_at >= now() - make_interval(days => greatest(7, r.cycle_days / 2))))
      ORDER BY r.next_due, r.id LIMIT :limit"""),
                        {"until": today + timedelta(days=LEAD_DAYS), "today": today, "lapsed": LAPSED_CYCLES, "proc": PROCESS_KEY, "s": SUBJECT,
                         "limit": min(limit, room)}).mappings().all()
    opened = 0
    for r in rows:
        name, _hits = support.mask(sales_agent._display(r["display_name"], 60))
        product = sales_agent._display(r["product"], 60)
        quantity = f"{Decimal(str(r['quantity'])).normalize():f}"
        title = (f"Giao mực: {name} – {product} × {quantity} (chu kỳ ~{r['cycle_days']} ngày, "
                 f"đến hạn {r['next_due']:%d/%m/%Y})")
        who = cases.suggest_assignee(conn, org, "service")
        _id, created = cases.open_case(conn, org, INK, title=title[:200], assignee_type="user" if who else None,
                                       assignee_id=who, subject_type=SUBJECT, subject_ref=str(r["id"]))
        opened += int(created)
    return opened


def update_plan(conn, row, *, status=None, cycle_days=None, user_id):
    """Owner's choice on a plan: confirm/pause/dismiss, or set the cycle (then the data no longer changes it)."""
    values = {"id": row["id"], "by": user_id, "status": status or row["status"]}
    sets = ["status=:status", "updated_by=:by", "updated_at=now()", "version=version+1"]
    if cycle_days is not None:
        sets += ["cycle_days=:cycle", "basis='owner'", "next_due=last_order_on + :cycle"]
        values["cycle"] = cycle_days
    conn.execute(text(f"UPDATE recurring_plans SET {', '.join(sets)} WHERE id=:id"), values)


def local_today(conn):
    return datetime.now(ZoneInfo(biz_metrics._timezone(conn))).date()


def run(conn, org, on=None):
    """One worker pass in a tenant transaction: refresh plans, then open the cases due."""
    on = on or local_today(conn)
    infer(conn, org, on)
    return open_due(conn, org, today=on)


def due_organizations(engine):
    with engine.connect() as conn:
        return conn.execute(text("SELECT organization_id FROM source_organizations('order_lines')")).scalars().all()

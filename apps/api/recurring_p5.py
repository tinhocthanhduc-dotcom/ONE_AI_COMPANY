"""Recurring ink deliveries (ONE-087, ADR-0007 C07; docs/company/PROCESSES.md P5) -- REMOVED by ONE-094.

The owner decided on 10/12/2026 that recurring ink plans are Thanh Duc's own business, not a sales feature for
every client of ONE. ONE no longer infers plans or opens "Giao mực" cases, and the /org/recurring-plans API and the
web page are gone. What stays: the recurring_plans table (data is kept, nothing deleted) and the "ink" process
definition below, so cases opened before the removal still show their steps and close by themselves.

Original design, for the record:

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
from datetime import timedelta

import biz_metrics
import processes
from processes import DONE, CheckResult, Process, Step
from sqlalchemy import text

PROCESS_KEY = "ink"
SUBJECT = "plan"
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

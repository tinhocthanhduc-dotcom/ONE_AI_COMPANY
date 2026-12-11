"""Customers due to buy again, as a case process (ONE-085, ADR-0007 C06 PR1; PROCESSES.md P1).

Each day the worker looks at the synced order history (`biz_orders`, same rule as the Sales agent: median gap
between order days) and opens one "Khách đến hạn mua lại" case per customer whose next purchase is due within
LEAD_DAYS or already due (not long lapsed), best spenders first, at most MAX_OPEN open cases at a time:

  contact (person, Sales: nhắn/gọi khách) -> wait_reply (2 days) -> follow_up (person: nhắc lần 2)
    -> wait_call (3 days) -> call (person: gọi; closes with a reason when the customer will not buy)

At every step a check reads the orders: a new order of this customer since the case opened closes it
("ordered", with the order total). The Sales agent may still draft messages for the owner to approve (ONE-037);
nothing here sends anything, calls a model or writes back to the customer's software. A customer gets a new case
only after COOL_DOWN days since the last one, so a "không mua" answer is not asked again next morning.
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import biz_metrics
import cases
import processes
import sales_agent
import support
from processes import DONE, CheckResult, Process, Step
from sqlalchemy import text

PROCESS_KEY = "repurchase"
SUBJECT = "customer"
LEAD_DAYS = 7
LOOKBACK_DAYS = 730
WAIT_REPLY = timedelta(days=2)
WAIT_CALL = timedelta(days=3)
COOL_DOWN = 30  # days between two cases of the same customer
MAX_OPEN = 30  # open repurchase cases per organization (staff capacity, not a data limit)
OPEN_PER_PASS = 10
LOST = ("no_need", "bought_elsewhere", "price", "not_reached")
OUTCOMES = ("ordered", *LOST, "not_needed")
OTHER_SALES = ("winback", "upsell")  # ONE-109 (sales_push.py imports this module, so the keys are spelled here)


def ordered(conn, row):
    """Close when the customer has a live, not cancelled order placed since the case was opened (cases about a
    customer only: a quote for a new lead has none to watch)."""
    if row["subject_type"] != "customer" or not row["subject_ref"]:
        return None
    total = conn.scalar(text(f"""SELECT sum(o.total_minor) FROM biz_orders o
      WHERE o.customer_id = CAST(:c AS uuid) AND o.ordered_at >= :since
        AND NOT {biz_metrics._CANCELLED_SQL.format(col="o.status")} AND {biz_metrics._LIVE.format(t="o")}"""),
      {"c": row["subject_ref"], "since": row["created_at"], "cancelled": list(biz_metrics.CANCELLED)})
    if total is not None:
        return CheckResult(DONE, "Khách đã có đơn mới trong dữ liệu nguồn.", "ordered", int(total))
    return None


def _waited(conn, row, wait, then):
    result = ordered(conn, row)
    if result is not None:
        return result
    now = conn.scalar(text("SELECT clock_timestamp()"))
    return CheckResult(then, "Hết thời gian chờ, khách chưa đặt.") if now >= row["step_started_at"] + wait else None


def after_reply(conn, row):
    return _waited(conn, row, WAIT_REPLY, "follow_up")


def after_follow_up(conn, row):
    return _waited(conn, row, WAIT_CALL, "call")


H = timedelta(hours=1)
REPURCHASE = processes.register(Process(
    key=PROCESS_KEY, version=1, title="Khách đến hạn mua lại", outcomes=OUTCOMES,
    steps=(
        Step("contact", "Nhắn/gọi khách đến hạn mua lại (kênh khách đã đồng ý)", "sales", "person",
             timedelta(hours=24), ("wait_reply",), check=ordered, check_every=H),
        Step("wait_reply", "Chờ khách phản hồi hoặc đặt hàng (2 ngày)", "sales", "A", None, ("follow_up",),
             check=after_reply, check_every=H),
        Step("follow_up", "Nhắc lần 2 (nội dung khác lần 1)", "sales", "person", timedelta(hours=24), ("wait_call",),
             check=ordered, check_every=H),
        Step("wait_call", "Chờ thêm (3 ngày)", "sales", "A", None, ("call",), check=after_follow_up, check_every=H),
        Step("call", "Gọi điện cho khách; khách không mua thì ghi lý do", "sales", "person", timedelta(hours=48),
             (DONE,), check=ordered, check_every=H, assign_to="department", staff_outcomes=LOST),
    ),
))


def _vnd(minor):
    return f"{int(minor):,}".replace(",", ".") + " đ"


def open_due(conn, org, *, today=None, limit=OPEN_PER_PASS):
    """Open cases for customers due to buy again. Call in a tenant transaction. Returns the number opened."""
    room = MAX_OPEN - int(conn.scalar(text("SELECT count(*) FROM cases WHERE process_key=:p AND status='open'"),
                                      {"p": PROCESS_KEY}))
    if room <= 0:
        return 0
    tz = biz_metrics._timezone(conn)
    today = today or datetime.now(ZoneInfo(tz)).date()
    rows = conn.execute(text(f"""WITH o AS (
        SELECT o.customer_id, (o.ordered_at AT TIME ZONE :tz)::date AS d, o.total_minor FROM biz_orders o
        WHERE o.customer_id IS NOT NULL AND NOT {biz_metrics._CANCELLED_SQL.format(col="o.status")}
          AND {biz_metrics._LIVE.format(t="o")}
          AND o.ordered_at >= (CAST(:start AS date)::timestamp AT TIME ZONE :tz))
      SELECT o.customer_id, array_agg(DISTINCT o.d ORDER BY o.d) AS days, sum(o.total_minor) AS spend, c.display_name
      FROM o JOIN biz_customers c ON c.id = o.customer_id AND {biz_metrics._LIVE.format(t="c")}
      WHERE NOT EXISTS (SELECT 1 FROM cases k WHERE k.process_key = :p AND k.subject_type = :s
          AND k.subject_ref = o.customer_id::text
          AND (k.status = 'open' OR k.created_at >= now() - make_interval(days => :cool)))
        -- ONE-109: a customer someone already calls (win-back, upsell) is not called again for P1.
        AND NOT EXISTS (SELECT 1 FROM cases k WHERE k.process_key = ANY(:busy) AND k.subject_type = :s
          AND k.subject_ref = o.customer_id::text AND k.status = 'open')
      GROUP BY o.customer_id, c.display_name"""),
      {"tz": tz, "start": today - timedelta(days=LOOKBACK_DAYS), "p": PROCESS_KEY, "s": SUBJECT, "cool": COOL_DOWN,
       "busy": list(OTHER_SALES),
       "cancelled": list(biz_metrics.CANCELLED)}).mappings().all()
    due = []
    for r in rows:
        found = sales_agent.classify(list(r["days"]), today, LEAD_DAYS, None)
        if found and found[0] in ("due", "upcoming"):
            due.append((-int(r["spend"] or 0), str(r["customer_id"]), r, found))
    due.sort(key=lambda item: item[:2])
    opened = 0
    for _spend, _key, r, (_kind, cycle, due_date) in due[:min(limit, room)]:
        name, _hits = support.mask(" ".join(str(r["display_name"] or "").split())[:80])
        title = (f"Mời mua lại: {name} (chu kỳ ~{cycle} ngày, đến hạn {due_date.strftime('%d/%m/%Y')}, "
                 f"đã mua {_vnd(r['spend'] or 0)})")
        who = cases.suggest_assignee(conn, org, "sales")
        _id, created = cases.open_case(conn, org, REPURCHASE, title=title[:200], assignee_type="user" if who else None,
                                       assignee_id=who, subject_type=SUBJECT, subject_ref=str(r["customer_id"]))
        opened += int(created)
    return opened


def due_organizations(engine):
    with engine.connect() as conn:
        return conn.execute(text("SELECT organization_id FROM source_organizations('orders')")).scalars().all()

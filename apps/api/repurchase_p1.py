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

ONE-154 (Founder 13/12/2026, "Nhắc mực đúng khách"): staff record ink calls and periodic ink contracts in the sales
app (synced as biz_ink_calls, biz_contracts). No case opens for a customer who was called within CALLED_DAYS
(ordered, call back later, still has ink), said they buy elsewhere within ELSEWHERE_DAYS, or has an active contract
(ink comes on the contract's schedule). An open case closes when the app records "còn mực" (not_needed) or
"chuyển nơi khác" (bought_elsewhere) after it opened; "đặt mực" waits for the order, as before.
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import biz_metrics
import cases
import effect
import processes
import sales_agent
import send_switches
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
OTHER_SALES = ("winback", "upsell")
CALLED_DAYS = 14
CALLED_RESULTS = ("dat_muc", "hen_lai", "con_muc")  # "khong_nghe" (no answer) does not count as called
ELSEWHERE_DAYS = 90
CALL_OUTCOMES = {"con_muc": ("not_needed", "Khách báo còn mực (cuộc gọi ghi ở app bán hàng)."),
                 "chuyen_noi_khac": ("bought_elsewhere", "Khách báo đã chuyển nơi khác (cuộc gọi ghi ở app bán hàng).")}  # ONE-109 (sales_push.py imports this module, so the keys are spelled here)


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


def _call_result(conn, row):
    """ONE-154: the latest ink call the app recorded for this customer since the case opened, when it ends the case."""
    if row["subject_type"] != "customer" or not row["subject_ref"]:
        return None
    result = conn.scalar(text(f"""SELECT k.result FROM biz_ink_calls k WHERE k.customer_id = CAST(:c AS uuid)
      AND k.called_at >= :since AND k.result = ANY(:ends) AND {biz_metrics._LIVE.format(t="k")}
      ORDER BY k.called_at DESC LIMIT 1"""), {"c": row["subject_ref"], "since": row["created_at"], "ends": list(CALL_OUTCOMES)})
    if result is None:
        return None
    outcome, note = CALL_OUTCOMES[result]
    return CheckResult(DONE, note, outcome)


def watch(conn, row):
    """P1 steps: a new order closes the case ("ordered"), so does a call result that says the customer will not buy now."""
    return ordered(conn, row) or _call_result(conn, row)


def _waited(conn, row, wait, then):
    result = watch(conn, row)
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
             timedelta(hours=24), ("wait_reply",), check=watch, check_every=H),
        Step("wait_reply", "Chờ khách phản hồi hoặc đặt hàng (2 ngày)", "sales", "A", None, ("follow_up",),
             check=after_reply, check_every=H),
        Step("follow_up", "Nhắc lần 2 (nội dung khác lần 1)", "sales", "person", timedelta(hours=24), ("wait_call",),
             check=watch, check_every=H),
        Step("wait_call", "Chờ thêm (3 ngày)", "sales", "A", None, ("call",), check=after_follow_up, check_every=H),
        Step("call", "Gọi điện cho khách; khách không mua thì ghi lý do", "sales", "person", timedelta(hours=48),
             (DONE,), check=watch, check_every=H, assign_to="department", staff_outcomes=LOST),
    ),
))


def _vnd(minor):
    return f"{int(minor):,}".replace(",", ".") + " đ"


def close_idle(conn, org):
    """ONE-199 (A5): idle cases waiting for the owner close. Also runs while the process is switched off (ONE-231)."""
    cases.expire_owner_idle(conn, org, PROCESS_KEY, conn.scalar(text("SELECT clock_timestamp()")))


def open_due(conn, org, *, today=None, limit=OPEN_PER_PASS):
    """Open cases for customers due to buy again. Call in a tenant transaction. Returns the number opened."""
    close_idle(conn, org)  # a backlog for the owner stops new ones
    if cases.owner_backlog(conn, PROCESS_KEY) >= cases.OWNER_BACKLOG:
        return 0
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
        AND {biz_metrics.CONTACTABLE.format(t="c")}
      WHERE NOT EXISTS (SELECT 1 FROM cases k WHERE k.process_key = :p AND k.subject_type = :s
          AND k.subject_ref = o.customer_id::text
          AND (k.status = 'open' OR k.created_at >= now() - make_interval(days => :cool)))
        -- ONE-109: a customer someone already calls (win-back, upsell) is not called again for P1.
        AND NOT EXISTS (SELECT 1 FROM cases k WHERE k.process_key = ANY(:busy) AND k.subject_type = :s
          AND k.subject_ref = o.customer_id::text AND k.status = 'open')
        -- ONE-154: called recently, buys elsewhere, or on an active ink contract (data from the sales app).
        AND NOT EXISTS (SELECT 1 FROM biz_ink_calls k WHERE k.customer_id = o.customer_id AND {biz_metrics._LIVE.format(t="k")}
          AND ((k.result = ANY(:called) AND k.called_at >= now() - make_interval(days => :called_days))
            OR (k.result = 'chuyen_noi_khac' AND k.called_at >= now() - make_interval(days => :elsewhere_days))))
        AND NOT EXISTS (SELECT 1 FROM biz_contracts t WHERE t.customer_id = o.customer_id AND {biz_metrics._LIVE.format(t="t")}
          AND t.status = 'active' AND (t.apply_until IS NULL OR t.apply_until >= CAST(:today AS date)))
        -- ONE-240: the app wrote to this customer by itself in the last days; ONE waits.
        AND NOT {send_switches.app_wrote_sql("o.customer_id")}
        -- ONE-155 (review #328 M1): a control customer (of any of the three processes) is skipped until the cool-down passes.
        AND {effect.cooling_sql("o", "cool")}
      GROUP BY o.customer_id, c.display_name"""),
      {"tz": tz, "start": today - timedelta(days=LOOKBACK_DAYS), "p": PROCESS_KEY, "s": SUBJECT, "cool": COOL_DOWN,
       "busy": list(OTHER_SALES), "called": list(CALLED_RESULTS), "called_days": CALLED_DAYS,
       "elsewhere_days": ELSEWHERE_DAYS, "today": today,
       "cancelled": list(biz_metrics.CANCELLED)}).mappings().all()
    due = []
    for r in rows:
        found = sales_agent.classify(list(r["days"]), today, LEAD_DAYS, None)
        if found and found[0] in ("due", "upcoming"):
            due.append((-int(r["spend"] or 0), str(r["customer_id"]), r, found))
    due.sort(key=lambda item: item[:2])
    opened = 0
    split = effect.Splitter(conn, org, PROCESS_KEY)
    take = min(limit, room)
    for _spend, _key, r, (_kind, cycle, due_date) in due:
        if take <= 0:
            break
        if split.control(r["customer_id"]):  # ONE-155: control group, no case on purpose
            continue
        take -= 1
        name, _hits = support.mask(" ".join(str(r["display_name"] or "").split())[:80])
        title = (f"Mời mua lại: {name} (chu kỳ ~{cycle} ngày, đến hạn {due_date.strftime('%d/%m/%Y')}, "
                 f"đã mua {_vnd(r['spend'] or 0)})")
        who = cases.suggest_assignee(conn, org, "sales")
        case_id, created = cases.open_case(conn, org, REPURCHASE, title=title[:200], assignee_type="user" if who else None,
                                           assignee_id=who, subject_type=SUBJECT, subject_ref=str(r["customer_id"]))
        if created:
            split.opened(r["customer_id"], case_id)
        opened += int(created)
    return opened


def due_organizations(engine):
    with engine.connect() as conn:
        return conn.execute(text("SELECT organization_id FROM source_organizations('orders')")).scalars().all()

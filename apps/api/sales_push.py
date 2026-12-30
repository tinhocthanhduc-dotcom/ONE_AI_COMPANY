"""Win back lapsed customers and offer big customers a printer or an ink contract, as cases (ONE-109,
DATA-CONTRACT §85, PROCESSES P1b/P1c).

Two processes on top of the repurchase process (P1, which only keeps regular buyers buying), both for Sales:

- "winback" (Gọi lại khách lâu không mua): customers whose next purchase is overdue by more than a whole cycle
  (sales_agent.classify "lapsed", and at least LAPSED_MIN_DAYS since the last order), or who bought on one day only
  and not for SINGLE_AFTER_DAYS. The case carries a suggested year-end (or come-back) offer; any price below the
  list price goes through a quote case, where the owner decides (ONE-086).
- "upsell" (Chào máy in / hợp đồng mực): customers who bought on at least BIG_MIN_DAYS days in the last BIG_WINDOW
  days, ink on at least BIG_INK_DAYS of them, for at least BIG_MIN_SPEND, and still buy (last order within
  BIG_ACTIVE_DAYS). The expected value of the case is the customer's spend over the window, kept within
  EXPECTED_MIN..EXPECTED_MAX (10-30 million đồng).

Both lead to a quote: the person presses "Chuyển sang báo giá", which opens (or reuses) the customer's quote case
(P2: the owner approves; below 10 % margin, under the list price or a new customer over 20 million -> owner's price)
and moves this case to "quoting". The "quoting" step is entered only that way (Step.form_only), never by a plain
"Xong". At every step a new order of the customer since the case opened closes it "ordered" with the order total:
that is the money these cases brought (summary()). A closed quote without an order closes this case with the same
reason.

Each worker pass opens at most PER_DAY cases a Vietnam day and keeps at most MAX_OPEN open, per process; a customer
with an open repurchase, quote, win-back or upsell case is skipped (one person calls them at a time), and a
customer gets a new case of the same process only COOL_DOWN days after the last one. ONE sends nothing, calls no
model and writes nothing back to the business's software.
"""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import audit
import biz_metrics
import cases
import effect
import processes
import quote_p2
import repurchase_p1
import sales_agent
import support
from processes import DONE, CheckResult, Process, Step
from repurchase_p1 import LOST, ordered
from sqlalchemy import text

VN = ZoneInfo("Asia/Ho_Chi_Minh")
SUBJECT = "customer"
OUTCOMES = ("ordered", *LOST, "not_needed")
LOOKBACK_DAYS = 730
H = timedelta(hours=1)

# Win-back
WINBACK = "winback"
LAPSED_MIN_DAYS = 45  # a customer with a 5-day cycle is not "lâu không mua" after 10 days
SINGLE_AFTER_DAYS = 90  # one order day, nothing since
WINBACK_MIN_SPEND = 500_000  # đồng over the look-back: skip one-off walk-ins
WINBACK_PER_DAY = 10
WINBACK_MAX_OPEN = 30
WINBACK_COOL_DOWN = 60
WINBACK_WAIT = timedelta(days=5)

# Upsell (big customers)
UPSELL = "upsell"
BIG_WINDOW = 180
BIG_MIN_DAYS = 3
BIG_INK_DAYS = 2
BIG_MIN_SPEND = 6_000_000
BIG_ACTIVE_DAYS = 90
EXPECTED_MIN = 10_000_000
EXPECTED_MAX = 30_000_000
UPSELL_PER_DAY = 5
UPSELL_MAX_OPEN = 15
UPSELL_COOL_DOWN = 90
UPSELL_WAIT = timedelta(days=7)
# Ink and toner products by name or category (lower case, Vietnamese without and with accents).
INK_WORDS = ("mực", "muc in", "hộp mực", "toner", "cartridge", "ink", "drum", "trống")

# Customers already being called about buying: one person at a time.
BUSY_PROCESSES = (repurchase_p1.PROCESS_KEY, quote_p2.PROCESS_KEY, WINBACK, UPSELL)


def _quote_case(conn, row):
    """The customer's quote case opened from this case: the newest one opened since this step started."""
    return conn.execute(text("""SELECT status, outcome_code FROM cases WHERE process_key = :p AND subject_type = :s
        AND subject_ref = :r AND (status = 'open' OR closed_at >= :since)
      ORDER BY created_at DESC, id DESC LIMIT 1"""),
                        {"p": quote_p2.PROCESS_KEY, "s": SUBJECT, "r": row["subject_ref"],
                         "since": row["step_started_at"]}).mappings().first()


def follow_quote(conn, row):
    """On "quoting": an order closes the case with its total; a quote closed without one closes it with that reason."""
    result = ordered(conn, row)
    if result is not None:
        return result
    q = _quote_case(conn, row)
    if q is None or q["status"] != "open":
        code = q["outcome_code"] if q is not None and q["outcome_code"] in LOST else "not_needed"
        return CheckResult(DONE, "Việc báo giá đã đóng, khách chưa đặt.", code)
    return None


def _after(wait, then):
    def check(conn, row):
        result = ordered(conn, row)
        if result is not None:
            return result
        now = conn.scalar(text("SELECT clock_timestamp()"))
        return CheckResult(then, "Hết thời gian chờ, khách chưa đặt.") if now >= row["step_started_at"] + wait else None
    return check


def _quoting():
    return Step("quoting", "Đang báo giá (Việc báo giá riêng; chờ khách đặt)", "sales", "A", None, (DONE,),
                check=follow_quote, check_every=H, form_only=True)


WINBACK_PROCESS = processes.register(Process(
    key=WINBACK, version=1, title="Gọi lại khách lâu không mua", outcomes=OUTCOMES,
    steps=(
        Step("call", "Gọi khách lâu không mua, hỏi lý do và chào ưu đãi", "sales", "person", timedelta(hours=48),
             ("wait", "quoting", DONE), check=ordered, check_every=H, staff_outcomes=LOST),
        Step("wait", "Chờ khách cân nhắc hoặc đặt hàng (5 ngày)", "sales", "A", None, ("call_again",),
             check=_after(WINBACK_WAIT, "call_again"), check_every=H),
        Step("call_again", "Gọi lại lần 2; khách không mua thì ghi lý do", "sales", "person", timedelta(hours=48),
             ("quoting", DONE), check=ordered, check_every=H, staff_outcomes=LOST),
        _quoting(),
    ),
))

UPSELL_PROCESS = processes.register(Process(
    key=UPSELL, version=1, title="Chào máy in / hợp đồng mực khách lớn", outcomes=OUTCOMES,
    steps=(
        Step("offer", "Gọi/ghé khách lớn: chào máy in mới hoặc hợp đồng mực định kỳ", "sales", "person",
             timedelta(hours=72), ("wait", "quoting", DONE), check=ordered, check_every=H, staff_outcomes=LOST),
        Step("wait", "Chờ khách cân nhắc (7 ngày)", "sales", "A", None, ("call_again",),
             check=_after(UPSELL_WAIT, "call_again"), check_every=H),
        Step("call_again", "Gọi lại chốt nhu cầu; khách không cần thì ghi lý do", "sales", "person",
             timedelta(hours=48), ("quoting", DONE), check=ordered, check_every=H, staff_outcomes=LOST),
        _quoting(),
    ),
))

PROCESSES = {WINBACK: WINBACK_PROCESS, UPSELL: UPSELL_PROCESS}


def offer_hint(today):
    """The suggested offer of a win-back case (no price: a price under the list price is the owner's, in a quote)."""
    season = "cuối năm" if today.month in (11, 12, 1) else "quay lại"
    return (f"Gợi ý ưu đãi {season}: hỏi khách vì sao lâu không mua, chào ưu đãi {season} (vd tặng vệ sinh máy, "
            "nạp mực kèm, giảm giá khi lấy số lượng). Khách quan tâm thì bấm \"Chuyển sang báo giá\": giá dưới niêm "
            "yết hoặc lãi dưới 10% sẽ chờ chủ quyết.")


UPSELL_HINT = ("Gợi ý: khách mua mực đều. Chào (1) máy in mới/thay máy cũ nếu máy hay hỏng hoặc in nhiều, "
               "(2) hợp đồng mực định kỳ (giao tận nơi, giá cố định 6–12 tháng). Khách quan tâm thì bấm "
               "\"Chuyển sang báo giá\"; giá do chủ duyệt.")


def expected_minor(spend):
    return max(EXPECTED_MIN, min(EXPECTED_MAX, int(spend or 0)))


def _vnd(minor):
    return f"{int(minor):,}".replace(",", ".") + " đ"


def _million(minor):
    return f"{int(minor) / 1_000_000:.0f}tr"


def _room(conn, process_key, per_day, max_open, now):
    tz = ZoneInfo(biz_metrics._timezone(conn))  # review #239 I2: same day as the candidates
    day_start = datetime.combine(now.astimezone(tz).date(), datetime.min.time(), tzinfo=tz)
    opened_today = conn.scalar(text("SELECT count(*) FROM cases WHERE process_key=:p AND created_at >= :since"),
                               {"p": process_key, "since": day_start})
    open_now = conn.scalar(text("SELECT count(*) FROM cases WHERE process_key=:p AND status='open'"), {"p": process_key})
    if cases.owner_backlog(conn, process_key) >= cases.OWNER_BACKLOG:  # ONE-199 (A5)
        return 0
    return min(per_day - int(opened_today), max_open - int(open_now))


def _history(conn, tz, start, process_key, cool_down):
    """Per customer since `start`: order days, spend, ink days, code, name; skips busy and cooling-down customers."""
    ink = [f"%{w}%" for w in INK_WORDS]
    return conn.execute(text(f"""WITH o AS (
        SELECT o.id, o.customer_id, (o.ordered_at AT TIME ZONE :tz)::date AS d, o.total_minor FROM biz_orders o
        WHERE o.customer_id IS NOT NULL AND NOT {biz_metrics._CANCELLED_SQL.format(col="o.status")}
          AND {biz_metrics._LIVE.format(t="o")}
          AND o.ordered_at >= (CAST(:start AS date)::timestamp AT TIME ZONE :tz))
      SELECT o.customer_id, array_agg(DISTINCT o.d ORDER BY o.d) AS days, sum(o.total_minor) AS spend,
        c.code, c.display_name
      FROM o JOIN biz_customers c ON c.id = o.customer_id AND {biz_metrics._LIVE.format(t="c")}
        AND {biz_metrics.CONTACTABLE.format(t="c")}
      WHERE NOT EXISTS (SELECT 1 FROM cases k WHERE k.subject_type = :s AND k.subject_ref = o.customer_id::text
          AND k.status = 'open' AND k.process_key = ANY(:busy))
        AND NOT EXISTS (SELECT 1 FROM cases k WHERE k.subject_type = :s AND k.subject_ref = o.customer_id::text
          AND k.process_key = :p AND k.created_at >= now() - make_interval(days => :cool))
        AND {effect.cooling_sql("o", "cool")}
      GROUP BY o.customer_id, c.code, c.display_name"""),
                        {"tz": tz, "start": start, "s": SUBJECT, "busy": list(BUSY_PROCESSES), "p": process_key,
                         "cool": cool_down, "cancelled": list(biz_metrics.CANCELLED)}).mappings().all(), \
        _ink_days(conn, tz, start, ink)


def _ink_days(conn, tz, start, ink):
    rows = conn.execute(text(f"""SELECT o.customer_id, count(DISTINCT (o.ordered_at AT TIME ZONE :tz)::date) AS n
      FROM biz_orders o JOIN biz_order_lines l ON l.order_id = o.id AND {biz_metrics._LIVE.format(t="l")}
      JOIN biz_products p ON p.id = l.product_id AND {biz_metrics._LIVE.format(t="p")}
      WHERE o.customer_id IS NOT NULL AND NOT {biz_metrics._CANCELLED_SQL.format(col="o.status")}
        AND {biz_metrics._LIVE.format(t="o")} AND o.ordered_at >= (CAST(:start AS date)::timestamp AT TIME ZONE :tz)
        AND lower(coalesce(p.category, '') || ' ' || p.name) LIKE ANY(:ink)
      GROUP BY o.customer_id"""), {"tz": tz, "start": start, "ink": ink,
                                   "cancelled": list(biz_metrics.CANCELLED)}).all()
    return {str(r.customer_id): int(r.n) for r in rows}


def _label(r):
    name = support.mask(sales_agent._display(r["display_name"], 80))[0]
    code = " ".join(str(r["code"] or "").split())[:40]
    return f"{name} (mã {code})" if code else name


def _open(conn, org, process, title, customer_id, note, split):
    who = cases.suggest_assignee(conn, org, "sales")
    case_id, created = cases.open_case(conn, org, process, title=title[:200], assignee_type="user" if who else None,
                                       assignee_id=who, subject_type=SUBJECT, subject_ref=customer_id, note=note)
    if created:
        split.opened(customer_id, case_id)
    return int(created)


def _treated(candidates, room, split):
    """ONE-155: walk the candidates in order; record control customers (no case) where met, up to `room` others."""
    out = []
    for item in candidates:
        if len(out) >= room:
            break
        if not split.control(item[1]):
            out.append(item)
    return out


def winback_candidates(conn, today):
    """[(spend, customer_id, row, kind_text)] of lapsed customers, biggest spenders first."""
    tz = biz_metrics._timezone(conn)
    rows, _ink = _history(conn, tz, today - timedelta(days=LOOKBACK_DAYS), WINBACK, WINBACK_COOL_DOWN)
    out = []
    for r in rows:
        days = list(r["days"])
        spend = int(r["spend"] or 0)
        since = (today - days[-1]).days
        if spend < WINBACK_MIN_SPEND or since < LAPSED_MIN_DAYS:
            continue
        if len(days) == 1:
            if since < SINGLE_AFTER_DAYS:
                continue
            why = f"mua 1 lần, {since} ngày chưa quay lại"
        else:
            found = sales_agent.classify(days, today, 0, None)
            if not found or found[0] != "lapsed":
                continue
            why = f"chu kỳ ~{found[1]} ngày, {since} ngày chưa mua"
        out.append((spend, str(r["customer_id"]), r, why))
    out.sort(key=lambda item: (-item[0], item[1]))
    return out


def upsell_candidates(conn, today):
    """[(spend, customer_id, row, ink_days)] of big, regular ink buyers, biggest spenders first."""
    tz = biz_metrics._timezone(conn)
    rows, ink = _history(conn, tz, today - timedelta(days=BIG_WINDOW), UPSELL, UPSELL_COOL_DOWN)
    out = []
    for r in rows:
        days = list(r["days"])
        spend = int(r["spend"] or 0)
        cid = str(r["customer_id"])
        if len(days) < BIG_MIN_DAYS or spend < BIG_MIN_SPEND or ink.get(cid, 0) < BIG_INK_DAYS:
            continue
        if (today - days[-1]).days > BIG_ACTIVE_DAYS:
            continue
        out.append((spend, cid, r, ink[cid]))
    out.sort(key=lambda item: (-item[0], item[1]))
    return out


def close_idle(conn, org, now=None):
    """ONE-199 (A5): idle cases waiting for the owner close. Also runs while the process is switched off (ONE-243)."""
    now = now or conn.scalar(text("SELECT clock_timestamp()"))
    for key in (UPSELL, WINBACK):
        cases.expire_owner_idle(conn, org, key, now)


def open_due(conn, org, now=None):
    """Open today's win-back and upsell cases. Call in a tenant transaction. Returns {process: opened}."""
    now = now or conn.scalar(text("SELECT clock_timestamp()"))
    today = now.astimezone(ZoneInfo(biz_metrics._timezone(conn))).date()
    opened = {WINBACK: 0, UPSELL: 0}
    close_idle(conn, org, now)  # idle cases waiting for the owner close first
    # Upsell first: a big customer is worth more, and is then busy for the win-back pass.
    room = _room(conn, UPSELL, UPSELL_PER_DAY, UPSELL_MAX_OPEN, now)
    split = effect.Splitter(conn, org, UPSELL, now)
    for spend, cid, r, ink_days in (_treated(upsell_candidates(conn, today), room, split) if room > 0 else []):
        value = expected_minor(spend)
        title = (f"Chào máy in/hợp đồng mực: {_label(r)} · 6 tháng mua {_vnd(spend)}, {ink_days} lần mực · "
                 f"dự kiến ~{_million(value)}")
        opened[UPSELL] += _open(conn, org, UPSELL_PROCESS, title, cid, UPSELL_HINT, split)
    room = _room(conn, WINBACK, WINBACK_PER_DAY, WINBACK_MAX_OPEN, now)
    split = effect.Splitter(conn, org, WINBACK, now)
    for spend, cid, r, why in (_treated(winback_candidates(conn, today), room, split) if room > 0 else []):
        title = f"Gọi lại khách cũ: {_label(r)} · {why} · đã mua {_vnd(spend)}"
        opened[WINBACK] += _open(conn, org, WINBACK_PROCESS, title, cid, offer_hint(today), split)
    return opened


def to_quote(conn, org, row, *, user_id, note=""):
    """Open (or reuse) the customer's quote case and move this case to "quoting". The quote goes to the person who
    pressed the button (they enter and send it). Returns (quote_case_id, created)."""
    process, step = cases._process_step(row)
    if process.key not in PROCESSES or "quoting" not in step.next:
        raise cases.CaseError("step")
    if row["subject_type"] != SUBJECT or not row["subject_ref"]:
        raise cases.CaseError("step")
    title = "Báo giá: " + row["title"].split(":", 1)[-1].split("·")[0].strip()
    quote_id, created = quote_p2.open_for(conn, org, title=title[:200], customer_id=row["subject_ref"],
                                          assignee_id=user_id, created_by=user_id,
                                          note=f"Từ Việc \"{process.title}\". {note}".strip()[:cases.MAX_NOTE])
    cases.advance(conn, org, row, "quoting", actor_type="user", actor_id=user_id,
                  note=("Đã mở Việc báo giá." if created else "Khách đã có Việc báo giá đang mở.")
                  + (f" {note}" if note else ""))
    audit.record(conn, org, "case.to_quote", actor_id=user_id, target_type="case", target_id=row["id"],
                 metadata={"process": process.key, "quote_case": str(quote_id), "created": created})
    return quote_id, created


def month_range(month):
    start = date(month.year, month.month, 1)
    stop = date(start.year + (start.month == 12), start.month % 12 + 1, 1)
    return (datetime.combine(start, datetime.min.time(), tzinfo=VN),
            datetime.combine(stop, datetime.min.time(), tzinfo=VN))


def summary(conn, month):
    """Per process, for a Vietnam month: cases opened, still open, moved to a quote, closed with an order and the
    money of those orders (closed in the month), and closes without an order by reason. `money_minor` counts only
    cases closed by the order data; an admin's hand-closed "ordered" amount is `manual_money_minor` (review #239 I1)."""
    start, stop = month_range(month)
    out = {}
    for key, process in PROCESSES.items():
        r = conn.execute(text("""SELECT
            count(*) FILTER (WHERE created_at >= :start AND created_at < :stop) AS opened,
            count(*) FILTER (WHERE status = 'open') AS open_now,
            count(*) FILTER (WHERE status = 'done' AND outcome_code = 'ordered' AND closed_at >= :start
              AND closed_at < :stop) AS ordered,
            coalesce(sum(outcome_amount_minor) FILTER (WHERE status = 'done' AND outcome_code = 'ordered'
              AND closed_by IS NULL AND closed_at >= :start AND closed_at < :stop), 0) AS money_minor,
            coalesce(sum(outcome_amount_minor) FILTER (WHERE status = 'done' AND outcome_code = 'ordered'
              AND closed_by IS NOT NULL AND closed_at >= :start AND closed_at < :stop), 0) AS manual_money_minor
          FROM cases WHERE process_key = :p"""), {"p": key, "start": start, "stop": stop}).mappings().one()
        quoted = conn.scalar(text("""SELECT count(DISTINCT e.case_id) FROM case_events e JOIN cases c ON c.id = e.case_id
          WHERE c.process_key = :p AND e.to_step = 'quoting' AND e.created_at >= :start AND e.created_at < :stop"""),
                             {"p": key, "start": start, "stop": stop})
        lost = conn.execute(text("""SELECT outcome_code, count(*) AS n FROM cases WHERE process_key = :p
            AND status = 'done' AND outcome_code <> 'ordered' AND closed_at >= :start AND closed_at < :stop
          GROUP BY outcome_code ORDER BY outcome_code"""), {"p": key, "start": start, "stop": stop}).all()
        out[key] = {"title": process.title, "opened": int(r["opened"]), "open_now": int(r["open_now"]),
                    "quoted": int(quoted or 0), "ordered": int(r["ordered"]), "money_minor": int(r["money_minor"]),
                    "manual_money_minor": int(r["manual_money_minor"]),
                    "lost": {row.outcome_code: int(row.n) for row in lost}}
    total = sum(v["money_minor"] for v in out.values())
    manual = sum(v["manual_money_minor"] for v in out.values())
    limits = {WINBACK: {"per_day": WINBACK_PER_DAY, "max_open": WINBACK_MAX_OPEN},
              UPSELL: {"per_day": UPSELL_PER_DAY, "max_open": UPSELL_MAX_OPEN,
                       "expected_min_minor": EXPECTED_MIN, "expected_max_minor": EXPECTED_MAX}}
    return {"month": month.strftime("%Y-%m"), "processes": out, "money_minor": total, "manual_money_minor": manual,
            "limits": limits}


def due_organizations(engine):
    """Organizations with an orders source (only they have customers to call)."""
    with engine.connect() as conn:
        return conn.execute(text("SELECT organization_id FROM source_organizations('orders')")).scalars().all()

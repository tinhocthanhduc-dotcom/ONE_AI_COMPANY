"""ONE-155: what the ONE cases bring in money, measured against a control group (DATA-CONTRACT §105).

Old customers (Founder 13/12/2026: "10%, chỉ khách cũ, trừ thu nợ"): when a customer becomes eligible for a sales case
(repurchase P1, win-back, upsell), a fixed share of them (holdout_pct, default DEFAULT_PCT) gets no case on purpose. The
split is a hash of organization, customer and quarter, so it does not depend on who looks or when within the quarter,
and one customer is in the same arm for all three processes (a control customer is not called by another of them).
The passes walk their candidates in their own order and record control customers where they meet them, so both arms
come from the same ranks. A control customer is not looked at again by the same process until its cool-down passes.

The report compares, for customers eligible in a period whose WINDOW_DAYS have passed, the share who bought and the
money they spent in the WINDOW_DAYS after: extra money = (money per customer with ONE - per control customer) x
customers with ONE. Fewer than MIN_CONTROL control customers -> no extra-money figure ("chưa đủ mẫu").

New customers (first order after an inquiry, counted_new) count directly: no control group. Debt collection has no
control group either (all debts are chased); the report shows what the collection cases closed as paid, apart.
"""
import hashlib
from datetime import date, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import biz_metrics
from sqlalchemy import text

VN = ZoneInfo("Asia/Ho_Chi_Minh")
DEFAULT_PCT = 10
MAX_PCT = 20
WINDOW_DAYS = 30
MIN_CONTROL = 20
PROCESSES = ("repurchase", "winback", "upsell")
TITLES = {"repurchase": "Khách đến hạn mua lại", "winback": "Gọi lại khách lâu không mua",
          "upsell": "Chào máy in / hợp đồng mực khách lớn"}


def holdout_pct(conn):
    value = conn.scalar(text("SELECT holdout_pct FROM effect_settings"))
    return DEFAULT_PCT if value is None else int(value)


def quarter(moment):
    local = moment.astimezone(VN)
    return f"{local.year}Q{(local.month - 1) // 3 + 1}"


def is_control(org, customer_id, moment, pct):
    if pct <= 0:
        return False
    digest = hashlib.sha256(f"effect:{org}:{customer_id}:{quarter(moment)}".encode()).digest()
    return int.from_bytes(digest[:8], "big") % 100 < pct


class Splitter:
    """Used by a case pass in its tenant transaction: `control(customer_id)` records and returns True for a control
    customer (open no case); `opened(customer_id, case_id)` records a case opened for the ONE arm."""

    def __init__(self, conn, org, process_key, now=None):
        if process_key not in PROCESSES:
            raise ValueError(process_key)
        self.conn, self.org, self.process_key = conn, org, process_key
        self.now = now or conn.scalar(text("SELECT clock_timestamp()"))
        self.pct = holdout_pct(conn)

    def _add(self, customer_id, arm, case_id):
        self.conn.execute(text("""INSERT INTO effect_assignments(id, organization_id, process_key, customer_id, arm,
            holdout_pct, eligible_at, case_id) VALUES (:id, :org, :p, CAST(:c AS uuid), :arm, :pct, :at, :case)"""),
                          {"id": uuid4(), "org": self.org, "p": self.process_key, "c": str(customer_id), "arm": arm,
                           "pct": self.pct, "at": self.now, "case": case_id})

    def control(self, customer_id):
        if not is_control(self.org, customer_id, self.now, self.pct):
            return False
        self._add(customer_id, "control", None)
        return True

    def opened(self, customer_id, case_id):
        self._add(customer_id, "one", case_id)


def cooling_sql(alias, cool_param):
    """SQL: no control row for the customer (`alias`.customer_id) within the cool-down, in ANY of the processes.
    Review #328 M1: a customer with an open case in one process is skipped by the others ("busy"); a control customer
    must be skipped the same way, or the control group of one process collects customers the ONE arm never has."""
    return f"""NOT EXISTS (SELECT 1 FROM effect_assignments h
          WHERE h.customer_id = {alias}.customer_id AND h.arm = 'control'
          AND h.eligible_at >= now() - make_interval(days => :{cool_param}))"""


CONTROL_RECENT_DAYS = 90  # the sales agent leaves out control customers recorded within this many days


def recent_control(conn):
    """Customer ids recorded as control within CONTROL_RECENT_DAYS (review #328 L2: the sales agent skips them)."""
    return {str(c) for c in conn.execute(text("""SELECT DISTINCT customer_id FROM effect_assignments
      WHERE arm = 'control' AND eligible_at >= now() - make_interval(days => :d)"""),
                                          {"d": CONTROL_RECENT_DAYS}).scalars()}


def _arms(conn, start, stop, cutoff, per_process=True):
    """Per process (or, per_process=False, once per customer: the first time in the period, review #328 M1) and arm:
    customers eligible in [start, stop), how many have WINDOW_DAYS behind them (matured), how many of those bought
    and the money they spent in the window."""
    key = "process_key, customer_id" if per_process else "customer_id"
    rows = conn.execute(text(f"""WITH a AS (
        SELECT DISTINCT ON ({key}) {"process_key" if per_process else "'all'"} AS process_key, customer_id, arm,
          eligible_at FROM effect_assignments
        WHERE eligible_at >= :start AND eligible_at < :stop
        ORDER BY {key}, eligible_at)
      SELECT a.process_key, a.arm, count(*) AS customers,
        count(*) FILTER (WHERE a.eligible_at <= :cutoff) AS matured,
        count(*) FILTER (WHERE a.eligible_at <= :cutoff AND s.money IS NOT NULL) AS buyers,
        coalesce(sum(s.money) FILTER (WHERE a.eligible_at <= :cutoff), 0) AS money_minor
      FROM a LEFT JOIN LATERAL (SELECT sum(o.total_minor) AS money FROM biz_orders o
          WHERE o.customer_id = a.customer_id AND o.ordered_at > a.eligible_at
            AND o.ordered_at <= a.eligible_at + make_interval(days => :window)
            AND NOT {biz_metrics._CANCELLED_SQL.format(col="o.status")} AND {biz_metrics._LIVE.format(t="o")}) s ON true
      GROUP BY a.process_key, a.arm"""),
                        {"start": start, "stop": stop, "cutoff": cutoff, "window": WINDOW_DAYS,
                         "cancelled": list(biz_metrics.CANCELLED)}).mappings().all()
    out = {p: {arm: {"customers": 0, "matured": 0, "buyers": 0, "money_minor": 0} for arm in ("one", "control")}
           for p in (PROCESSES if per_process else ("all",))}
    for r in rows:
        out[r["process_key"]][r["arm"]] = {"customers": int(r["customers"]), "matured": int(r["matured"]),
                                           "buyers": int(r["buyers"]), "money_minor": int(r["money_minor"])}
    return out


def compare(one, control):
    """Rates and the extra money of the ONE arm; None where the control group is too small."""
    def rate(arm):
        return round(arm["buyers"] / arm["matured"], 4) if arm["matured"] else None

    def per(arm):
        return arm["money_minor"] // arm["matured"] if arm["matured"] else None

    enough = control["matured"] >= MIN_CONTROL and one["matured"] > 0
    extra = (per(one) - per(control)) * one["matured"] if enough else None
    return {"one": one | {"buy_rate": rate(one), "money_per_customer_minor": per(one)},
            "control": control | {"buy_rate": rate(control), "money_per_customer_minor": per(control)},
            "enough": enough, "extra_minor": extra}


def _new_customers(conn, start, stop):
    r = conn.execute(text("""SELECT count(*) AS customers, coalesce(sum(first_order_minor), 0) AS money
      FROM inquiries WHERE counted_new AND first_order_at >= :start AND first_order_at < :stop"""),
                     {"start": start, "stop": stop}).mappings().one()
    by_source = conn.execute(text("""SELECT source, count(*) AS customers, coalesce(sum(first_order_minor), 0) AS money
      FROM inquiries WHERE counted_new AND first_order_at >= :start AND first_order_at < :stop
      GROUP BY source ORDER BY count(*) DESC, source"""), {"start": start, "stop": stop}).mappings().all()
    return {"customers": int(r["customers"]), "first_orders_minor": int(r["money"]),
            "by_source": [{"source": x["source"], "customers": int(x["customers"]),
                           "first_orders_minor": int(x["money"])} for x in by_source]}


def _collections(conn, start, stop):
    """Collection cases closed paid / partly paid in the period; the money is what was open when the case opened
    (collection_subjects), capped by what the close recorded, so earlier payments are not counted."""
    r = conn.execute(text("""SELECT count(*) AS cases,
        coalesce(sum(CASE WHEN s.open_minor IS NULL THEN k.outcome_amount_minor
                          ELSE least(s.open_minor, coalesce(k.outcome_amount_minor, s.open_minor)) END), 0) AS money
      FROM cases k LEFT JOIN collection_subjects s ON s.case_id = k.id
      WHERE k.process_key = 'collect' AND k.status = 'done' AND k.outcome_code IN ('paid', 'partly_paid')
        AND k.closed_at >= :start AND k.closed_at < :stop"""), {"start": start, "stop": stop}).mappings().one()
    return {"cases": int(r["cases"]), "money_minor": int(r["money"] or 0)}


def month_range(month):
    first = date(month.year, month.month, 1)
    nxt = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
    return (datetime.combine(first, datetime.min.time(), tzinfo=VN),
            datetime.combine(nxt, datetime.min.time(), tzinfo=VN))


def report(conn, month, now=None):
    """The month's effect (customers eligible / new customers / debts closed in the Vietnam month) and the same since
    the first assignment. Read-only."""
    now = now or conn.scalar(text("SELECT clock_timestamp()"))
    cutoff = now - timedelta(days=WINDOW_DAYS)
    start, stop = month_range(month)
    first = conn.scalar(text("SELECT min(eligible_at) FROM effect_assignments"))

    def block(a, b):
        arms = _arms(conn, a, b, cutoff)
        old = {p: compare(arms[p]["one"], arms[p]["control"]) | {"title": TITLES[p]} for p in PROCESSES}
        total = _arms(conn, a, b, cutoff, per_process=False)["all"]  # each customer once
        old_total = compare(total["one"], total["control"])
        new = _new_customers(conn, a, b)
        extra = (old_total["extra_minor"] or 0) + new["first_orders_minor"]
        return {"old_customers": {"processes": old, "total": old_total}, "new_customers": new,
                "collections": _collections(conn, a, b), "extra_minor": extra}

    data = {"month": month.strftime("%Y-%m"), "holdout_pct": holdout_pct(conn), "default_pct": DEFAULT_PCT,
            "max_pct": MAX_PCT, "window_days": WINDOW_DAYS, "min_control": MIN_CONTROL,
            "started_at": first.isoformat() if first else None, "month_data": block(start, stop)}
    data["since_start"] = block(first, now + timedelta(seconds=1)) if first else None
    return data


def set_pct(conn, org, pct, user_id):
    """Owner sets the control share. Returns the previous value."""
    if not 0 <= int(pct) <= MAX_PCT:
        raise ValueError("pct")
    before = holdout_pct(conn)
    conn.execute(text("""INSERT INTO effect_settings(organization_id, holdout_pct, updated_by) VALUES (:org, :pct, :u)
      ON CONFLICT (organization_id) DO UPDATE SET holdout_pct = EXCLUDED.holdout_pct, updated_by = EXCLUDED.updated_by,
        updated_at = now()"""), {"org": org, "pct": int(pct), "u": user_id})
    return before

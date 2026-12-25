"""ONE-224: what ONE brought in each week, less what it cost: one figure per week (DATA-CONTRACT §148).

Read-only, computed by code; no model, nothing sent. Weeks are Monday to Sunday, Vietnam time, whole weeks only.

- Old customers: a week alone has too few control customers to compare, so the difference per customer comes from
  everything measured since the start (effect.compare, each customer once) and is multiplied by the customers whose
  WINDOW_DAYS ended in the week. Too small a control group -> None, never 0.
- New customers: first orders after an inquiry, all of the money (as effect.report counts them, no control group).
- These are sales, not profit. Net = sales x the gross margin of the last whole month the management app sent - AI cost.
  No margin -> no net figure. ONE does not guess one.
- Debts closed by collection cases are shown apart and never added: that money was owed already.
- Owner minutes: from the owner's audited actions; actions at most GAP_MINUTES apart are one sitting, and a sitting
  counts one minute more than the time between its first and last action. Reading without acting is not seen, so it
  is a low estimate.
"""
from datetime import date, datetime, time, timedelta

import app_pl
import cost_report
import effect
from sqlalchemy import text

MAX_WEEKS = 8
GAP_MINUTES = 10
TZ = "Asia/Ho_Chi_Minh"


def monday(day):
    return day - timedelta(days=day.weekday())


def _start(day):
    return datetime.combine(day, time.min, tzinfo=effect.VN)


def _matured(conn, first, stop):
    """{Monday: customers with a ONE case (each once, by their first time) whose window ended in that week}."""
    rows = conn.execute(text(f"""WITH a AS (SELECT DISTINCT ON (customer_id) customer_id, arm, eligible_at
        FROM effect_assignments ORDER BY customer_id, eligible_at),
      m AS (SELECT eligible_at + make_interval(days => :window) AS done_at FROM a WHERE arm = 'one')
      SELECT date_trunc('week', done_at AT TIME ZONE '{TZ}')::date AS week, count(*) AS n FROM m
      WHERE done_at >= :first AND done_at < :stop GROUP BY 1"""),
                        {"window": effect.WINDOW_DAYS, "first": _start(first), "stop": _start(stop)}).all()
    return {r.week: int(r.n) for r in rows}


def _ai_cost(conn, first, stop):
    """{Monday: AI money}: what calls cost, and what is still held for calls whose cost is not known yet."""
    rows = conn.execute(text(f"""{cost_report._CALLS}
      SELECT date_trunc('week', day)::date AS week,
        coalesce(sum(coalesce(actual, 0) + CASE WHEN released THEN 0 ELSE reserved END), 0)::bigint AS money
      FROM calls GROUP BY 1"""), {"start": first, "stop": stop}).all()
    return {r.week: int(r.money) for r in rows}


def _owner_minutes(conn, first, stop):
    rows = conn.execute(text(f"""WITH e AS (
        SELECT a.actor_id, a.created_at, lag(a.created_at) OVER (PARTITION BY a.actor_id ORDER BY a.created_at, a.id) AS prev
        FROM audit_events a JOIN memberships m ON m.organization_id = a.organization_id AND m.user_id = a.actor_id
        WHERE a.actor_type = 'user' AND m.role = 'owner' AND a.created_at >= :first AND a.created_at < :stop)
      SELECT date_trunc('week', created_at AT TIME ZONE '{TZ}')::date AS week,
        ceil(sum(CASE WHEN prev IS NOT NULL AND created_at - prev <= make_interval(mins => :gap)
                      THEN extract(epoch FROM created_at - prev) / 60 ELSE 1 END))::int AS minutes
      FROM e GROUP BY 1"""), {"first": _start(first), "stop": _start(stop), "gap": GAP_MINUTES}).all()
    return {r.week: int(r.minutes) for r in rows}


def _margin(conn, day):
    """(percent, "YYYY-MM") of the latest whole month with sales in the last three, or (None, None)."""
    this = day.replace(day=1)
    first = date(this.year - (this.month <= 3), (this.month - 4) % 12 + 1, 1)
    months = app_pl.months(conn, first, this - timedelta(days=1))
    for key in sorted(months, reverse=True):
        if months[key]["gross_percent"] is not None:
            return months[key]["gross_percent"], key
    return None, None


def weeks(conn, day, count=MAX_WEEKS, now=None):
    """The last `count` whole weeks before the Vietnam date `day`, newest first."""
    now = now or conn.scalar(text("SELECT clock_timestamp()"))
    stop = monday(day)
    first = stop - timedelta(weeks=count)
    started = conn.scalar(text("SELECT min(eligible_at) FROM effect_assignments"))
    per_customer, control = None, 0
    if started:
        arms = effect._arms(conn, started, now + timedelta(seconds=1), now - timedelta(days=effect.WINDOW_DAYS),
                            per_process=False)["all"]
        total = effect.compare(arms["one"], arms["control"])
        control = arms["control"]["matured"]
        if total["enough"]:
            per_customer = total["one"]["money_per_customer_minor"] - total["control"]["money_per_customer_minor"]
    matured, cost, minutes = _matured(conn, first, stop), _ai_cost(conn, first, stop), _owner_minutes(conn, first, stop)
    margin, margin_month = _margin(conn, day)
    out = []
    for i in range(1, count + 1):
        week = stop - timedelta(weeks=i)
        a, b = _start(week), _start(week + timedelta(days=7))
        new = effect._new_customers(conn, a, b)
        old = None if per_customer is None else per_customer * matured.get(week, 0)
        extra = (old or 0) + new["first_orders_minor"]
        ai = cost.get(week, 0)
        out.append({
            "from": week.isoformat(), "to": (week + timedelta(days=6)).isoformat(),
            "old_customers": matured.get(week, 0), "old_extra_minor": old,
            "new_customers": new["customers"], "new_orders_minor": new["first_orders_minor"],
            "extra_minor": extra, "ai_cost_minor": ai,
            "net_minor": None if margin is None else round(extra * margin / 100) - ai,
            "collected": effect._collections(conn, a, b), "owner_minutes": minutes.get(week, 0)})
    return {"weeks": out, "gross_percent": margin, "gross_month": margin_month, "old_enough": per_customer is not None,
            "control_matured": control, "min_control": effect.MIN_CONTROL, "window_days": effect.WINDOW_DAYS,
            "started_at": started.isoformat() if started else None}


def for_brief(conn, day):
    """The week that just ended, for the Monday brief; None on other days and while there is nothing to tell."""
    if day.weekday():
        return None
    data = weeks(conn, day, count=1)
    week = data.pop("weeks")[0]
    if not (data["started_at"] or week["extra_minor"] or week["ai_cost_minor"] or week["collected"]["cases"]):
        return None
    data |= week
    return data | {"lines": lines(data)}


def _money(value):
    return f"{value:,}".replace(",", ".") + " đ"


def lines(week):
    """Plain sentences about one week for the owner; stored in the brief, shown on the web and in the Zalo text."""
    a, b = (date.fromisoformat(week[k]).strftime("%d/%m") for k in ("from", "to"))
    if week["net_minor"] is None:
        head = f"ONE tuần {a}–{b}: chưa tính được tiền còn lại (app chưa gửi lãi gộp tháng)."
    else:
        head = (f"ONE tuần {a}–{b}: {'còn lại' if week['net_minor'] >= 0 else 'LỖ'} khoảng "
                f"{_money(abs(week['net_minor']))} sau tiền AI (lãi gộp {week['gross_percent']}%).")
    old = (_money(week["old_extra_minor"]) if week["old_extra_minor"] is not None
           else f"chưa đủ mẫu ({week['control_matured']}/{week['min_control']} khách đối chứng)")
    return [head,
            (f"Bán thêm: khách cũ {old} · khách mới {_money(week['new_orders_minor'])} ({week['new_customers']} khách)"
            f" · tiền AI {_money(week['ai_cost_minor'])}"),
            (f"Nợ thu qua Việc {_money(week['collected']['money_minor'])} · anh thao tác trên ONE ít nhất "
            f"{week['owner_minutes']} phút")]

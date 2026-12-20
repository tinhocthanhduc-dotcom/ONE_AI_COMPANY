"""Monthly goals and department KPIs (ONE-079, ADR-0007 D4, C02; docs/company/OPERATING-MODEL.md).

The owner sets the month's goals (`goals`). The CEO split (`split`) turns them into a target per KPI with a fixed,
documented formula that uses the three previous months; targets the owner typed by hand are never overwritten.
Every actual is computed here by code from the tenant's own tables; no model is called and an agent never
changes a goal or a target.

Two kinds of KPI:
- flow: adds up over the month (revenue, orders, AI cost). Measured for any month; for the current month the
  figure is month-to-date and the projection is a straight line to the month's end.
- level: a count or amount as of now (overdue cases, overdue debt). Only measured for the current month.

Departments whose KPIs need data ONE does not hold yet are listed in NOT_MEASURED with the ticket that adds them.
"""
import calendar
import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import app_briefs
import app_pl
import audit
import biz_metrics
import cost_report
import processes
import weekly_board
from sqlalchemy import text

GOALS = {
    "revenue": "Doanh thu tháng",
    "gross_profit": "Lãi gộp tháng",
    "overdue_debt_max": "Công nợ quá hạn tối đa",
}
MAX_MINOR = 10**15
BASE_MONTHS = 3
SHORT_DATA_DAYS = 30  # ONE-120: data must start this long before the 3-month window for the usual returning rule
READ_BACK_MONTHS = 24
WRITE_BACK_MONTHS = 1
AHEAD_MONTHS = 12


@dataclass(frozen=True)
class Kpi:
    key: str
    title: str
    unit: str  # "vnd" | "count"
    better: str  # "higher" | "lower"
    kind: str  # "flow" | "level"
    note: str = ""

    @property
    def department(self):
        return self.key.split(".", 1)[0]


CATALOG = (
    Kpi("ceo.cases_overdue", "Việc quá hạn", "count", "lower", "level"),
    Kpi("ceo.exceptions_open", "Việc chờ chủ xử lý", "count", "lower", "level"),
    Kpi("sales.revenue", "Doanh thu", "vnd", "higher", "flow"),
    Kpi("sales.gross_profit", "Lãi gộp", "vnd", "higher", "flow", "Chỉ tính sản phẩm có giá vốn."),
    Kpi("sales.orders", "Số đơn", "count", "higher", "flow"),
    Kpi("sales.returning_revenue", "Doanh thu từ khách cũ", "vnd", "higher", "flow",
        "Khách đã có đơn trước tháng này."),
    Kpi("marketing.inquiries", "Khách hỏi", "count", "higher", "flow", "Mọi nguồn, ghi trong ONE."),
    Kpi("marketing.posts", "Bài đã đăng", "count", "higher", "flow", "Do app phòng ban gửi về (App kết nối)."),
    Kpi("marketing.campaign_orders", "Đơn từ chiến dịch", "count", "higher", "flow",
        "Đơn có mã chiến dịch hoặc khách hỏi gắn chiến dịch, do app gửi về."),
    Kpi("marketing.campaign_revenue", "Doanh thu từ chiến dịch", "vnd", "higher", "flow",
        "Doanh thu các đơn trên, do app gửi về."),
    Kpi("marketing.videos", "Video đã đăng", "count", "higher", "flow", "Do app phòng ban gửi về (ONE-156)."),
    Kpi("marketing.video_views", "Lượt xem video", "count", "higher", "flow",
        "Tổng lượt xem app đã ghi cho video, do app gửi về."),
    Kpi("marketing.oa_posts", "Bài Zalo OA đã đăng", "count", "higher", "flow", "Do app phòng ban gửi về (ONE-159)."),
    Kpi("marketing.oa_broadcasts", "Đợt broadcast Zalo OA", "count", "higher", "flow",
        "Số đợt broadcast đã gửi, do app gửi về."),
    Kpi("marketing.oa_followers", "Người quan tâm Zalo OA", "count", "higher", "level",
        "Số người quan tâm OA cuối tháng, do app gửi về (một dòng mỗi tháng)."),
    Kpi("customer_care.tickets_overdue", "Tin khách quá hạn trả lời", "count", "lower", "level"),
    Kpi("customer_care.complaints_overdue", "Khiếu nại quá hạn", "count", "lower", "level"),
    Kpi("operations.out_of_stock", "Mặt hàng hết hoặc âm kho", "count", "lower", "level"),
    Kpi("finance.net_profit", "Lãi ròng", "vnd", "higher", "flow",
        "Lãi lỗ tháng của app quản lý (sau giá vốn, lương, chi phí, lương giám đốc). Chỉ có khi app gửi về."),
    Kpi("finance.receivables_overdue", "Công nợ quá hạn", "vnd", "lower", "level"),
    Kpi("finance.receivables_over_30", "Công nợ quá hạn trên 30 ngày", "vnd", "lower", "level"),
    Kpi("engineering.ai_cost", "Chi phí AI", "vnd", "lower", "flow"),
    Kpi("engineering.sources_failing", "Nguồn dữ liệu lỗi hoặc trễ", "count", "lower", "level"),
    Kpi("auditor.flags_open", "Cờ kiểm soát trong báo cáo gần nhất", "count", "lower", "level"),
)
BY_KEY = {k.key: k for k in CATALOG}
# ONE-205: when the management app sent the month's P&L, these come from it (note replaces the catalog note).
APP_KEYS = ("sales.gross_profit", "finance.net_profit")
APP_NOTE = "Theo lãi lỗ tháng của app quản lý (ONE không tính lại)."
assert all(k.department in processes.DEPARTMENTS for k in CATALOG)

# Departments with no KPI measurable from today's data, and what adds it (ADR-0007 tickets).
NOT_MEASURED = {
    "strategy": "Độ sát dự báo: cần đủ 2 tháng có mục tiêu (C15).",
    "research": "Báo cáo đúng hạn: cần nhịp tháng (C15).",
    "product": "Lãi gộp theo nhóm sản phẩm: cần nhóm sản phẩm trong dữ liệu (C09).",
    "service": "Thời gian sửa, kỳ mực đúng hạn: cần phiếu sửa và hợp đồng mực (C07, C08).",
}

# Targets the CEO split sets to zero: the healthy state is "none".
ZERO_TARGETS = ("ceo.cases_overdue", "ceo.exceptions_open", "customer_care.tickets_overdue",
                "customer_care.complaints_overdue", "engineering.sources_failing", "auditor.flags_open")


class KpiError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


# ---- months ---------------------------------------------------------------------------------------------------

def today_in(tz):
    return datetime.now(ZoneInfo(tz)).date()


def parse_month(raw):
    """'YYYY-MM' -> first day of that month; KpiError('month') otherwise."""
    if not isinstance(raw, str) or len(raw) != 7 or raw[4] != "-" or not (raw[:4] + raw[5:]).isdigit():
        raise KpiError("month")
    year, month = int(raw[:4]), int(raw[5:])
    if not 2000 <= year <= 2100 or not 1 <= month <= 12:
        raise KpiError("month")
    return date(year, month, 1)


def add_months(month, n):
    index = month.year * 12 + month.month - 1 + n
    return date(index // 12, index % 12 + 1, 1)


def last_day(month):
    return month.replace(day=calendar.monthrange(month.year, month.month)[1])


def check_month(month, today, *, write):
    current = today.replace(day=1)
    low = add_months(current, -(WRITE_BACK_MONTHS if write else READ_BACK_MONTHS))
    if not low <= month <= add_months(current, AHEAD_MONTHS):
        raise KpiError("month")


# ---- actuals --------------------------------------------------------------------------------------------------

def _returning_revenue(conn, params):
    live_p = biz_metrics._LIVE.format(t="p")
    cancelled_p = biz_metrics._CANCELLED_SQL.format(col="p.status")
    return int(conn.scalar(text(f"""WITH {biz_metrics._ORDERS}
      SELECT coalesce(sum(o.total_minor), 0) FROM orders o
      WHERE NOT o.cancelled AND o.customer_id IS NOT NULL AND EXISTS (
        SELECT 1 FROM biz_orders p WHERE p.organization_id = o.organization_id AND p.customer_id = o.customer_id
          AND p.ordered_at < (CAST(:start AS date)::timestamp AT TIME ZONE :tz) AND {live_p} AND NOT {cancelled_p})"""),
        params))


def _flows(conn, org, start, end, tz):
    m = biz_metrics.build_metrics(conn, org, start, end)
    params = {"start": start, "stop": end + timedelta(days=1), "tz": tz, "cancelled": list(biz_metrics.CANCELLED)}
    s = m["sales"]
    costs = cost_report.build_report(conn, org, start, end, "day")
    inquiries = int(conn.scalar(text("""SELECT count(*) FROM inquiries
      WHERE received_at >= (CAST(:start AS date)::timestamp AT TIME ZONE :tz)
        AND received_at < (CAST(:stop AS date)::timestamp AT TIME ZONE :tz)"""), params))
    # ONE-121: figures a department app reported for this month; absent (no data) when no app reported it.
    reported = app_briefs.month_totals(conn, start.replace(day=1))
    marketing = {"marketing.inquiries": inquiries}
    if reported is not None:
        marketing |= {"marketing.posts": reported.get("posts", 0),
                      "marketing.campaign_orders": reported.get("orders", 0),
                      "marketing.campaign_revenue": reported.get("revenue_minor", 0),
                      "marketing.videos": reported.get("posts_video", 0),
                      "marketing.video_views": reported.get("video_views", 0),
                      "marketing.oa_posts": reported.get("oa_posts", 0),
                      "marketing.oa_broadcasts": reported.get("oa_broadcasts", 0)}
        if "oa_followers" in reported:
            # A level, not a flow: absent (no data) until an app reports it for this month.
            marketing["marketing.oa_followers"] = reported["oa_followers"]
    # ONE-205 (ADR-0009 chỗ 2): profit has one source; the management app's P&L wins when it sent this month.
    pl = app_pl.month(conn, start.replace(day=1))
    finance = {"finance.net_profit": pl["net_minor"]} if pl else {}
    return m, marketing | finance | {
        "sales.revenue": s["revenue_minor"],
        "sales.gross_profit": pl["gross_minor"] if pl else s["gross_profit_minor"],
        "sales.orders": s["orders"],
        "sales.returning_revenue": _returning_revenue(conn, params),
        "engineering.ai_cost": int(costs["totals"]["actual_minor"]),
    }


def _levels(conn, m, today):
    cases = conn.execute(text("""SELECT
        count(*) FILTER (WHERE step_due_at < now()) AS overdue,
        count(*) FILTER (WHERE escalation = 3) AS exceptions
      FROM cases WHERE status = 'open'""")).one()
    care = conn.execute(text("""SELECT count(*) FILTER (WHERE due_at < now()) AS overdue,
        count(*) FILTER (WHERE category = 'complaint' AND due_at < now()) AS complaints
      FROM support_tickets WHERE status = 'open'""")).one()
    r = m["receivables"]
    audit_report = weekly_board._audit(conn, today)
    return {
        "ceo.cases_overdue": int(cases.overdue),
        "ceo.exceptions_open": int(cases.exceptions),
        "customer_care.tickets_overdue": int(care.overdue),
        "customer_care.complaints_overdue": int(care.complaints),
        "operations.out_of_stock": m["inventory"]["out_of_stock"],
        "finance.receivables_overdue": r["overdue_minor"],
        "finance.receivables_over_30": r["overdue_31_60_minor"] + r["overdue_61_90_minor"] + r["overdue_over_90_minor"],
        "engineering.sources_failing": m["data"]["sources_failed"] + m["data"]["sources_stale"],
        "auditor.flags_open": len(audit_report["flags"]) if audit_report else 0,
    }


def _status(kpi, actual, projected, target):
    if target is None:
        return "no_target"
    if actual is None:
        return "no_data"
    value = projected if kpi.kind == "flow" else actual
    ok = value >= target if kpi.better == "higher" else value <= target
    return "on_track" if ok else "behind"


def goals_of(conn, month):
    rows = conn.execute(text("""SELECT goal_key, target_minor, note, set_at, version FROM goals WHERE month = :m"""),
                        {"m": month}).mappings().all()
    return {r["goal_key"]: dict(r) for r in rows}


def targets_of(conn, month):
    """Targets in force; a formula row withdrawn by a later split (basis rule "unset", ONE-120) is no target."""
    rows = conn.execute(text("""SELECT kpi_key, target, source, basis, updated_at, version FROM kpi_targets
      WHERE month = :m AND NOT (source = 'formula' AND basis->>'rule' = 'unset')"""), {"m": month}).mappings().all()
    return {r["kpi_key"]: dict(r) for r in rows}


def build(conn, org, month, today=None):
    """Goals, targets and actuals of one month for the connection's tenant. Call inside a read-only snapshot
    (biz_metrics.snapshot_transaction)."""
    tz = biz_metrics._timezone(conn)
    today = today or today_in(tz)
    check_month(month, today, write=False)
    current = today.replace(day=1)
    goals, targets = goals_of(conn, month), targets_of(conn, month)
    actual, extra, elapsed = {}, {}, None
    days = last_day(month).day
    if month <= current:
        end = min(last_day(month), today)
        elapsed = (end - month).days + 1
        m, actual = _flows(conn, org, month, end, tz)
        extra["cost_coverage_percent"] = m["sales"]["cost_coverage_percent"]
        pl = app_pl.month(conn, month)
        if pl:
            extra["profit_source"] = {"kind": "app", "as_of": pl["as_of"] or pl["synced_at"]}
        if month == current:
            actual |= _levels(conn, m, today)
    items = []
    for kpi in CATALOG:
        value = actual.get(kpi.key)
        projected = None
        if value is not None and kpi.kind == "flow":
            projected = value if month < current else value * days // elapsed
        t = targets.get(kpi.key)
        target = t["target"] if t else None
        items.append({
            "key": kpi.key, "department": kpi.department, "title": kpi.title, "unit": kpi.unit, "better": kpi.better,
            "kind": kpi.kind, "note": APP_NOTE if kpi.key in APP_KEYS and "profit_source" in extra else kpi.note, "actual": value, "projected": projected, "target": target,
            "target_source": t["source"] if t else None,
            "percent": value * 100 // target if value is not None and target and kpi.kind == "flow" else None,
            "status": _status(kpi, value, projected, target),
        })
    return {
        "month": month.isoformat()[:7], "timezone": tz, "today": today.isoformat(), "currency": "VND",
        "period": "past" if month < current else "current" if month == current else "future",
        "days_in_month": days, "days_elapsed": elapsed,
        "goals": [{"key": k, "title": title, "target_minor": goals[k]["target_minor"] if k in goals else None,
                   "note": goals[k]["note"] if k in goals else "",
                   "set_at": goals[k]["set_at"].isoformat() if k in goals else None} for k, title in GOALS.items()],
        "kpis": items,
        "not_measured": [{"department": d, "reason": r} for d, r in NOT_MEASURED.items()],
        "departments": {d: processes.DEPARTMENT_NAMES[d] for d in processes.DEPARTMENTS},
        **extra,
    }


# ---- CEO split ------------------------------------------------------------------------------------------------

def _data_from(conn, tz):
    """Day (business timezone) of the first live, not cancelled order in the data; None when there is none."""
    live = biz_metrics._LIVE.format(t="o")
    cancelled = biz_metrics._CANCELLED_SQL.format(col="o.status")
    first = conn.scalar(text(f"""SELECT min(o.ordered_at) FROM biz_orders o WHERE {live} AND NOT {cancelled}"""),
                        {"cancelled": list(biz_metrics.CANCELLED)})
    return first.astimezone(ZoneInfo(tz)).date() if first is not None else None


def _returning_in_data(conn, params):
    """Short data (ONE-120): revenue of the window's orders whose customer already had an earlier order anywhere in
    the data (not only before the order's month). An estimate: the first weeks of data have no history at all."""
    live_o, live_p = biz_metrics._LIVE.format(t="o"), biz_metrics._LIVE.format(t="p")
    cancelled_o = biz_metrics._CANCELLED_SQL.format(col="o.status")
    cancelled_p = biz_metrics._CANCELLED_SQL.format(col="p.status")
    return int(conn.scalar(text(f"""SELECT coalesce(sum(o.total_minor), 0) FROM biz_orders o
      WHERE {biz_metrics._WINDOW} AND {live_o} AND NOT {cancelled_o} AND o.customer_id IS NOT NULL AND EXISTS (
        SELECT 1 FROM biz_orders p WHERE p.organization_id = o.organization_id AND p.customer_id = o.customer_id
          AND p.ordered_at < o.ordered_at AND {live_p} AND NOT {cancelled_p})"""), params))


def baseline(conn, org, month):
    """Sales of the BASE_MONTHS full months before `month`: inputs of the split formula. Read-only snapshot.

    Returning revenue (ONE-120): a customer counts as returning when they bought before the order's month. When the
    data starts less than SHORT_DATA_DAYS before the window, most customers have no visible history and that rule
    gives a share near 0; the window then uses "an earlier order anywhere in the data" and says so (returning_rule)."""
    tz = biz_metrics._timezone(conn)
    start, end = add_months(month, -BASE_MONTHS), month - timedelta(days=1)
    m = biz_metrics.build_metrics(conn, org, start, end)
    params = {"start": start, "stop": end + timedelta(days=1), "tz": tz, "cancelled": list(biz_metrics.CANCELLED)}
    budget = next((b for b in cost_report.current_budgets(conn) if b["scope"] == "org" and b["period"] == "month"), None)
    data_from = _data_from(conn, tz)
    short = data_from is not None and data_from > start - timedelta(days=SHORT_DATA_DAYS)
    returning = _returning_in_data(conn, params) if short else _returning_revenue(conn, params)
    return {"from": start.isoformat(), "to": end.isoformat(), "revenue_minor": m["sales"]["revenue_minor"],
            "orders": m["sales"]["orders"], "returning_revenue_minor": returning,
            "returning_rule": "earlier_in_data" if short else "before_month",
            "data_from": data_from.isoformat() if data_from else None,
            "ai_budget_month_minor": budget["limit_minor"] if budget else None}


def formula(goals, base):
    """{kpi_key: (target, basis)} from the owner's goals and the baseline. Pure function; documented rules only."""
    out = {key: (0, {"rule": "zero"}) for key in ZERO_TARGETS}
    revenue = goals.get("revenue")
    if revenue is not None:
        out["sales.revenue"] = (revenue, {"rule": "goal", "goal": "revenue"})
        if base["orders"] and base["revenue_minor"]:
            aov = base["revenue_minor"] // base["orders"]
            if aov > 0:
                out["sales.orders"] = (-(-revenue // aov), {"rule": "revenue_goal / average_order",
                                                            "average_order_minor": aov, **_window(base)})
        if base["revenue_minor"]:
            share = base["returning_revenue_minor"] * 100 // base["revenue_minor"]
            rule = base.get("returning_rule", "before_month")
            # ONE-120: on short data a share of 0 says "no history yet", not "no returning customers": no target is
            # written and the owner sets it by hand (the split reports it as skipped).
            if share or rule == "before_month":
                out["sales.returning_revenue"] = (revenue * share // 100, {
                    "rule": "revenue_goal x returning_share", "returning_share_percent": share,
                    "returning_rule": rule, **({"data_from": base["data_from"]} if rule != "before_month" else {}),
                    **_window(base)})
    if goals.get("gross_profit") is not None:
        out["sales.gross_profit"] = (goals["gross_profit"], {"rule": "goal", "goal": "gross_profit"})
    if goals.get("overdue_debt_max") is not None:
        out["finance.receivables_overdue"] = (goals["overdue_debt_max"], {"rule": "goal", "goal": "overdue_debt_max"})
    if base.get("ai_budget_month_minor") is not None:
        out["engineering.ai_cost"] = (base["ai_budget_month_minor"], {"rule": "org_month_budget"})
    return {k: (min(v, MAX_MINOR), b) for k, (v, b) in out.items()}


def _window(base):
    return {"from": base["from"], "to": base["to"]}


def split(conn, org, month, base, *, actor_id, request=None, auto=False):
    """Write formula targets for `month`; rows the owner set by hand are kept. Returns (written, kept_owner).
    `auto` (ONE-183): the worker's month plan ran it; the rows still carry the owner in set_by (a member is required),
    the audit event says the system did it."""
    goals = {k: v["target_minor"] for k, v in goals_of(conn, month).items()}
    if not goals:
        raise KpiError("no_goals")
    written, kept = [], []
    for key, (target, basis) in sorted(formula(goals, base).items()):
        row = conn.execute(text("""INSERT INTO kpi_targets(id, organization_id, month, department, kpi_key, target,
            source, basis, set_by) VALUES (:id, :org, :m, :dept, :key, :target, 'formula', CAST(:basis AS jsonb), :by)
          ON CONFLICT (organization_id, month, kpi_key) DO UPDATE SET target = EXCLUDED.target, basis = EXCLUDED.basis,
            set_by = EXCLUDED.set_by, updated_at = now(), version = kpi_targets.version + 1
          WHERE kpi_targets.source = 'formula'
          RETURNING id"""), {"id": uuid4(), "org": org, "m": month, "dept": BY_KEY[key].department, "key": key,
                             "target": target, "basis": _json(basis), "by": actor_id}).first()
        (written if row else kept).append(key)
    missing = skipped(goals, base, written, kept)
    for item in missing:
        # A formula target of an earlier split that the formula can no longer set is withdrawn, not left stale
        # (rows are never deleted: rule "unset" reads as no target).
        conn.execute(text("""UPDATE kpi_targets SET target = 0, basis = CAST(:basis AS jsonb), set_by = :by,
            updated_at = now(), version = version + 1
          WHERE month = :m AND kpi_key = :key AND source = 'formula' AND basis->>'rule' IS DISTINCT FROM 'unset'"""),
          {"m": month, "key": item["kpi"], "basis": _json({"rule": "unset", "reason": item["reason"]}), "by": actor_id})
    audit.record(conn, org, "kpi.split", actor_type="system" if auto else "user", actor_id=None if auto else actor_id,
                 target_type="month", request=request,
                 metadata={"month": month.isoformat()[:7], "written": written, "kept_owner": kept,
                           "skipped": [i["kpi"] for i in missing], "goals": sorted(goals)})
    return written, kept, missing


def skipped(goals, base, written, kept):
    """Targets the split could not set from the goals, with the reason the owner should set them by hand."""
    out = []
    if goals.get("revenue") is not None:
        done = set(written) | set(kept)
        if "sales.orders" not in done:
            out.append({"kpi": "sales.orders", "reason": "no_history"})
        if "sales.returning_revenue" not in done:
            out.append({"kpi": "sales.returning_revenue",
                        "reason": "short_data" if base.get("returning_rule") == "earlier_in_data" and base["revenue_minor"]
                        else "no_history"})
    return out


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


# ---- owner writes ---------------------------------------------------------------------------------------------

def set_goal(conn, org, month, key, target_minor, note, *, actor_id, request=None):
    if key not in GOALS:
        raise KpiError("goal")
    before = conn.scalar(text("SELECT target_minor FROM goals WHERE month = :m AND goal_key = :k"), {"m": month, "k": key})
    conn.execute(text("""INSERT INTO goals(id, organization_id, month, goal_key, target_minor, note, set_by)
      VALUES (:id, :org, :m, :k, :t, :note, :by)
      ON CONFLICT (organization_id, month, goal_key) DO UPDATE SET target_minor = EXCLUDED.target_minor,
        note = EXCLUDED.note, set_by = EXCLUDED.set_by, set_at = now(), version = goals.version + 1"""),
      {"id": uuid4(), "org": org, "m": month, "k": key, "t": target_minor, "note": note, "by": actor_id})
    audit.record(conn, org, "goal.set", actor_id=actor_id, target_type="goal", request=request,
                 metadata={"month": month.isoformat()[:7], "goal": key, "before_minor": before,
                           "after_minor": target_minor, "note_chars": len(note)})


def set_target(conn, org, month, key, target, *, actor_id, request=None):
    kpi = BY_KEY.get(key)
    if kpi is None:
        raise KpiError("kpi")
    before = conn.execute(text("SELECT target, source FROM kpi_targets WHERE month = :m AND kpi_key = :k"),
                          {"m": month, "k": key}).first()
    conn.execute(text("""INSERT INTO kpi_targets(id, organization_id, month, department, kpi_key, target, source, set_by)
      VALUES (:id, :org, :m, :dept, :k, :t, 'owner', :by)
      ON CONFLICT (organization_id, month, kpi_key) DO UPDATE SET target = EXCLUDED.target, source = 'owner',
        basis = '{}'::jsonb, set_by = EXCLUDED.set_by, updated_at = now(), version = kpi_targets.version + 1"""),
      {"id": uuid4(), "org": org, "m": month, "dept": kpi.department, "k": key, "t": target, "by": actor_id})
    audit.record(conn, org, "kpi.target_set", actor_id=actor_id, target_type="kpi", request=request,
                 metadata={"month": month.isoformat()[:7], "kpi": key, "before": before.target if before else None,
                           "before_source": before.source if before else None, "after": target})

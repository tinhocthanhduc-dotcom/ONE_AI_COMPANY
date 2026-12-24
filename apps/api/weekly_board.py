"""Weekly executive board (ONE-056 PR1, ADR-0006 D9 wave 4, DEPARTMENTS "CEO" step 2, "Auditor" step 3).

One page for the owner instead of eleven reports: the last seven days (ending `week_end`, a Vietnam date,
default yesterday) against the seven before, for sales, receivables, stock, data sources, AI cost and
budget, approvals waiting, outbound results, agent runs, customer care and Google reviews, and the latest
Auditor flags. Every figure is computed by code from one read-only snapshot; no model is called.

Auditor check (code): the headline sales figures are counted a second way, straight from the order rows
with the cancelled statuses filtered in Python, and must match; approvals waiting are counted directly;
budget and ledger reservations must reconcile (budget.check_consistency). A mismatch is a flag.

Next actions: at most three fixed sentences chosen by rule from the raised flags, most severe first.
Nothing is sent or changed. Admin+ only (sales and customer data).
"""
import unicodedata
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import biz_metrics
import budget
import cost_report
import support
from sqlalchemy import text

TZ = cost_report.TIMEZONE
DAYS = 7
MAX_BACK_DAYS = 400
REVENUE_DROP_PERCENT = 30
BUDGET_WARN_PERCENT = 80
LINE_TOLERANCE_PERCENT = 1
_WINDOW = f"""{{col}} >= (CAST(:start AS date)::timestamp AT TIME ZONE '{TZ}')
  AND {{col}} < (CAST(:stop AS date)::timestamp AT TIME ZONE '{TZ}')"""
# (flag, severity 1 = most urgent, next action shown to the owner)
ACTIONS = {
    "check_mismatch": (1, "Số liệu bảng điều hành không khớp nguồn: kiểm tra lại nguồn dữ liệu trước khi dùng số tuần này."),
    "budget_inconsistent": (1, "Sổ ngân sách AI lệch với phần đã giữ chỗ: xem trang Chi phí và báo kỹ thuật."),
    "complaints_overdue": (1, "Có khiếu nại quá hạn trả lời: xử lý ngay ở trang CSKH."),
    "approvals_expired": (2, "Có yêu cầu duyệt đã hết hạn: xem trang Duyệt, tạo lại nếu vẫn cần."),
    "outbound_problem": (2, "Có tin gửi ra ngoài lỗi hoặc chưa rõ kết quả: kiểm tra trang Gửi ra ngoài."),
    "low_reviews_unanswered": (2, "Có đánh giá Google từ 3 sao trở xuống chưa trả lời: duyệt nháp của Customer Care và trả lời."),
    "revenue_drop": (2, "Doanh thu giảm mạnh so với tuần trước: giao Sales/Strategy xem nguyên nhân."),
    "receivables_overdue": (3, "Có công nợ quá hạn: giao Sales soạn tin nhắc nợ để duyệt."),
    "budget_high": (3, "Ngân sách AI tháng đã dùng trên 80%: cân nhắc tăng hạn mức hoặc giảm lịch chạy."),
    "sources_failing": (3, "Có nguồn dữ liệu lỗi hoặc lâu chưa đồng bộ: kiểm tra trang Nguồn dữ liệu."),
    "tickets_overdue": (3, "Có tin khách quá hạn trả lời: xem trang CSKH."),
    "agent_runs_failed": (3, "Có lượt chạy agent thất bại: xem trang Task."),
    "approvals_waiting": (4, "Có việc đang chờ anh/chị duyệt: xem trang Duyệt."),
    "stock_out": (4, "Có mặt hàng hết hoặc âm kho: giao Operations kiểm tra tồn kho."),
    # ONE-152
    "service_open_long": (3, "Có phiếu dịch vụ mở quá 7 ngày: giao Operations xem phiếu nào đang kẹt."),
}


def week_window(week_end=None, today=None):
    """(start, end, prev_start, prev_end) as Vietnam dates; ValueError for a future or too old end."""
    today = today or datetime.now(ZoneInfo(TZ)).date()
    end = week_end or today - timedelta(days=1)
    if not isinstance(end, date) or end > today or end < today - timedelta(days=MAX_BACK_DAYS):
        raise ValueError("week_end must be a past date within 400 days")
    start = end - timedelta(days=DAYS - 1)
    return start, end, start - timedelta(days=DAYS), start - timedelta(days=1)


def _change(now, before):
    """Whole-percent change, None when the earlier figure is 0."""
    return None if not before else round((now - before) * 100 / before)


def _sales_summary(metrics):
    s = metrics["sales"]
    return {k: s[k] for k in ("revenue_minor", "orders", "average_order_minor", "gross_profit_minor", "customers",
                              "cancelled_orders", "line_revenue_minor")}


def _norm(value):
    return unicodedata.normalize("NFC", value.strip()).lower() if isinstance(value, str) else None


def _recount_sales(conn, start, end):
    """Auditor: orders and revenue of the window counted a second way (rows, cancelled filtered in Python)."""
    rows = conn.execute(text(f"""SELECT o.total_minor, o.status FROM biz_orders o
      WHERE {_WINDOW.format(col="o.ordered_at")}
        AND o.source_id IN (SELECT id FROM data_sources WHERE deleted_at IS NULL)"""),
      {"start": start, "stop": end + timedelta(days=1)}).all()
    cancelled = set(biz_metrics.CANCELLED)
    live = [int(total) for total, status in rows if _norm(status) not in cancelled]
    return {"orders": len(live), "revenue_minor": sum(live)}


def _lines_vs_orders(conn, start, end):
    """Non-cancelled orders of the window that have lines: their totals, discounts and line sums."""
    row = conn.execute(text(f"""WITH o AS (
        SELECT o.id, o.total_minor, o.discount_minor FROM biz_orders o
        WHERE {_WINDOW.format(col="o.ordered_at")} AND NOT {biz_metrics._CANCELLED_SQL.format(col="o.status")}
          AND o.source_id IN (SELECT id FROM data_sources WHERE deleted_at IS NULL)),
      l AS (SELECT l.order_id, sum(l.line_total_minor) AS lines FROM biz_order_lines l
        WHERE l.order_id IN (SELECT id FROM o)
          AND l.source_id IN (SELECT id FROM data_sources WHERE deleted_at IS NULL) GROUP BY 1)
      SELECT count(*) AS orders, coalesce(sum(o.total_minor), 0) AS totals, coalesce(sum(o.discount_minor), 0) AS discounts,
        coalesce(sum(l.lines), 0) AS lines FROM o JOIN l ON l.order_id = o.id"""),
      {"start": start, "stop": end + timedelta(days=1), "cancelled": list(biz_metrics.CANCELLED)}).one()
    return {"orders": int(row.orders), "totals_minor": int(row.totals), "discount_minor": int(row.discounts),
            "lines_minor": int(row.lines)}


def _approvals(conn):
    rows = conn.execute(text("""SELECT action_type, count(*)::bigint AS n,
        count(*) FILTER (WHERE expires_at <= now())::bigint AS expired
      FROM approvals WHERE status = 'pending' GROUP BY action_type ORDER BY action_type""")).all()
    direct = conn.scalar(text("SELECT count(*) FROM approvals WHERE status = 'pending'"))
    by_type = {r.action_type: int(r.n) for r in rows}
    return {"pending": sum(by_type.values()), "pending_expired": sum(int(r.expired) for r in rows),
            "by_type": by_type}, int(direct)


def _outbound(conn, start, end):
    rows = conn.execute(text(f"""SELECT channel, status, count(*)::bigint AS n FROM outbound_actions
      WHERE {_WINDOW.format(col="updated_at")} GROUP BY channel, status"""),
      {"start": start, "stop": end + timedelta(days=1)}).all()
    out = {"sent": 0, "failed": 0, "needs_reconciliation": 0, "by_channel": {}}
    for r in rows:
        if r.status in ("sent", "failed", "needs_reconciliation"):
            out[r.status] += int(r.n)
            out["by_channel"].setdefault(r.channel, {"sent": 0, "failed": 0, "needs_reconciliation": 0})[r.status] += int(r.n)
    return out


def _agent_runs(conn, start, end):
    row = conn.execute(text(f"""SELECT count(*) FILTER (WHERE status = 'done') AS done,
        count(*) FILTER (WHERE status = 'failed') AS failed
      FROM task_runs WHERE agent_id IS NOT NULL AND {_WINDOW.format(col="started_at")}"""),
      {"start": start, "stop": end + timedelta(days=1)}).one()
    return {"done": int(row.done), "failed": int(row.failed)}


def _costs(conn, org, start, end):
    report = cost_report.build_report(conn, org, start, end, "day")
    month = next((b for b in report["budgets"] if b["scope"] == "org" and b["period"] == "month"), None)
    used = None
    if month and month["limit_minor"]:
        used = round((month["spent_minor"] + month["reserved_minor"]) * 100 / month["limit_minor"])
    return {"actual_minor": int(report["totals"]["actual_minor"]), "calls": int(report["totals"]["calls"]),
            "month_limit_minor": month["limit_minor"] if month else None,
            "month_spent_minor": month["spent_minor"] if month else None, "month_used_percent": used}


def _audit(conn, end):
    row = conn.execute(text(f"""SELECT id, created_at, report FROM agent_reports WHERE kind = 'audit'
      AND created_at < (CAST(:stop AS date)::timestamp AT TIME ZONE '{TZ}')
      AND created_at >= (CAST(:stop AS date)::timestamp AT TIME ZONE '{TZ}') - interval '8 days'
      ORDER BY created_at DESC, id DESC LIMIT 1"""), {"stop": end + timedelta(days=1)}).mappings().first()
    if row is None:
        return None
    flags = row["report"].get("flags") if isinstance(row["report"], dict) else None
    keys = sorted(k for k in (flags or {}) if isinstance(k, str))[:20] if isinstance(flags, dict) else []
    return {"report_id": str(row["id"]), "created_at": row["created_at"].isoformat(), "flags": keys}


def raise_flags(board):
    s, prev = board["sales"]["this_week"], board["sales"]["previous_week"]
    care, reviews = board["support"], board["reviews"]
    rules = {
        "check_mismatch": any(not c["ok"] for c in board["checks"] if c["key"] != "budget.consistency"),
        "budget_inconsistent": board["budget_consistency_issues"] > 0,
        "complaints_overdue": care["overdue_complaints"] > 0,
        "approvals_expired": board["approvals"]["pending_expired"] > 0,
        "outbound_problem": board["outbound"]["failed"] + board["outbound"]["needs_reconciliation"] > 0,
        "low_reviews_unanswered": reviews["unanswered_low"] > 0,
        "revenue_drop": prev["revenue_minor"] > 0
            and (prev["revenue_minor"] - s["revenue_minor"]) * 100 >= REVENUE_DROP_PERCENT * prev["revenue_minor"],
        "receivables_overdue": board["receivables"]["overdue_minor"] > 0,
        "budget_high": (board["costs"]["month_used_percent"] or 0) >= BUDGET_WARN_PERCENT,
        "sources_failing": board["data"]["sources_failed"] + board["data"]["sources_stale"] > 0,
        "tickets_overdue": care["overdue"] > care["overdue_complaints"],
        "agent_runs_failed": board["agents"]["failed"] > 0,
        "approvals_waiting": board["approvals"]["pending"] > 0,
        "stock_out": board["inventory"]["out_of_stock"] > 0,
        "service_open_long": board["service"]["this_week"]["open_over_7_days"] > 0,
    }
    flags = sorted((k for k, on in rules.items() if on), key=lambda k: (ACTIONS[k][0], list(ACTIONS).index(k)))
    return [{"key": k, "severity": ACTIONS[k][0]} for k in flags], [ACTIONS[k][1] for k in flags[:3]]


def build_board(conn, org, week_end=None, today=None):
    """The board of the connection's tenant. The caller opens a read-only snapshot transaction."""
    start, end, prev_start, prev_end = week_window(week_end, today)
    this_week = biz_metrics.build_metrics(conn, org, start, end)
    previous = biz_metrics.build_metrics(conn, org, prev_start, prev_end)
    sales_now = _sales_summary(this_week)
    recount = _recount_sales(conn, start, end)
    approvals, approvals_direct = _approvals(conn)
    issues = len(budget.check_consistency(conn, org))
    lines = _lines_vs_orders(conn, start, end)
    checks = [
        {"key": "sales.revenue_minor", "ok": recount["revenue_minor"] == sales_now["revenue_minor"],
         "board": sales_now["revenue_minor"], "source": recount["revenue_minor"]},
        {"key": "sales.orders", "ok": recount["orders"] == sales_now["orders"], "board": sales_now["orders"],
         "source": recount["orders"]},
        {"key": "approvals.pending", "ok": approvals_direct == approvals["pending"], "board": approvals["pending"],
         "source": approvals_direct},
        {"key": "budget.consistency", "ok": issues == 0, "board": issues, "source": 0},
    ]
    if lines["orders"]:
        # Orders that carry lines: the lines should add up to the order totals, give or take the
        # discount and 1% (shipping, rounding).
        gap = abs(lines["lines_minor"] - lines["totals_minor"])
        allowed = lines["discount_minor"] + LINE_TOLERANCE_PERCENT * lines["lines_minor"] // 100
        checks.append({"key": "sales.lines_vs_orders", "ok": gap <= allowed, "board": lines["totals_minor"],
                       "source": lines["lines_minor"]})
    receivables = this_week["receivables"]
    board = {
        "week": {"from": start.isoformat(), "to": end.isoformat(), "previous_from": prev_start.isoformat(),
                 "previous_to": prev_end.isoformat(), "timezone": TZ},
        "currency": "VND",
        "sales": {"this_week": sales_now, "previous_week": _sales_summary(previous),
                  "change_percent": {"revenue": _change(sales_now["revenue_minor"], previous["sales"]["revenue_minor"]),
                                     "orders": _change(sales_now["orders"], previous["sales"]["orders"])}},
        "receivables": {k: receivables[k] for k in ("open_minor", "overdue_minor", "overdue_items", "customers_open")},
        # ONE-152: money in (confirmed Báo thu) and service tickets, this week against last week.
        "cash_in": {"this_week": this_week["cash_in"], "previous_week": previous["cash_in"],
                    "change_percent": _change(this_week["cash_in"]["received_minor"], previous["cash_in"]["received_minor"])},
        "service": {"this_week": this_week["service"], "previous_week": previous["service"]},
        "inventory": {k: this_week["inventory"][k] for k in ("items", "out_of_stock", "negative")},
        "data": {"sources_failed": this_week["data"]["sources_failed"], "sources_stale": this_week["data"]["sources_stale"],
                 "sources_key_rejected": this_week["data"]["sources_key_rejected"],
                 "has_sources": bool(this_week["data"]["entities"])},
        "costs": _costs(conn, org, start, end),
        "approvals": approvals,
        "outbound": _outbound(conn, start, end),
        "agents": _agent_runs(conn, start, end),
        "support": support.metrics(conn),
        "reviews": support.review_metrics(conn),
        "audit": _audit(conn, end),
        "budget_consistency_issues": issues,
        "checks": checks,
    }
    board["flags"], board["next_actions"] = raise_flags(board)
    return board

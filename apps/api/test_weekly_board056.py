"""ONE-056 PR1: weekly executive board, code-computed and Auditor-checked (synthetic data, isolated PostgreSQL)."""
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
import weekly_board as wb
from sqlalchemy import text
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import Seed, mctx, seed_b, vn  # noqa: F401  (fixture)
from test_ledger import as_role

WEEK = {"week_end": "2026-11-30"}


def seed_week(ctx, line_total=500_000):
    with ctx["admin"].begin() as c:
        s = Seed(c, ctx["a"], ctx["owner"], synced=datetime.now(UTC))
        p = s.row("biz_products", name="Mực HP 12A", cost_minor=100_000)
        o1 = s.row("biz_orders", ordered_at=vn(2026, 11, 24, 0, 5), total_minor=500_000, status="Hoàn thành")
        s.row("biz_orders", ordered_at=vn(2026, 11, 30, 23, 50), total_minor=300_000)
        s.row("biz_orders", ordered_at=vn(2026, 11, 26), total_minor=1_000_000, status=" ĐÃ HỦY ")
        s.row("biz_orders", ordered_at=vn(2026, 11, 20), total_minor=2_000_000)  # previous week
        s.row("biz_orders", ordered_at=vn(2026, 12, 1, 0, 1), total_minor=9_000_000)  # after the week (VN)
        s.row("biz_order_lines", order_id=o1, product_id=p, quantity=5, unit_price_minor=100_000, line_total_minor=line_total)


def board(ctx, params=WEEK):
    r = ctx["client"].get("/org/board/weekly", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def test_nc_056_01_figures_by_code_and_tenant_only(mctx):  # noqa: F811
    seed_week(mctx)
    seed_b(mctx)
    data = board(mctx)
    assert data["week"] == {"from": "2026-11-24", "to": "2026-11-30", "previous_from": "2026-11-17",
                            "previous_to": "2026-11-23", "timezone": "Asia/Ho_Chi_Minh"}
    now, prev = data["sales"]["this_week"], data["sales"]["previous_week"]
    assert (now["revenue_minor"], now["orders"], now["cancelled_orders"]) == (800_000, 2, 1)
    assert (prev["revenue_minor"], prev["orders"]) == (2_000_000, 1)
    assert data["sales"]["change_percent"] == {"revenue": -60, "orders": 100}
    assert all(c["ok"] for c in data["checks"]), data["checks"]
    keys = [f["key"] for f in data["flags"]]
    assert "revenue_drop" in keys and "check_mismatch" not in keys
    assert len(data["next_actions"]) <= 3 and data["inventory"]["items"] == 0
    # Other organization's 7 000 000 order and debts never appear.
    assert "7000000" not in str(data) and data["receivables"]["open_minor"] == 0


def test_nc_056_02_auditor_check_flags_mismatch(mctx):  # noqa: F811
    seed_week(mctx, line_total=900_000)
    data = board(mctx)
    check = next(c for c in data["checks"] if c["key"] == "sales.lines_vs_orders")
    assert check == {"key": "sales.lines_vs_orders", "ok": False, "board": 500_000, "source": 900_000}
    assert data["flags"][0]["key"] == "check_mismatch"
    assert data["next_actions"][0].startswith("Số liệu bảng điều hành không khớp")


def test_nc_056_03_recount_is_independent(mctx, monkeypatch):  # noqa: F811
    seed_week(mctx)
    # If the main figure were wrong (here: a broken cancelled filter), the second count disagrees.
    real = wb.biz_metrics.build_metrics

    def broken(conn, org, start, end):
        out = real(conn, org, start, end)
        out["sales"]["revenue_minor"] += 1_000_000
        return out

    monkeypatch.setattr(wb.biz_metrics, "build_metrics", broken)
    data = board(mctx)
    assert not next(c for c in data["checks"] if c["key"] == "sales.revenue_minor")["ok"]
    assert data["flags"][0]["key"] == "check_mismatch"


def test_nc_056_04_care_approvals_and_order_of_actions(mctx):  # noqa: F811
    with mctx["admin"].begin() as c:
        received = datetime.now(UTC) - timedelta(hours=10)
        c.execute(text("""INSERT INTO support_tickets(id,organization_id,channel,message,received_at,category,priority,due_at,created_by)
          VALUES (:id,:a,'zalo','Máy hỏng',:r,'complaint','high',:d,:o)"""),
                  {"id": uuid4(), "a": mctx["a"], "r": received, "d": received + timedelta(hours=4), "o": mctx["owner"]})
    try:
        data = board(mctx, {})
        assert data["support"]["overdue_complaints"] == 1
        assert data["flags"][0] == {"key": "complaints_overdue", "severity": 1}
        assert data["next_actions"][0].startswith("Có khiếu nại quá hạn")
    finally:
        with mctx["admin"].begin() as c:
            c.execute(text("SET LOCAL session_replication_role = replica"))
            c.execute(text("DELETE FROM support_tickets WHERE organization_id=:a"), mctx)


def test_nc_056_05_admin_only_and_valid_week(mctx):  # noqa: F811
    for bad in ("2099-01-01", "2020-01-01", "x"):
        assert mctx["client"].get("/org/board/weekly", params={"week_end": bad}).status_code == 422, bad
    empty = board(mctx, {})
    assert empty["sales"]["this_week"]["revenue_minor"] == 0 and empty["sales"]["change_percent"]["revenue"] is None
    assert empty["data"]["has_sources"] is False and empty["audit"] is None
    assert as_role(mctx, "operator").get("/org/board/weekly").status_code == 403


def test_week_window_rules():
    today = date(2026, 12, 9)
    assert wb.week_window(None, today) == (date(2026, 12, 2), date(2026, 12, 8), date(2026, 11, 25), date(2026, 12, 1))
    with pytest.raises(ValueError):
        wb.week_window(date(2026, 12, 10), today)
    assert wb._change(80, 200) == -60 and wb._change(5, 0) is None


def test_nc_065_03_at_most_three_actions():
    """Review #144 L1: every flag raised, still only the three most urgent actions."""
    every = {k: True for k in wb.ACTIONS}
    assert len(every) > 3
    fake = {
        "sales": {"this_week": {"revenue_minor": 0}, "previous_week": {"revenue_minor": 100}},
        "support": {"overdue_complaints": 1, "overdue": 3}, "reviews": {"unanswered_low": 1},
        "checks": [{"key": "sales.revenue_minor", "ok": False}], "budget_consistency_issues": 1,
        "approvals": {"pending_expired": 1, "pending": 1}, "outbound": {"failed": 1, "needs_reconciliation": 0},
        "receivables": {"overdue_minor": 1}, "costs": {"month_used_percent": 100},
        "data": {"sources_failed": 1, "sources_stale": 0}, "agents": {"failed": 1}, "inventory": {"out_of_stock": 1},
        "service": {"this_week": {"open_over_7_days": 1}},
    }
    flags, actions = wb.raise_flags(fake)
    assert len(flags) == len(every) and len(actions) == 3
    assert actions == [wb.ACTIONS[f["key"]][1] for f in flags[:3]]


def test_nc_065_04_recount_skips_deleted_sources(mctx):  # noqa: F811
    """Review #144 L2: orders of a deleted source count in neither figure, so no false mismatch."""
    seed_week(mctx)
    with mctx["admin"].begin() as c:
        s = Seed(c, mctx["a"], mctx["owner"], status="deleted")
        s.row("biz_orders", ordered_at=vn(2026, 11, 25), total_minor=4_000_000)
    data = board(mctx)
    assert data["sales"]["this_week"]["revenue_minor"] == 800_000
    assert all(c["ok"] for c in data["checks"]), data["checks"]

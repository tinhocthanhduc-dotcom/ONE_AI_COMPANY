"""ONE-158: the sales app reads the owner's morning brief as one Zalo text (scope reports.read; synthetic data)."""
# ruff: noqa: F811
import os

import briefing
import connected_apps
import pytest
from main import engine
from sqlalchemy import text
from test_app_briefs121 import as_app, connect, ctx  # noqa: F401
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401
from test_brief082 import create, set_case

REPORT_APP = ["reports.read"]


@pytest.fixture
def rctx(ctx):
    yield ctx
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("daily_briefs", "case_events", "cases"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), ctx)


def read(c, key):
    return c["client"].get("/ext/v1/morning-brief", headers=as_app(c, key))


def test_nc_158_01_text_from_stored_figures_only():
    doc = {"day": "2026-12-14", "headline": [
        {"key": "sales.revenue", "title": "Doanh thu", "unit": "vnd", "actual": 125_000_000, "projected": 300_000_000,
         "target": 500_000_000, "status": "behind"},
        {"key": "ceo.cases_overdue", "title": "Việc quá hạn", "unit": "count", "actual": 4, "projected": None,
         "target": None, "status": "no_target"}],
        "behind": [{"key": "sales.revenue", "title": "Doanh thu", "unit": "vnd", "actual": 1, "target": 2},
                   {"key": "marketing.posts", "title": "Bài đăng", "unit": "count", "actual": 3, "target": 12}],
        "counts": {"open": 9, "overdue": 4, "exceptions": 1, "unassigned": 2, "approvals": 0},
        "next_actions": [{"key": "exceptions", "text": "Có 1 Việc chờ anh/chị xử lý."}],
        "exceptions": [{"title": f"Việc {i}"} for i in range(5)], "escalated": []}
    out = briefing.zalo_text(doc)
    assert out.startswith("☀️ Bản tin sáng ONE T2 14/12")
    assert "Doanh thu: 125.000.000 đ / chỉ tiêu 500.000.000 đ, dự phóng 300.000.000 đ (CHẬM)" in out
    assert "Việc quá hạn: 4 (chưa có chỉ tiêu)" in out
    assert "KPI chậm: Bài đăng 3/12" in out and "Doanh thu 1/" not in out  # headline KPIs are not repeated
    assert "9 đang mở · 4 quá hạn · 1 chờ anh · 2 chưa giao · 0 chờ duyệt" in out
    assert "- Việc 2" in out and "- Việc 3" not in out and "+2 Việc nữa" in out
    assert "http" not in out
    long = doc | {"next_actions": [{"text": "x" * 500}] * 5}
    assert len(briefing.zalo_text(long)) == briefing.ZALO_MAX


def test_nc_158_02_app_reads_today_brief_with_reports_read_only(rctx):
    owner = sign_in(rctx)
    case = create(owner, "Thu nợ công ty Thử")
    set_case(rctx, case, escalation=3)
    made = connect(rctx, scopes=REPORT_APP, name="App bán hàng")
    assert read(rctx, made["key"]).status_code == 404  # before 07:45: not_ready
    assert briefing.store(engine(), rctx["a"], "morning") is True
    r = read(rctx, made["key"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {"day", "text"} and body["day"] == briefing.now_vn().date().isoformat()
    assert body["text"].startswith("☀️ Bản tin sáng ONE") and "- Thu nợ công ty Thử" in body["text"]
    # No key, a key without reports.read, a revoked key: nothing.
    assert rctx["client"].get("/ext/v1/morning-brief").status_code == 401
    other = connect(rctx, scopes=["messages.send"], name="App gửi")
    assert read(rctx, other["key"]).status_code == 401
    assert sign_in(rctx).post(f"/org/apps/{made['id']}/revoke").status_code == 200
    assert read(rctx, made["key"]).status_code == 401


def test_nc_158_03_other_organization_brief_is_not_read(rctx):
    assert briefing.store(engine(), rctx["b"], "morning") is True  # only organization B has a brief today
    made = connect(rctx, scopes=REPORT_APP, name="App bán hàng")
    assert read(rctx, made["key"]).status_code == 404


def test_nc_158_04_scope_is_known_and_not_preticked():
    assert "reports.read" in connected_apps.SCOPES
    with open(os.path.join(os.path.dirname(__file__), "../web/app/lib/apps.mjs"), encoding="utf-8") as f:
        web = f.read()
    assert '"reports.read"' in web and 'OFF_BY_DEFAULT = ["messages.send", "reports.read"]' in web


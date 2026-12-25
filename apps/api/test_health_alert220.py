"""ONE-220: what the sales app reads to tell the owner on Zalo that something in ONE is broken now."""
# ruff: noqa: F811
import pytest
from test_app_briefs121 import as_app, connect, ctx  # noqa: F401  (fixture)
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import mctx  # noqa: F401  (fixture)
from test_system_health217 import FRESH, OLD, app, beat, hctx, source  # noqa: F401  (fixture)


@pytest.fixture
def actx(ctx, hctx):  # hctx last, so it removes its sources before ctx does
    return hctx


def ask(c, key):
    c["client"].cookies.clear()
    return c["client"].get("/ext/v1/health-alert", headers=as_app(c, key))


def test_nc_220_01_urgent_problems_one_item_per_key_own_organization_only(actx):
    made = connect(actx, scopes=["reports.read"], name="App bán hàng")
    beat(actx, ok=FRESH)
    assert ask(actx, made["key"]).json() == {"problems": []}
    source(actx, actx["a"], "Đơn hàng", last_run="provider_auth_failed")
    source(actx, actx["a"], "Kho", status="failed")
    source(actx, actx["a"], "Chậm", synced=OLD)  # late: waits for the morning brief
    beat(actx, "brief discovery failed", failed=FRESH, failures=1)  # one failed step: the same
    app(actx, actx["a"], "App nội dung", OLD)
    app(actx, actx["a"], "App kho", OLD)
    source(actx, actx["b"], "Nguồn của B", status="failed")
    app(actx, actx["b"], "App của B", OLD)
    problems = ask(actx, made["key"]).json()["problems"]
    assert [p["key"] for p in problems] == ["sources_key_rejected", "sources_failed", "app_silent"]
    texts = {p["key"]: p["text"] for p in problems}
    assert texts["sources_failed"].startswith("1 nguồn")
    assert "App nội dung" in texts["app_silent"] and "App kho" in texts["app_silent"]
    assert "của B" not in str(problems)


def test_nc_220_02_silent_worker_is_reported_and_text_is_short(actx):
    made = connect(actx, scopes=["reports.read"], name="App bán hàng")
    beat(actx, ok=OLD)
    for i in range(9):
        app(actx, actx["a"], f"App {i} " + "x" * 50, OLD)
    problems = ask(actx, made["key"]).json()["problems"]
    assert [p["key"] for p in problems] == ["worker_silent", "app_silent"]
    assert all(0 < len(p["text"]) <= 300 for p in problems)


def test_nc_220_03_needs_a_key_with_reports_read(actx):
    assert actx["client"].get("/ext/v1/health-alert").status_code == 401
    other = connect(actx, scopes=["messages.send"], name="App gửi")
    assert ask(actx, other["key"]).status_code == 401

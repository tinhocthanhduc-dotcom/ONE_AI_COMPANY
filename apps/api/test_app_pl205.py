"""ONE-205 (ADR-0009 chỗ 2): ONE reads the management app's monthly P&L and shows it, never computes it again."""
# ruff: noqa: F811
import os
import subprocess
from datetime import UTC, datetime

import httpx
import kpis
import pytest
import thanhduc_api
from sqlalchemy import text
from test_auth import context, sign_in  # noqa: F401
from test_sync import sync_engine, yctx  # noqa: F401
from test_thanhduc_api123 import KEY, FakeApp, actx, add, body, keys, rows, run  # noqa: F401


def pl(month, **over):
    base = {"as_of": "2026-12-12T10:00:00+07:00", "month": month, "revenue_deliveries": 900, "revenue_services": 200,
            "revenue_returns": 100, "revenue": 1_000_000, "cost": 700_000, "gross": 300_000, "gross_rate": 30,
            "payroll": {"amount": 150_000, "status": "DA_CHOT", "people": 3, "source_month": month},
            "expenses": {"amount": 60_000, "groups": [{"code": "DIEN", "name": "never kept", "group": None,
                                                       "documents": 2, "amount": 60_000}]},
            "damage": 5_000, "stock_count": {"amount": 2_000, "shortage": 0, "surplus": 2_000, "documents": 1},
            "adjustments": {"amount": 7_000, "items": [{"name": "never kept", "group": None, "amount": 7_000}]},
            "before_director": 80_000, "director_salary": 100_000, "net_profit": -20_000, "owner_draws": 3,
            "cash": {"income": 1, "expense": 2, "net": -1, "receivable_change": 0, "stock_change": 0}}
    return base | over


class PlApp(FakeApp):
    def __init__(self, months=None, **kw):
        super().__init__(**kw)
        self.months = months or {}

    def handler(self, request):
        if request.url.path != "/one/v1/pl-monthly":
            return super().handler(request)
        self.requests.append(request)
        if request.headers.get("authorization") != f"Bearer {KEY}":
            return httpx.Response(401, json={"error": "UNAUTHENTICATED"})
        if request.url.path in self.status:
            return httpx.Response(self.status[request.url.path], json={"error": "X"})
        m = request.url.params["month"]
        return httpx.Response(200, json=self.months.get(m, pl(m, revenue=0, cost=0, gross=0, net_profit=0)))


def test_nc_205_01_only_app_api_primary(actx, keys):
    assert actx["client"].post("/org/data-sources", json=body("pl_months")).status_code == 422  # compare: no older source
    assert actx["client"].post("/org/data-sources", json={"kind": "google_sheets", "entity": "pl_months", "name": "x",
                               "source_ref": "x" * 44, "mapping": {"external_id": "A"}}).status_code == 422
    assert add(actx, body("pl_months", mode="primary"))["config"]["mode"] == "primary"
    with actx["admin"].begin() as c, pytest.raises(Exception, match="app_only_entities"):
        c.execute(text("""INSERT INTO data_sources(id,organization_id,kind,entity,name,config,mapping,verify_code,created_by)
          VALUES (gen_random_uuid(),:a,'google_sheets','pl_months','x','{}','{}',:code,:o)"""),
                  {"a": actx["a"], "code": "ONE-x205", "o": actx["owner"]})


def test_nc_205_02_sync_reads_three_months_totals_only(actx, keys):
    src = add(actx, body("pl_months", mode="primary"))
    app = PlApp({"2026-12": pl("2026-12")})
    assert run(actx, src, app, keys) == {"succeeded": 1}
    asked = sorted(r.url.params["month"] for r in app.requests if r.url.path == "/one/v1/pl-monthly")
    assert asked == ["2026-10", "2026-11", "2026-12"]  # NOW is 12/12/2026
    got = rows(actx, """SELECT external_id, month::text, revenue_minor, cost_minor, gross_minor, payroll_minor, expenses_minor,
        other_minor, before_owner_minor, owner_salary_minor, net_minor, cash_net_minor, as_of
      FROM biz_pl_months WHERE source_id=:s AND external_id='2026-12'""", s=src["id"])
    # other = damage 5.000 - stock count 2.000 + adjustments 7.000, as the app subtracts them.
    assert got == [("2026-12", "2026-12-01", 1_000_000, 700_000, 300_000, 150_000, 60_000, 10_000, 80_000, 100_000,
                    -20_000, -1, datetime(2026, 12, 12, 3, 0, tzinfo=UTC))]
    dump = rows(actx, "SELECT to_jsonb(t)::text FROM biz_pl_months t WHERE organization_id=:a", a=actx["a"])
    assert len(dump) == 3 and not any("never kept" in d[0] or "DIEN" in d[0] for d in dump)
    # An older month stays after the window moves on (no removal of months not read).
    with actx["admin"].begin() as c:
        c.execute(text("UPDATE biz_pl_months SET external_id='2026-01', month='2026-01-01' WHERE source_id=:s "
                       "AND external_id='2026-10'"), {"s": src["id"]})
    assert run(actx, src, PlApp({"2026-12": pl("2026-12", net_profit=5)}), keys) == {"succeeded": 1}
    assert rows(actx, "SELECT external_id, net_minor FROM biz_pl_months WHERE source_id=:s ORDER BY 1", s=src["id"]) == [
        ("2026-01", 0), ("2026-10", 0), ("2026-11", 0), ("2026-12", 5)]


def test_nc_205_03_bad_answers_skip_or_fail(actx, keys):
    src = add(actx, body("pl_months", mode="primary"))
    # A month the app labels differently is refused (provider_error), a key without finance access fails the run.
    assert run(actx, src, PlApp({"2026-12": pl("2026-11")}), keys) == {"failed": 1}
    assert run(actx, src, PlApp(status={"/one/v1/pl-monthly": 403}), keys) == {"failed": 1}
    assert rows(actx, "SELECT count(*) FROM biz_pl_months WHERE source_id=:s", s=src["id"]) == [(0,)]
    # A non-integer amount skips that month only.
    assert run(actx, src, PlApp({"2026-12": pl("2026-12", gross="12.5")}), keys) == {"succeeded": 1}
    assert rows(actx, "SELECT external_id FROM biz_pl_months WHERE source_id=:s ORDER BY 1", s=src["id"]) == [
        ("2026-10",), ("2026-11",)]


def test_nc_205_04_reader_window_and_row():
    assert thanhduc_api.pl_months(datetime(2026, 1, 31, 18, 0, tzinfo=UTC)) == ["2026-02", "2026-01", "2025-12"]
    row = thanhduc_api.pl_month_row(pl("2026-02", damage=None), "2026-02")
    assert row["other"] is None and row["gross"] == 300_000 and row["month"] == "2026-02-01"
    with pytest.raises(thanhduc_api.AppApiError):
        thanhduc_api.pl_month_row(pl("2026-03"), "2026-02")


def _seed_month(ctx, month, net=-20_000, gross=300_000):
    src = add(ctx, {"kind": "fake", "entity": "pl_months", "name": "app P&L", "source_ref": None, "config": {},
                    "mapping": {k: k for k in ("external_id", "month", "revenue", "gross", "net")}})["id"]
    with ctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO biz_pl_months(id,organization_id,source_id,external_id,month,revenue_minor,cost_minor,
            gross_minor,net_minor,as_of) VALUES (gen_random_uuid(),:a,:s,:x,:m,1000000,700000,:g,:n,now())"""),
                  {"a": ctx["a"], "s": src, "x": month.strftime("%Y-%m"), "m": month, "g": gross, "n": net})
    return src


def test_nc_205_05_kpis_and_revenue_show_app_figures(actx):
    today = kpis.today_in("Asia/Ho_Chi_Minh")
    month = today.replace(day=1)
    goals = actx["client"].get(f"/org/goals/{month:%Y-%m}").json()
    by = {k["key"]: k for k in goals["kpis"]}
    assert by["finance.net_profit"]["actual"] is None and "profit_source" not in goals
    assert by["sales.gross_profit"]["note"] == "Chỉ tính sản phẩm có giá vốn."
    src = _seed_month(actx, month)
    goals = actx["client"].get(f"/org/goals/{month:%Y-%m}").json()
    by = {k["key"]: k for k in goals["kpis"]}
    assert by["sales.gross_profit"]["actual"] == 300_000 and by["finance.net_profit"]["actual"] == -20_000
    assert by["sales.gross_profit"]["note"] == kpis.APP_NOTE and goals["profit_source"]["kind"] == "app"
    rev = actx["client"].get(f"/org/revenue?month={month:%Y-%m}").json()
    assert rev["app_pl"]["gross_minor"] == 300_000 and rev["app_pl"]["gross_percent"] == 30
    assert rev["months"][-1]["app_net_minor"] == -20_000 and rev["months"][0]["app_net_minor"] is None
    # A deleted source no longer counts.
    with actx["admin"].begin() as c:
        c.execute(text("UPDATE data_sources SET status='deleted', deleted_at=now() WHERE id=:s"), {"s": src})
    assert actx["client"].get(f"/org/revenue?month={month:%Y-%m}").json()["app_pl"] is None


def test_nc_205_06_downgrade_refuses_with_sources(actx, keys):
    add(actx, body("pl_months", mode="primary"))
    result = subprocess.run(["alembic", "downgrade", "116_targets_read"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    assert result.returncode != 0 and "would be lost" in result.stderr
    with actx["admin"].connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == "136_more_process_switches"

"""ONE-204 (ADR-0009 D4 chỗ 1, Founder 20/12/2026 "ONE chia, app QL nhận"): the sales app reads each person's target."""
import main
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import mctx  # noqa: F401  (fixture)
from test_staff_targets120 import MONTH, seed_sales, setup_two, split
from test_staff_targets120 import tctx as targets_context

tctx = targets_context


@pytest.fixture
def actx(tctx):
    for key in [k for k in main._buckets if k and str(k[0]) == "app-targets-ip"]:
        main._buckets.pop(key, None)
    yield tctx
    with tctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("DELETE FROM connected_apps WHERE organization_id IN (:a, :b)"), tctx)


def app_key(owner, scopes):
    r = owner.post("/org/apps", json={"name": "App bán hàng", "department": "sales",
                                      "base_url": "https://quanly.example.invalid/", "scopes": scopes})
    assert r.status_code == 201, r.text
    return r.json()["key"]


def read(ctx, key, month=MONTH):
    with TestClient(main.app) as client:  # an app never uses a signed-in session
        return client.get(f"/ext/v1/staff-targets?month={month}", headers={"Authorization": f"Bearer {key}"})


def test_nc_204_01_app_reads_split_by_seller_code(actx):
    seed_sales(actx)
    owner = setup_two(actx)
    split(owner)
    key = app_key(owner, ["targets.read"])
    r = read(actx, key)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["month"] == MONTH
    revenue = {i["seller_code"]: i for i in body["items"] if i["kpi"] == "sales.revenue"}
    assert {c: i["target"] for c, i in revenue.items()} == {"NV01": 6_250_000, "NV02": 3_750_000}
    assert revenue["NV01"]["unit"] == "vnd" and revenue["NV01"]["set_by"] == "split"
    # Only codes, keys and amounts leave ONE.
    assert set(body["items"][0]) == {"seller_code", "kpi", "target", "unit", "set_by", "updated_at"}
    # The owner's own figure goes out as set by the owner.
    staff = str(actx["viewer"])
    assert owner.post(f"/org/staff/targets/{MONTH}", json={"user_id": staff, "key": "sales.revenue",
                                                           "target": 5_000_000}).status_code == 200
    revenue = {i["seller_code"]: i for i in read(actx, key).json()["items"] if i["kpi"] == "sales.revenue"}
    assert (revenue["NV02"]["target"], revenue["NV02"]["set_by"]) == (5_000_000, "owner")


def test_nc_204_02_scope_month_and_isolation(actx):
    owner = setup_two(actx)
    split(owner)
    assert read(actx, app_key(owner, ["messages.send"])).status_code == 401
    key = app_key(owner, ["targets.read"])
    assert read(actx, key, "2026-13").status_code == 422
    assert read(actx, key, "2001-01").json()["items"] == []
    assert read(actx, "one_app_" + "x" * 43).status_code == 401
    # Organization B has no targets of its own and never sees A's.
    with actx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM staff_targets WHERE organization_id=:b"), actx) == 0

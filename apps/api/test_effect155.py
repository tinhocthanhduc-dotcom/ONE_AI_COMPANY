"""ONE-155: the money ONE cases bring, against a control group of old customers (DATA-CONTRACT §105)."""
import os
import subprocess
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import effect
import pytest
import repurchase_p1
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import VN, Seed, mctx  # noqa: F401  (fixture)
from test_ledger import as_role
from test_sales_push109 import open_due, pctx, seed  # noqa: F401  (fixture)


@pytest.fixture
def ectx(pctx):  # noqa: F811
    yield pctx
    with pctx["admin"].begin() as c:
        c.execute(text("DELETE FROM inquiries WHERE organization_id IN (:a, :b)"), pctx)


def rows(ctx, **where):
    cond = " AND ".join(f"{k} = :{k}" for k in where) or "true"
    with ctx["admin"].connect() as c:
        return c.execute(text(f"SELECT * FROM effect_assignments WHERE organization_id = :org AND {cond}"),
                         {"org": ctx["a"]} | where).mappings().all()


def p1(ctx):
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        return repurchase_p1.open_due(c, ctx["a"])


def test_nc_155_01_split_is_stable_and_about_the_share():
    org, now = uuid4(), datetime.now(UTC)
    customers = [uuid4() for _ in range(4000)]
    picked = [effect.is_control(org, c, now, 10) for c in customers]
    assert 300 < sum(picked) < 500  # ~10 %
    assert picked == [effect.is_control(org, c, now, 10) for c in customers]  # same answer every time
    assert not any(effect.is_control(org, c, now, 0) for c in customers)
    assert effect.quarter(datetime(2026, 12, 31, 18, tzinfo=UTC)) == "2027Q1"  # Vietnam date decides
    with pytest.raises(ValueError):
        effect.Splitter(None, org, "collect")  # debt collection has no control group


def test_nc_155_02_control_customers_get_no_case(pctx, monkeypatch):  # noqa: F811
    ids, _s = seed(pctx)
    control = {str(ids["lapsed"]), str(ids["big"])}
    monkeypatch.setattr(effect, "is_control", lambda org, customer, moment, pct: pct > 0 and str(customer) in control)
    monkeypatch.setattr(effect, "DEFAULT_PCT", 10)
    assert open_due(pctx) == {"winback": 1, "upsell": 1}  # big is control; busy_big (no open case here) gets it
    with pctx["admin"].connect() as c:
        opened = c.execute(text("SELECT subject_ref, process_key FROM cases WHERE organization_id=:a"),
                           {"a": pctx["a"]}).all()
    assert {(r.subject_ref, r.process_key) for r in opened} == {(str(ids["once"]), "winback"),
                                                                 (str(ids["busy_big"]), "upsell")}
    ctl = rows(pctx, arm="control")
    assert {(str(r["customer_id"]), r["process_key"]) for r in ctl} == {(str(ids["big"]), "upsell"),
                                                                        (str(ids["lapsed"]), "winback")}
    assert all(r["case_id"] is None and r["holdout_pct"] == 10 for r in ctl)
    one = rows(pctx, arm="one")
    assert {(str(r["customer_id"]), r["process_key"]) for r in one} == {(str(ids["once"]), "winback"),
                                                                        (str(ids["busy_big"]), "upsell")}
    assert all(r["case_id"] is not None for r in one)
    # Next pass: the control customers are cooling down, nobody is recorded twice.
    assert open_due(pctx) == {"winback": 0, "upsell": 0}
    assert len(rows(pctx)) == 4
    # P1 too: the "due" customer in the control group gets no repurchase case.
    control.add(str(ids["due"]))
    assert p1(pctx) == 0
    assert [str(r["customer_id"]) for r in rows(pctx, process_key="repurchase")] == [str(ids["due"])]
    assert p1(pctx) == 0 and len(rows(pctx, process_key="repurchase")) == 1


def test_nc_155_03_control_does_not_use_the_daily_room(pctx, monkeypatch):  # noqa: F811
    ids, _s = seed(pctx)
    monkeypatch.setattr(effect, "is_control", lambda org, customer, moment, pct: str(customer) == str(ids["lapsed"]))
    import sales_push
    monkeypatch.setattr(sales_push, "WINBACK_PER_DAY", 1)
    assert open_due(pctx)["winback"] == 1  # lapsed (3tr, first by spend) is control; the one-a-day room goes to once
    assert [str(r["customer_id"]) for r in rows(pctx, arm="one", process_key="winback")] == [str(ids["once"])]
    assert [str(r["customer_id"]) for r in rows(pctx, arm="control")] == [str(ids["lapsed"])]


def add_rows(ctx, process, arm, n, eligible_at, money=None):
    """n customers of an arm, eligible at `eligible_at`; `money` = one order each that many minor units, 5 days after."""
    with ctx["admin"].begin() as c:
        s = Seed(c, ctx["a"], ctx["owner"], entity="orders", synced=datetime.now(UTC))
        for _ in range(n):
            cust = s.row("biz_customers", code=f"E-{uuid4().hex[:6]}", display_name="Khách thử")
            case = None
            if arm == "one":
                case = uuid4()
                c.execute(text("SET LOCAL session_replication_role = replica"))
                c.execute(text("""INSERT INTO cases(id, organization_id, process_key, process_version, title, step_key,
                    status, department, created_by) VALUES (:id, :a, :p, 1, 't', 'contact', 'open', 'sales', :o)"""),
                          {"id": case, "a": ctx["a"], "p": process, "o": ctx["owner"]})
            c.execute(text("""INSERT INTO effect_assignments(id, organization_id, process_key, customer_id, arm, holdout_pct,
                eligible_at, case_id) VALUES (:id, :a, :p, :c, :arm, 10, :at, :case)"""),
                      {"id": uuid4(), "a": ctx["a"], "p": process, "c": cust, "arm": arm, "at": eligible_at,
                       "case": case})
            if money:
                s.row("biz_orders", customer_id=cust, ordered_at=eligible_at + timedelta(days=5), total_minor=money)
                s.row("biz_orders", customer_id=cust, ordered_at=eligible_at + timedelta(days=40), total_minor=9_999_000)


def test_nc_155_04_report(ectx):
    pctx = ectx  # noqa: F811
    now = datetime.now(VN)
    old = now - timedelta(days=45)  # window passed
    fresh = now - timedelta(days=2)  # still being watched
    add_rows(pctx, "repurchase", "one", 30, old, money=1_000_000)
    add_rows(pctx, "repurchase", "one", 10, old)
    add_rows(pctx, "repurchase", "control", 10, old, money=1_000_000)
    add_rows(pctx, "repurchase", "control", 10, old)
    add_rows(pctx, "winback", "one", 3, fresh, money=500_000)
    add_rows(pctx, "winback", "control", 1, old)
    with pctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO inquiries(id, organization_id, source, name, phone, received_at, created_by,
            matched_at, matched_by, first_order_at, first_order_minor, customer_was_new, counted_new)
          VALUES (:id, :a, 'website', 'Khách mới', '0912345678', :t, :o, :t, 'phone', :t, 2000000, true, true)"""),
                  {"id": uuid4(), "a": pctx["a"], "t": now - timedelta(days=1), "o": pctx["owner"]})
    owner = sign_in(pctx)
    body = owner.get("/org/effect").json()
    assert body["holdout_pct"] == 0 and body["window_days"] == 30  # tests run with DEFAULT_PCT = 0
    allt = body["since_start"]
    rep = allt["old_customers"]["processes"]["repurchase"]
    assert rep["one"]["matured"] == 40 and rep["one"]["buyers"] == 30 and rep["one"]["buy_rate"] == 0.75
    assert rep["one"]["money_minor"] == 30_000_000  # the order on day 40 is outside the window
    assert rep["control"]["buy_rate"] == 0.5 and rep["control"]["money_per_customer_minor"] == 500_000
    assert rep["enough"] and rep["extra_minor"] == (750_000 - 500_000) * 40
    win = allt["old_customers"]["processes"]["winback"]
    assert win["one"]["customers"] == 3 and win["one"]["matured"] == 0 and not win["enough"]
    assert win["extra_minor"] is None
    assert allt["new_customers"]["customers"] == 1 and allt["new_customers"]["first_orders_minor"] == 2_000_000
    total = allt["old_customers"]["total"]
    assert total["control"]["matured"] == 21 and total["enough"]
    assert allt["extra_minor"] == total["extra_minor"] + 2_000_000
    assert body["month_data"]["new_customers"]["customers"] in (0, 1)  # depends on the month boundary
    # Access: admin reads, viewer/operator cannot; only the owner sets the share, 0–20.
    for role in ("viewer", "operator"):
        assert as_role(pctx, role).get("/org/effect").status_code == 403, role
    admin = as_role(pctx, "admin")
    assert admin.get("/org/effect").status_code == 200
    assert admin.post("/org/effect/settings", json={"holdout_pct": 5}).status_code == 403
    owner = sign_in(pctx)
    assert owner.post("/org/effect/settings", json={"holdout_pct": 25}).status_code == 422
    assert owner.post("/org/effect/settings", json={"holdout_pct": 15}).json() == {"holdout_pct": 15}
    assert owner.get("/org/effect").json()["holdout_pct"] == 15
    with pctx["admin"].connect() as c:
        meta = c.scalar(text("SELECT metadata FROM audit_events WHERE organization_id=:a AND action='effect.settings'"),
                        {"a": pctx["a"]})
    assert meta == {"holdout_pct": 15, "before": 0}
    assert owner.get("/org/effect", params={"month": "2020-01"}).status_code == 422


def test_nc_155_05_tenant_isolation(pctx):  # noqa: F811
    add_rows(pctx, "upsell", "control", 2, datetime.now(VN) - timedelta(days=40))
    with tenant_transaction(engine(), TenantContext(pctx["b"])) as c:
        assert c.scalar(text("SELECT count(*) FROM effect_assignments")) == 0
        with pytest.raises(Exception):  # noqa: B017
            c.execute(text("""INSERT INTO effect_assignments(id, organization_id, process_key, customer_id, arm,
                holdout_pct, eligible_at) VALUES (:id, :a, 'upsell', :c, 'control', 10, now())"""),
                      {"id": uuid4(), "a": pctx["a"], "c": uuid4()})


def test_nc_155_06_downgrade_refuses_with_data(pctx):  # noqa: F811
    add_rows(pctx, "winback", "control", 1, datetime.now(VN))
    result = subprocess.run(["alembic", "downgrade", "081_ink_contracts"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    assert result.returncode != 0 and "control group data would be lost" in result.stderr
    with pctx["admin"].connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == "099_platform_owner_password"


def control_row(ctx, customer, process, at=None):
    with ctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO effect_assignments(id, organization_id, process_key, customer_id, arm, holdout_pct,
            eligible_at) VALUES (:id, :a, :p, :c, 'control', 10, :at)"""),
                  {"id": uuid4(), "a": ctx["a"], "p": process, "c": customer, "at": at or datetime.now(UTC)})


def test_nc_155_07_control_in_one_process_is_busy_for_the_others(pctx, monkeypatch):  # noqa: F811
    """Review #328 M1: like an open case, a control row of upsell keeps the customer out of P1 and win-back."""
    ids, _s = seed(pctx)
    monkeypatch.setattr(effect, "is_control", lambda *a: False)
    control_row(pctx, ids["due"], "upsell")
    control_row(pctx, ids["lapsed"], "repurchase")
    assert p1(pctx) == 0
    assert open_due(pctx)["winback"] == 1  # once only; lapsed is a control customer of P1
    with pctx["admin"].connect() as c:
        subjects = set(c.execute(text("SELECT subject_ref FROM cases WHERE organization_id=:a"), {"a": pctx["a"]}).scalars())
    assert str(ids["due"]) not in subjects and str(ids["lapsed"]) not in subjects
    assert len(rows(pctx, arm="control")) == 2  # nobody recorded twice


def test_nc_155_08_total_counts_each_customer_once_and_min_control(pctx, monkeypatch):  # noqa: F811
    old = datetime.now(VN) - timedelta(days=45)
    add_rows(pctx, "repurchase", "one", 5, old, money=1_000_000)
    add_rows(pctx, "repurchase", "control", 19, old)
    same = uuid4()
    control_row(pctx, same, "winback", old + timedelta(days=1))
    control_row(pctx, same, "upsell", old + timedelta(days=2))
    owner = sign_in(pctx)
    allt = owner.get("/org/effect").json()["since_start"]["old_customers"]
    assert allt["total"]["control"]["matured"] == 20  # 19 + one customer seen in two processes
    assert allt["total"]["enough"] and allt["total"]["extra_minor"] == 1_000_000 * 5
    rep = allt["processes"]["repurchase"]
    assert rep["control"]["matured"] == 19 and not rep["enough"] and rep["extra_minor"] is None  # 19 < 20
    monkeypatch.setattr(effect, "MIN_CONTROL", 19)
    assert owner.get("/org/effect").json()["since_start"]["old_customers"]["processes"]["repurchase"]["enough"]

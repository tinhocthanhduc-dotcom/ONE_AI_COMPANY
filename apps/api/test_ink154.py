"""ONE-154: ink calls, ink contracts and printers from the sales app; P1 skips customers called or on contract."""
# ruff: noqa: F811
import os
import subprocess
from datetime import UTC, datetime, timedelta

import cases
import pytest
import repurchase_p1
from main import engine
from sqlalchemy import text
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401
from test_repurchase085 import case_for, open_due, rctx, seed, shift  # noqa: F401
from test_sync import sync_engine, yctx  # noqa: F401
from test_thanhduc_api123 import FakeApp, actx, add, body, keys, rows, run  # noqa: F401

INK_CALLS = [{"external_id": "1", "customer_external_id": "KTD001", "result": "con_muc", "result_raw": "CON_MUC",
              "called_at": "2026-12-10T09:00:00+07:00", "staff_external_id": "7", "note": "never kept"},
             {"external_id": "2", "customer_external_id": "KTD002", "result": "la", "called_at": "2026-12-11T09:00:00+07:00"}]
CONTRACTS = [{"external_id": "5", "number": "HD-5", "customer_external_id": "KTD001", "status": "active",
              "status_raw": "DA_KY", "discount_pct": 5, "valid_until": "2026-12-31", "apply_months": 12,
              "signed_on": "2026-01-02", "apply_until": "2027-01-01", "stopped_at": None, "sent_at": None,
              "opened_count": 2, "contact_name": "never kept"}]
EQUIPMENT = [{"external_id": "VNB1234", "product_external_id": "SP01", "model_name": "HP 107a", "customer_external_id": "KTD001",
              "site_external_id": "3", "warranty_until": "2027-06-30", "support_until": None, "active": False,
              "note": "never kept"}]
DATA = {"/one/v1/ink-calls": INK_CALLS, "/one/v1/contracts": CONTRACTS, "/one/v1/equipment": EQUIPMENT}


def test_nc_154_01_only_app_api_primary(actx, keys):
    for entity in ("ink_calls", "contracts", "equipment"):
        assert actx["client"].post("/org/data-sources", json=body(entity)).status_code == 422  # compare: nothing to compare
        assert actx["client"].post("/org/data-sources", json=body(entity, mode="compare")).status_code == 422
        assert actx["client"].post("/org/data-sources", json={"kind": "google_sheets", "entity": entity, "name": "x",
                                   "source_ref": "x" * 44, "mapping": {"external_id": "A"}}).status_code == 422
        assert add(actx, body(entity, mode="primary"))["config"]["mode"] == "primary"
    with actx["admin"].begin() as c, pytest.raises(Exception, match="app_only_entities"):
        c.execute(text("""INSERT INTO data_sources(id,organization_id,kind,entity,name,config,mapping,verify_code,created_by)
          VALUES (gen_random_uuid(),:a,'google_sheets','ink_calls','x','{}','{}',:code,:o)"""),
                  {"a": actx["a"], "code": "ONE-x154", "o": actx["owner"]})


def test_nc_154_02_sync_keeps_only_canonical_fields(actx, keys):
    app = FakeApp(data=DATA)
    srcs = [add(actx, body(e, mode="primary")) for e in ("products", "customers", "ink_calls", "contracts", "equipment")]
    for src in srcs:
        assert run(actx, src, app, keys) == {"succeeded": 1}
    assert {r.url.path for r in app.requests} >= set(DATA)
    calls = rows(actx, """SELECT k.external_id, cu.code, k.result, k.called_at FROM biz_ink_calls k
      LEFT JOIN biz_customers cu ON cu.id = k.customer_id WHERE k.source_id=:s ORDER BY 1""", s=srcs[2]["id"])
    assert calls == [("1", "KTD001", "con_muc", datetime(2026, 12, 10, 2, 0, tzinfo=UTC)),
                     ("2", "KTD002", None, datetime(2026, 12, 11, 2, 0, tzinfo=UTC))]  # unknown result -> NULL
    assert rows(actx, """SELECT number, status, signed_on::text, apply_until::text, valid_until::text, stopped_at
      FROM biz_contracts WHERE source_id=:s""", s=srcs[3]["id"]) == [("HD-5", "active", "2026-01-02", "2027-01-01",
                                                                     "2026-12-31", None)]
    assert rows(actx, """SELECT e.external_id, p.code, e.model_name, e.warranty_until::text, e.support_until, e.active
      FROM biz_equipment e LEFT JOIN biz_products p ON p.id = e.product_id WHERE e.source_id=:s""", s=srcs[4]["id"]) == [
        ("VNB1234", "SP01", "HP 107a", "2027-06-30", None, False)]
    for table in ("biz_ink_calls", "biz_contracts", "biz_equipment"):
        dump = rows(actx, f"SELECT to_jsonb(t)::text FROM {table} t WHERE organization_id=:a", a=actx["a"])
        assert dump and not any("never kept" in d[0] or '"7"' in d[0] for d in dump)
    # A row gone from the app goes; a customer gone leaves the call without a customer.
    assert run(actx, srcs[2], FakeApp(data=DATA | {"/one/v1/ink-calls": INK_CALLS[:1]}), keys) == {"succeeded": 1}
    assert rows(actx, "SELECT external_id FROM biz_ink_calls WHERE source_id=:s", s=srcs[2]["id"]) == [("1",)]


def _call(ctx, s, customer, result, days_ago):
    with ctx["admin"].begin() as c:
        s.conn = c
        s.row("biz_ink_calls", customer_id=customer, result=result, called_at=datetime.now(UTC) - timedelta(days=days_ago))


def test_nc_154_03_p1_skips_called_and_contract_customers(rctx):
    ids, s = seed(rctx)  # "due" and "upcoming" are due
    _call(rctx, s, ids["due"], "khong_nghe", 1)  # no answer: still due
    _call(rctx, s, ids["upcoming"], "con_muc", 3)
    assert open_due(rctx) == 1
    assert case_for(rctx, ids["due"]) is not None and case_for(rctx, ids["upcoming"]) is None
    today = datetime.now(UTC).date()
    with rctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("DELETE FROM case_events WHERE organization_id=:a"), rctx)
        c.execute(text("DELETE FROM cases WHERE organization_id=:a"), rctx)
        c.execute(text("DELETE FROM biz_ink_calls WHERE organization_id=:a"), rctx)
        s.conn = c
        s.row("biz_contracts", customer_id=ids["due"], status="active", apply_until=today + timedelta(days=30))
        s.row("biz_contracts", customer_id=ids["upcoming"], status="active", apply_until=today - timedelta(days=1))  # ended
    _call(rctx, s, ids["upcoming"], "con_muc", 20)  # older than 14 days: no longer counts
    assert open_due(rctx) == 1
    assert case_for(rctx, ids["due"]) is None and case_for(rctx, ids["upcoming"]) is not None
    with rctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("DELETE FROM case_events WHERE organization_id=:a"), rctx)
        c.execute(text("DELETE FROM cases WHERE organization_id=:a"), rctx)
        c.execute(text("DELETE FROM biz_contracts WHERE organization_id=:a"), rctx)
    _call(rctx, s, ids["due"], "chuyen_noi_khac", 60)  # buys elsewhere: 90 days
    _call(rctx, s, ids["upcoming"], "hen_lai", 2)
    assert open_due(rctx) == 0
    # A deleted source's calls do not count.
    with rctx["admin"].begin() as c:
        c.execute(text("UPDATE data_sources SET deleted_at=now(), status='deleted' WHERE id=:s"), {"s": s.source})
    assert open_due(rctx) == 0  # (orders of that source are gone too)


def test_nc_154_04_call_result_closes_open_case(rctx):
    ids, s = seed(rctx)
    open_due(rctx)
    due, upcoming = case_for(rctx, ids["due"]), case_for(rctx, ids["upcoming"])
    past = datetime.now(UTC) - timedelta(minutes=1)
    _call(rctx, s, ids["due"], "con_muc", 0)
    _call(rctx, s, ids["upcoming"], "dat_muc", 0)  # ordered by phone: wait for the order, as before
    for row in (due, upcoming):
        shift(rctx, row["id"], next_check_at=past)
    cases.run_due(engine(), rctx["a"])
    done = case_for(rctx, ids["due"])
    assert (done["status"], done["outcome_code"]) == ("done", "not_needed")
    assert case_for(rctx, ids["upcoming"])["status"] == "open"
    _call(rctx, s, ids["upcoming"], "chuyen_noi_khac", 0)
    shift(rctx, upcoming["id"], next_check_at=past)
    cases.run_due(engine(), rctx["a"])
    assert case_for(rctx, ids["upcoming"])["outcome_code"] == "bought_elsewhere"
    # Only cases about a customer read calls.
    assert repurchase_p1._call_result(None, {"subject_type": "inquiry", "subject_ref": "x"}) is None


def test_nc_154_05_downgrade_refuses_with_sources(actx, keys):
    add(actx, body("ink_calls", mode="primary"))
    result = subprocess.run(["alembic", "downgrade", "080_app_outbox"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    assert result.returncode != 0 and "would be lost" in result.stderr
    with actx["admin"].connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == "099_platform_owner_password"

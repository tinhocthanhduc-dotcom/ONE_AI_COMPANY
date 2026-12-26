"""ONE-227 (PROCESSES.md P4): open service tickets -> quotes without an answer, machines not collected, late tickets,
warranties about to end -> a case for a person, closed by the data."""
# ruff: noqa: F811
from datetime import UTC, date, datetime, timedelta

import cases
import pytest
import repair_p4
import thanhduc_api
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import Seed, mctx  # noqa: F401
from test_staff081 import as_role
from test_sync import sync_engine, yctx  # noqa: F401
from test_thanhduc_api123 import FakeApp, actx, add, body, keys, run  # noqa: F401

NOW = datetime.now(UTC)
TODAY = datetime.now(cases.VN).date()
TABLES = ("case_events", "cases", "staff_profiles", "biz_service_jobs", "biz_equipment")


def clean(ctx):
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in TABLES:
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), ctx)


@pytest.fixture
def pctx(mctx):
    yield mctx
    clean(mctx)


@pytest.fixture
def sctx(actx):
    yield actx
    clean(actx)


def seed(ctx, conn, synced=NOW, entity="service_tickets"):
    return Seed(conn, ctx["a"], ctx["owner"], entity=entity, synced=synced)


def job(s, ref, stage, days, **values):
    when = NOW - timedelta(days=days, minutes=5)
    moment = {"due_at": when} if stage == "open" else {"waiting_since": when}
    return s.row("biz_service_jobs", external_id=ref, number=f"DV-{ref}", stage=stage, **(moment | values))


def tx(ctx):
    return tenant_transaction(engine(), TenantContext(ctx["a"]))


def open_due(ctx):
    with tx(ctx) as c:
        return repair_p4.open_due(c, ctx["a"])


def rows(ctx, table="cases", order="created_at"):
    with ctx["admin"].connect() as c:
        return c.execute(text(f"SELECT * FROM {table} WHERE organization_id=:a ORDER BY {order}"), ctx).mappings().all()


def case(ctx, key):
    return [r for r in rows(ctx) if r["process_key"] == key][-1]


def sql(ctx, statement, **values):
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text(statement), {"a": ctx["a"]} | values)


def due(ctx):
    sql(ctx, "UPDATE cases SET next_check_at = now() - interval '1 minute' WHERE organization_id=:a AND next_check_at IS NOT NULL")
    return cases.run_due(engine(), ctx["a"])


def test_nc_227_01_only_what_waits_too_long(pctx):
    with pctx["admin"].begin() as c:
        s = seed(pctx, c)
        who = s.row("biz_customers", display_name="Anh Bình 0912345678")
        job(s, "1", "waiting_customer", 4, customer_id=who, quote_no=2, quote_minor=790_000, quote_opened=False,
            quote_valid_until=date(2027, 1, 5))
        job(s, "2", "waiting_customer", 2, quote_no=1)
        job(s, "3", "ready", 3, repaired=True)
        job(s, "4", "ready", 1, repaired=True)
        job(s, "5", "open", 2)
        job(s, "6", "open", 0)
        job(s, "7", "open", -1)
    assert open_due(pctx) == {"repair_quote": 1, "repair_pickup": 1, "repair_late": 1, "warranty_end": 0}
    assert sum(open_due(pctx).values()) == 0
    quote = case(pctx, "repair_quote")
    assert quote["subject_ref"] == "1#2" and "790.000 đ" in quote["title"] and "0912345678" not in quote["title"]
    notes = [r["note"] for r in rows(pctx, "case_events") if r["case_id"] == quote["id"]]
    assert notes == ["Khách chưa trả lời 4 ngày. Khách chưa mở xem. Báo giá có hiệu lực tới 05/01/2027."]
    assert (case(pctx, "repair_pickup")["subject_ref"], case(pctx, "repair_late")["subject_ref"]) == ("3", "5")


@pytest.mark.parametrize(("change", "outcome"), [
    ("stage='open', approved=true, waiting_since=NULL", "agreed"),
    ("stage='ready', repaired=false", "refused"),
    ("stage='open', waiting_since=NULL", "resolved"),
    ("quote_no=2", "resolved"),
    (None, "resolved"),
    ("quote_opened=true", None),
])
def test_nc_227_02_the_ticket_closes_the_quote_case(pctx, change, outcome):
    with pctx["admin"].begin() as c:
        s = seed(pctx, c)
        job(s, "1", "waiting_customer", 4, quote_no=1)
    open_due(pctx)
    sql(pctx, f"UPDATE biz_service_jobs SET {change} WHERE organization_id=:a" if change
        else "DELETE FROM biz_service_jobs WHERE organization_id=:a")
    due(pctx)
    row = case(pctx, "repair_quote")
    assert (row["status"], row["outcome_code"]) == (("done", outcome) if outcome else ("open", None))


def test_nc_227_03_call_wait_call_again(pctx):
    client = sign_in(pctx)
    with pctx["admin"].begin() as c:
        s = seed(pctx, c)
        job(s, "1", "waiting_customer", 4, quote_no=1)
    open_due(pctx)
    row = case(pctx, "repair_quote")
    assert client.post(f"/org/cases/{row['id']}/advance", json={"to_step": "wait"}).status_code == 200
    due(pctx)
    assert case(pctx, "repair_quote")["step_key"] == "wait"
    sql(pctx, "UPDATE cases SET step_started_at = now() - interval '4 days' WHERE organization_id=:a")
    due(pctx)
    assert case(pctx, "repair_quote")["step_key"] == "again"
    assert client.post(f"/org/cases/{row['id']}/advance", json={"to_step": "done", "outcome": "not_reached"}).status_code == 200
    assert open_due(pctx)["repair_quote"] == 0  # the same quote is never asked about twice
    sql(pctx, "UPDATE biz_service_jobs SET quote_no = 2 WHERE organization_id=:a")
    assert open_due(pctx)["repair_quote"] == 1


def test_nc_227_04_pickup_and_late_rest_then_come_back(pctx):
    with pctx["admin"].begin() as c:
        s = seed(pctx, c)
        job(s, "1", "ready", 5, repaired=False)
        job(s, "2", "open", 5)
    open_due(pctx)
    sql(pctx, "UPDATE cases SET step_due_at=NULL, next_check_at=NULL, status='done', outcome_code='kept', closed_at=now() WHERE organization_id=:a")
    assert sum(open_due(pctx).values()) == 0
    sql(pctx, "UPDATE cases SET closed_at=now() - interval '4 days' WHERE organization_id=:a")
    assert open_due(pctx) == {"repair_quote": 0, "repair_pickup": 0, "repair_late": 1, "warranty_end": 0}
    sql(pctx, "UPDATE cases SET closed_at=now() - interval '15 days' WHERE organization_id=:a AND status='done'")
    assert open_due(pctx)["repair_pickup"] == 1
    sql(pctx, "UPDATE biz_service_jobs SET stage='open', waiting_since=NULL, due_at=now() + interval '1 day' WHERE organization_id=:a")
    due(pctx)
    assert (case(pctx, "repair_pickup")["outcome_code"], case(pctx, "repair_late")["outcome_code"]) == ("collected", "resolved")


def test_nc_227_05_warranty_once_per_customer_and_month(pctx):
    with pctx["admin"].begin() as c:
        s = seed(pctx, c, entity="equipment")
        a, b = s.row("biz_customers", display_name="Công ty A"), s.row("biz_customers", display_name="Công ty B")
        for ref, who, days, active in (("S1", a, 1, True), ("S2", a, 1, True), ("S3", b, 40, True), ("S4", b, -1, True),
                                       ("S5", b, 5, False)):
            s.row("biz_equipment", external_id=ref, customer_id=who, model_name="LBP 2900", active=active,
                  warranty_until=TODAY + timedelta(days=days))
    assert open_due(pctx)["warranty_end"] == 1
    row = case(pctx, "warranty_end")
    assert row["title"] == "Sắp hết bảo hành: Công ty A, 2 máy" and row["department"] == "customer_care"
    sql(pctx, "UPDATE cases SET step_due_at=NULL, next_check_at=NULL, status='done', outcome_code='informed',"
        " closed_at=now() - interval '60 days' WHERE organization_id=:a")
    assert open_due(pctx)["warranty_end"] == 0


def test_nc_227_06_old_data_decides_nothing_and_caps(pctx):
    with pctx["admin"].begin() as c:
        s = seed(pctx, c, synced=NOW - timedelta(hours=30))
        for n in range(repair_p4.MAX_OPEN + 3):
            job(s, f"{n}", "ready", 4 + n)
    assert sum(open_due(pctx).values()) == 0
    sql(pctx, "UPDATE data_sources SET last_synced_at=now() WHERE organization_id=:a")
    assert (open_due(pctx)["repair_pickup"], open_due(pctx)["repair_pickup"]) == (repair_p4.MAX_OPEN, 0)
    assert "0" not in {r["subject_ref"] for r in rows(pctx)}  # the longest wait first
    sql(pctx, "UPDATE data_sources SET last_synced_at=now() - interval '30 hours' WHERE organization_id=:a")
    sql(pctx, "DELETE FROM biz_service_jobs WHERE organization_id=:a")
    due(pctx)
    assert {r["status"] for r in rows(pctx)} == {"open"}


def test_nc_227_07_page_rights_and_other_organizations(pctx):
    with pctx["admin"].begin() as c:
        s = seed(pctx, c)
        job(s, "1", "waiting_customer", 4, quote_no=1, quote_minor=500_000)
        job(s, "2", "ready", 1)
    assert sign_in(pctx, "viewer").get("/org/repairs").status_code == 403
    client = sign_in(pctx)
    open_due(pctx)
    page = client.get("/org/repairs").json()
    assert page["known"] and page["fresh"] and page["stages"] == {"open": 0, "waiting_customer": 1, "ready": 1}
    assert page["quotes"][0]["case_id"] == str(case(pctx, "repair_quote")["id"]) and page["ready"] == []
    sql(pctx, "UPDATE cases SET assignee_type='user', assignee_id=:v WHERE organization_id=:a", v=pctx["viewer"])
    (mine,) = as_role(pctx, "operator").get("/org/my/cases").json()["cases"]
    assert mine["brief"] == "Khách chưa trả lời 4 ngày."  # the person who calls knows why
    with tenant_transaction(engine(), TenantContext(pctx["b"])) as c:
        assert repair_p4.waiting_quotes(c) == [] and c.scalar(text("SELECT count(*) FROM biz_service_jobs")) == 0


# ---- reading the app ----------------------------------------------------------------------------------------------

JOB = {"external_id": "9", "number": "DV-9", "customer_external_id": "KTD001", "kind": "MANG_VE", "status_raw": "TAM_DUNG",
       "hold_reason": "CHO_SUA_XUONG", "due_at": None, "promised_return_on": "2026-12-20", "quote_approved_at": None, "quote": None,
       "ready": False, "ready_since": None, "repaired": None, "created_at": "2026-12-10T08:00:00+07:00",
       "updated_at": "2026-12-11T08:00:00+07:00"}
SENT = {"no": 2, "sent_at": "2026-12-12T09:00:00+07:00", "valid_until": "2026-12-27", "opened": True, "total_with_vat": 650000}


def test_nc_227_08_stages():
    def one(**change):
        (row,) = thanhduc_api.job_rows([JOB | change])
        return row["stage"], row["waiting_since"] and row["waiting_since"].isoformat(), row["due_at"] and row["due_at"].isoformat()
    assert one() == ("open", None, "2026-12-20T18:00:00+07:00")
    assert one(promised_return_on=None, due_at="2026-12-18T10:00:00+07:00") == ("open", None, "2026-12-18T10:00:00+07:00")
    assert one(quote=SENT) == ("waiting_customer", "2026-12-12T09:00:00+07:00", None)
    assert one(hold_reason="CHO_KHACH_DUYET") == ("waiting_customer", "2026-12-11T08:00:00+07:00", None)
    assert one(ready=True, ready_since="2026-12-15T09:00:00+07:00", quote=SENT) == ("ready", "2026-12-15T09:00:00+07:00", None)
    assert one(promised_return_on="x") == ("open", None, None)


def test_nc_227_09_jobs_come_with_the_ticket_source(sctx, keys):
    run(sctx, add(sctx, body("customers", mode="primary")), None, keys)
    source = add(sctx, body("service_tickets", mode="primary"))
    old = FakeApp()  # an app without the new path: tickets are read, nothing else changes
    run(sctx, source, old, keys)
    assert rows(sctx, "biz_service_jobs", "external_id") == [] and len(rows(sctx, "biz_service_tickets", "external_id")) == 1
    app = FakeApp(data={"/one/v1/service-jobs": [JOB | {"quote": SENT}, JOB | {"external_id": "10", "quote": SENT | {"no": -4}},
                                                 JOB | {"external_id": None}]})
    run(sctx, source, app, keys)
    a, b = sorted(rows(sctx, "biz_service_jobs", "external_id"), key=lambda r: r["external_id"] != "9")
    assert (a["stage"], a["quote_no"], a["quote_minor"], a["quote_opened"], a["customer_id"] is not None) == (
        "waiting_customer", 2, 650_000, True, True)
    assert b["quote_no"] is None
    app.status = {"/one/v1/service-jobs": 503}  # not readable now: what ONE holds stays
    run(sctx, source, app, keys)
    assert len(rows(sctx, "biz_service_jobs", "external_id")) == 2
    app.status, app.data["/one/v1/service-jobs"] = {}, []  # every ticket is done
    run(sctx, source, app, keys)
    assert rows(sctx, "biz_service_jobs", "external_id") == []
    compared = add(sctx, body("service_tickets"))
    app = FakeApp(data={"/one/v1/service-jobs": [JOB]})
    run(sctx, compared, app, keys)
    assert not [r for r in app.requests if r.url.path.endswith("service-jobs")]


def test_nc_227_10_downgrade_refuses_while_cases_exist(pctx):
    import os

    from alembic import command
    from alembic.config import Config
    with pctx["admin"].begin() as c:
        job(seed(pctx, c), "1", "ready", 4)
    open_due(pctx)
    config = Config(os.path.join(os.path.dirname(__file__), "alembic.ini"))
    config.set_main_option("script_location", os.path.join(os.path.dirname(__file__), "migrations"))
    with pytest.raises(Exception, match="repair cases would lose their process"):
        command.downgrade(config, "126_restock")

"""ONE-152 (issue #321): receipts and service tickets from the app API are used.

A collection case whose receivable left the source closes on the confirmed receipts (Báo thu) for its document;
metrics and the weekly board show money in and service tickets.
"""
import json
from datetime import UTC, date, datetime, timedelta

import pytest
import sync
import thanhduc_api
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from tenant import TenantContext, tenant_transaction
from test_auth import context  # noqa: F401  (fixture)
from test_biz_metrics import VN, Seed, mctx, vn  # noqa: F401  (fixture)
from test_collections084 import case_for, cctx, open_due, shift, tick  # noqa: F401  (fixture)


def test_nc_152_01_receivable_carries_its_document():
    rows = thanhduc_api.receivable_rows([
        {"external_id": "DB-0001", "amount": 100, "paid": 0, "status": "open", "source_type": "order",
         "source_external_id": "42"},
        {"external_id": "DB-0002", "amount": 100, "paid": 100, "status": "paid", "source_type": "order",
         "source_external_id": "43"}])
    assert [(r["external_id"], r["source_type"], r["source_external_id"]) for r in rows] == [("DB-0001", "order", "42")]
    assert sync._document({"source_type": "Service_Ticket", "source_external_id": "9"}) == {
        "source_type": "service_ticket", "source_external_id": "9"}
    # A type outside the list, or half a pointer, names nothing.
    for bad in ({"source_type": "invoice", "source_external_id": "9"}, {"source_type": "order"},
                {"source_external_id": "9"}):
        assert sync._document(bad) == {"source_type": None, "source_external_id": None}
    assert {"source_type", "source_external_id"} <= set(sync.data_sources.THANHDUC_API_MAPPING["receivables"])


def test_nc_152_01b_sync_stores_the_document(mctx):  # noqa: F811
    with mctx["admin"].begin() as c:
        s = Seed(c, mctx["a"], mctx["owner"], entity="receivables")
        mapping = sync.data_sources.THANHDUC_API_MAPPING["receivables"]
        for ext, kind in (("DV-1", "service_ticket"), ("DB-2", "nonsense")):
            v = sync.map_row("receivables", mapping, {"external_id": ext, "amount": 5000, "status": "open",
                                                      "source_type": kind, "source_external_id": "77"}, mctx["a"])
            assert sync.write_row(c, mctx["a"], s.source, "receivables", v, {}) is None
        got = dict(c.execute(text("""SELECT external_id, (source_type, source_external_id)::text FROM biz_receivables
          WHERE source_id=:s"""), {"s": s.source}).all())
    assert got == {"DV-1": "(service_ticket,77)", "DB-2": "(,)"}


def seed(ctx, doc=("order", "42"), amount=1_000_000, paid=200_000):
    today = datetime.now(VN).date()
    with ctx["admin"].begin() as c:
        s = Seed(c, ctx["a"], ctx["owner"], entity="receivables", synced=datetime.now(UTC))
        cust = s.row("biz_customers", display_name="Công ty Thu Thử")
        kind, ref = doc if doc else (None, None)
        rec = s.row("biz_receivables", customer_id=cust, amount_minor=amount, paid_minor=paid,
                    due_date=today - timedelta(days=5), source_type=kind, source_external_id=ref)
        receipts = s.add_source(ctx["owner"], entity="receipts", synced=datetime.now(UTC))
    return rec, receipts, cust


def receipt(ctx, source, amount, status="confirmed", doc=("order", "42"), day=None):
    with ctx["admin"].begin() as c:
        s = Seed.__new__(Seed)
        s.conn, s.org, s.n, s.source = c, ctx["a"], int(datetime.now().timestamp() * 1e6) % 10**9, source
        return s.row("biz_receipts", received_on=day or datetime.now(VN).date(), amount_minor=amount, status=status,
                     source_type=doc[0], source_external_id=doc[1])


def vanish(ctx, rec):
    """The app API stops listing a document once paid: sync removes the row."""
    with ctx["admin"].begin() as c:
        c.execute(text("DELETE FROM biz_receivables WHERE id=:id"), {"id": rec})


def check_now(ctx, case_id):
    past = datetime.now(UTC) - timedelta(minutes=1)
    shift(ctx, case_id, next_check_at=past)
    tick(ctx)


def subject(ctx, case_id):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM collection_subjects WHERE case_id=:id"), {"id": case_id}).mappings().first()


def test_nc_152_02_case_remembers_its_document(cctx):  # noqa: F811
    rec, _receipts, _cust = seed(cctx)
    assert open_due(cctx) == 1
    row = case_for(cctx, rec)
    sub = subject(cctx, row["id"])
    assert (sub["source_type"], sub["source_external_id"], sub["open_minor"], sub["missing_since"]) == (
        "order", "42", 800_000, None)
    assert sub["receivable_external_id"].startswith("x")
    assert open_due(cctx) == 0  # no second case, no second subject


def test_nc_152_03_gone_and_paid_by_receipts_closes_paid(cctx):  # noqa: F811
    rec, receipts, _cust = seed(cctx)
    # Already confirmed when the case opens: part of what was paid before (in paid_minor), not collected by the case.
    receipt(cctx, receipts, 200_000, day=datetime.now(VN).date() - timedelta(days=9))
    open_due(cctx)
    assert subject(cctx, case_for(cctx, rec)["id"])["receipts_at_open_minor"] == 200_000
    row = case_for(cctx, rec)
    receipt(cctx, receipts, 500_000)
    receipt(cctx, receipts, 300_000)
    # Not counted: pending, rejected, another document, before the case opened, a deleted receipts source.
    receipt(cctx, receipts, 9_000_000, status="pending")
    receipt(cctx, receipts, 9_000_000, status="rejected")
    receipt(cctx, receipts, 9_000_000, doc=("order", "43"))
    receipt(cctx, receipts, 9_000_000, doc=("service_ticket", "42"))
    with cctx["admin"].begin() as c:
        gone = Seed(c, cctx["a"], cctx["owner"], entity="receipts", status="deleted")
    receipt(cctx, gone.source, 9_000_000)
    vanish(cctx, rec)
    check_now(cctx, row["id"])
    done = case_for(cctx, rec)
    assert (done["status"], done["outcome_code"], done["outcome_amount_minor"]) == ("done", "paid", 800_000)


def test_nc_152_04_gone_with_less_received_closes_partly_paid(cctx):  # noqa: F811
    rec, receipts, _cust = seed(cctx)
    open_due(cctx)
    row = case_for(cctx, rec)
    receipt(cctx, receipts, 300_000)
    vanish(cctx, rec)
    check_now(cctx, row["id"])
    done = case_for(cctx, rec)
    assert (done["status"], done["outcome_code"], done["outcome_amount_minor"]) == ("done", "partly_paid", 300_000)


def test_nc_152_05_gone_without_receipt_waits_then_not_needed(cctx):  # noqa: F811
    rec, receipts, _cust = seed(cctx)
    open_due(cctx)
    row = case_for(cctx, rec)
    vanish(cctx, rec)
    check_now(cctx, row["id"])
    assert case_for(cctx, rec)["status"] == "open"
    first = subject(cctx, row["id"])["missing_since"]
    assert first is not None
    check_now(cctx, row["id"])  # still within the grace: stays open, missing_since unchanged
    assert case_for(cctx, rec)["status"] == "open" and subject(cctx, row["id"])["missing_since"] == first
    # The receipt syncs late, within the grace: paid.
    receipt(cctx, receipts, 800_000)
    check_now(cctx, row["id"])
    assert case_for(cctx, rec)["outcome_code"] == "paid"


def missing_for(ctx, case_id, hours):
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE collection_subjects SET missing_since = now() - make_interval(hours => :h) WHERE case_id=:id"),
                  {"h": hours, "id": case_id})


def receipts_read(ctx, source, hours_ago):
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE data_sources SET last_synced_at = now() - make_interval(hours => :h) WHERE id=:id"),
                  {"h": hours_ago, "id": source})


def test_nc_152_06_grace_over_closes_not_needed(cctx):  # noqa: F811
    rec, receipts, _cust = seed(cctx)
    open_due(cctx)
    row = case_for(cctx, rec)
    vanish(cctx, rec)
    check_now(cctx, row["id"])
    missing_for(cctx, row["id"], 4)
    receipts_read(cctx, receipts, 5)  # review #322 I2: no receipts read since it went: keep waiting
    check_now(cctx, row["id"])
    assert case_for(cctx, rec)["status"] == "open"
    receipts_read(cctx, receipts, 1)
    check_now(cctx, row["id"])
    done = case_for(cctx, rec)
    assert (done["status"], done["outcome_code"], done["outcome_amount_minor"]) == ("done", "not_needed", None)


def test_nc_152_06b_receipts_never_read_closes_after_the_limit(cctx):  # noqa: F811
    rec, receipts, _cust = seed(cctx)
    open_due(cctx)
    row = case_for(cctx, rec)
    vanish(cctx, rec)
    check_now(cctx, row["id"])
    receipts_read(cctx, receipts, 100)
    missing_for(cctx, row["id"], 47)
    check_now(cctx, row["id"])
    assert case_for(cctx, rec)["status"] == "open"
    missing_for(cctx, row["id"], 49)
    check_now(cctx, row["id"])
    assert case_for(cctx, rec)["outcome_code"] == "not_needed"


def test_nc_152_06c_paid_before_opening_confirmed_after(cctx):  # noqa: F811
    """Review #322 M1: money in on D-1, Báo thu still pending when the case opens on D, confirmed after."""
    rec, receipts, _cust = seed(cctx)
    early = receipt(cctx, receipts, 800_000, status="pending", day=datetime.now(VN).date() - timedelta(days=1))
    open_due(cctx)
    row = case_for(cctx, rec)
    assert subject(cctx, row["id"])["receipts_at_open_minor"] == 0
    with cctx["admin"].begin() as c:
        c.execute(text("UPDATE biz_receipts SET status='confirmed' WHERE id=:id"), {"id": early})
    vanish(cctx, rec)
    check_now(cctx, row["id"])
    done = case_for(cctx, rec)
    assert (done["status"], done["outcome_code"], done["outcome_amount_minor"]) == ("done", "paid", 800_000)


def test_nc_152_06d_receivable_back_restarts_the_wait(cctx):  # noqa: F811
    """Review #322 L1: a source that missed the receivable once does not shorten the wait of a later real removal."""
    rec, receipts, _cust = seed(cctx)
    open_due(cctx)
    row = case_for(cctx, rec)
    with cctx["admin"].begin() as c:
        saved = dict(c.execute(text("SELECT * FROM biz_receivables WHERE id=:id"), {"id": rec}).mappings().one())
    vanish(cctx, rec)
    check_now(cctx, row["id"])
    missing_for(cctx, row["id"], 10)
    with cctx["admin"].begin() as c:
        cols = ", ".join(saved)
        values = ", ".join("CAST(:extra AS jsonb)" if k == "extra" else ":" + k for k in saved)
        c.execute(text(f"INSERT INTO biz_receivables({cols}) VALUES ({values})"), saved | {"extra": json.dumps(saved["extra"])})
    check_now(cctx, row["id"])
    assert subject(cctx, row["id"])["missing_since"] is None and case_for(cctx, rec)["status"] == "open"
    vanish(cctx, rec)
    receipts_read(cctx, receipts, 0)
    check_now(cctx, row["id"])
    check_now(cctx, row["id"])
    assert case_for(cctx, rec)["status"] == "open"  # a fresh 3-hour wait


@pytest.mark.parametrize("old", [True, False])
def test_nc_152_07_without_document_closes_at_once(cctx, old):  # noqa: F811
    """A case opened before ONE-152 (no subject) or a receivable without a document: as before."""
    rec, _receipts, _cust = seed(cctx, doc=None)
    open_due(cctx)
    row = case_for(cctx, rec)
    if old:
        with cctx["admin"].begin() as c:
            c.execute(text("DELETE FROM collection_subjects WHERE case_id=:id"), {"id": row["id"]})
    else:
        assert subject(cctx, row["id"])["source_type"] is None
    vanish(cctx, rec)
    check_now(cctx, row["id"])
    assert case_for(cctx, rec)["outcome_code"] == "not_needed"


def test_nc_152_08_app_cannot_rewrite_a_subject(cctx):  # noqa: F811
    rec, _receipts, _cust = seed(cctx)
    open_due(cctx)
    row = case_for(cctx, rec)
    for column, value in (("open_minor", 1), ("source_external_id", "'99'"), ("receivable_external_id", "'x'")):
        with pytest.raises(ProgrammingError), tenant_transaction(engine(), TenantContext(cctx["a"])) as c:
            c.execute(text(f"UPDATE collection_subjects SET {column} = {value} WHERE case_id=:id"), {"id": row["id"]})
    with tenant_transaction(engine(), TenantContext(cctx["b"])) as c:  # other tenant sees nothing
        assert c.scalar(text("SELECT count(*) FROM collection_subjects")) == 0


def seed_cash(ctx):
    with ctx["admin"].begin() as c:
        s = Seed(c, ctx["a"], ctx["owner"], entity="receipts", synced=datetime.now(UTC))
        for day, amount, status, kind in ((date(2026, 11, 1), 100_000, "confirmed", "order"),
                                          (date(2026, 11, 30), 200_000, "confirmed", "service_ticket"),
                                          (date(2026, 11, 15), 400_000, "confirmed", "opening_debt"),
                                          (date(2026, 11, 15), 800_000, "confirmed", None),
                                          (date(2026, 12, 1), 9_000_000, "confirmed", "order"),
                                          (date(2026, 10, 31), 9_000_000, "confirmed", "order"),
                                          (date(2026, 11, 10), 50_000, "pending", "order"),
                                          (date(2026, 11, 10), 9_000_000, "rejected", "order")):
            s.row("biz_receipts", received_on=day, amount_minor=amount, status=status, source_type=kind,
                  source_external_id="1" if kind else None)
        t = s.add_source(ctx["owner"], entity="service_tickets", synced=datetime.now(UTC))
        s.source = t
        old = datetime.now(UTC) - timedelta(days=10)
        s.row("biz_service_tickets", opened_at=vn(2026, 11, 3), status="completed", completed_at=vn(2026, 11, 4),
              total_minor=700_000)
        s.row("biz_service_tickets", opened_at=vn(2026, 10, 28), status="completed", completed_at=vn(2026, 11, 30, 23, 30),
              total_minor=300_000)
        s.row("biz_service_tickets", opened_at=vn(2026, 11, 20), status="cancelled")
        s.row("biz_service_tickets", opened_at=vn(2026, 11, 30, 23, 59), status="completed", completed_at=vn(2026, 12, 1, 0, 5),
              total_minor=9_000_000)
        s.row("biz_service_tickets", opened_at=old, status="open")
        s.row("biz_service_tickets", opened_at=datetime.now(UTC), status="open")
        # A deleted source counts nowhere.
        d = s.add_source(ctx["owner"], entity="receipts", status="deleted")
        s.source = d
        s.row("biz_receipts", received_on=date(2026, 11, 15), amount_minor=9_000_000, status="confirmed")
        s.source = s.add_source(ctx["owner"], entity="service_tickets", status="deleted")
        s.row("biz_service_tickets", opened_at=old, status="open")
        # Another tenant.
        c.execute(text("INSERT INTO users(id, email, display_name, status) VALUES (:u, :e, 'B owner', 'active')"),
                  {"u": ctx["b_user"], "e": f"{ctx['b_user']}@example.invalid"})
        c.execute(text("INSERT INTO memberships(id, organization_id, user_id, role, status) VALUES (gen_random_uuid(), :b, :u, 'owner', 'active')"),
                  {"b": ctx["b"], "u": ctx["b_user"]})
        b = Seed(c, ctx["b"], ctx["b_user"], entity="receipts")
        b.row("biz_receipts", received_on=date(2026, 11, 15), amount_minor=9_000_000, status="confirmed")


def test_nc_152_09_metrics_cash_in_and_service(mctx):  # noqa: F811
    seed_cash(mctx)
    r = mctx["client"].get("/org/business-metrics", params={"from": "2026-11-01", "to": "2026-11-30"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["cash_in"] == {"receipts": 4, "received_minor": 1_500_000, "order_minor": 100_000,
                               "service_ticket_minor": 200_000, "opening_debt_minor": 400_000,
                               "pending_items": 1, "pending_minor": 50_000}
    assert body["service"] == {"opened": 3, "completed": 2, "completed_total_minor": 1_000_000,
                               "failed_or_cancelled": 1, "open_now": 2, "open_over_7_days": 1}


def test_nc_152_10_board_shows_cash_in_and_flags_long_open_tickets(mctx):  # noqa: F811
    seed_cash(mctx)
    r = mctx["client"].get("/org/board/weekly", params={"week_end": "2026-11-30"})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["cash_in"]["this_week"]["received_minor"] == 200_000  # 24–30/11
    assert b["cash_in"]["previous_week"]["received_minor"] == 0  # 17–23/11 has none; 15/11 is two weeks back
    assert b["cash_in"]["change_percent"] is None
    assert b["service"]["this_week"]["completed"] == 1
    assert "service_open_long" in [f["key"] for f in b["flags"]]

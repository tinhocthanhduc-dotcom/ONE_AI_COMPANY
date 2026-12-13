"""Debt collection as a case process (ONE-084, ADR-0007 C05; PROCESSES.md P6).

Every receivable synced from the customer's own software (`biz_receivables`) that is due today or overdue, still
open and not cancelled, gets one "Thu nợ" case. A case moves on data, not on what anyone says:

  remind1 (person, Finance) -> wait1 (3 days) -> remind2 (person) -> wait2 (4 days) -> call (person, Sales)
    call: customer promised (date, amount) -> promised (waits until that day)  |  no promise -> remind3
  promised: day passed and still owed -> remind3 (person, Finance) -> owner (the owner decides) -> call | done

At every step a check reads the receivable: paid in full -> the case closes ("paid"); cancelled or gone from the
source -> closes ("not_needed"). ONE-152: a source that lists only documents still owed (the app API) drops a
receivable once paid; the case remembers its document (collection_subjects), so when the receivable is gone the
receipts (Báo thu) for that document confirmed since the case opened decide: paid in full -> "paid", less ->
"partly_paid" (the rest was settled another way: return, discount), none -> wait MISSING_GRACE and a receipts read
(at most MISSING_LIMIT), then "not_needed". Reminders are sent by people (phone, Zalo) outside ONE for now: nothing here
sends anything, calls a model or writes back to the customer's software. A receivable gets one collection case
ever (not reopened after an owner's decision); further rounds are a new receivable in the source.
"""
from datetime import timedelta

import biz_metrics
import cases
import processes
import support
from processes import DONE, CheckResult, Process, Step
from sqlalchemy import text

PROCESS_KEY = "collect"
SUBJECT = "receivable"
WAIT1 = timedelta(days=3)
WAIT2 = timedelta(days=4)
OPEN_PER_PASS = 50
# ONE-152: receipts sync on their own schedule (60 minutes for the app API); wait this long after a receivable is
# gone before deciding nobody paid it.
MISSING_GRACE = timedelta(hours=3)
# Review #322 I2: past the grace, still wait for a receipts read after the receivable went, but never longer than this.
MISSING_LIMIT = timedelta(hours=48)
OUTCOMES = ("paid", "partly_paid", "stop_credit", "write_off", "legal", "not_needed")


def _receivable(conn, row):
    return conn.execute(text(f"""SELECT r.amount_minor, r.paid_minor,
        {biz_metrics._CANCELLED_SQL.format(col="r.status")} AS cancelled
      FROM biz_receivables r WHERE r.id = CAST(:id AS uuid) AND {biz_metrics._LIVE.format(t="r")}"""),
      {"id": row["subject_ref"], "cancelled": list(biz_metrics.CANCELLED)}).mappings().first()


def _confirmed(conn, kind, ref):
    """Confirmed receipts (any live source) paying one document, whatever day the money came in."""
    return conn.scalar(text(f"""SELECT coalesce(sum(t.amount_minor), 0) FROM biz_receipts t
      WHERE {biz_metrics._LIVE.format(t="t")} AND t.status = 'confirmed'
        AND t.source_type = :kind AND t.source_external_id = :ref"""), {"kind": kind, "ref": ref})


def _receipts_synced_since(conn, moment):
    """A live receipts source finished a read after `moment`, or there is no receipts source at all."""
    return conn.scalar(text("""SELECT NOT EXISTS (SELECT 1 FROM data_sources WHERE entity = 'receipts' AND deleted_at IS NULL)
      OR EXISTS (SELECT 1 FROM data_sources WHERE entity = 'receipts' AND deleted_at IS NULL
        AND last_synced_at > :moment)"""), {"moment": moment})


def _gone(conn, row):
    """The receivable left the source. Receipts for its document confirmed since the case opened (the total now less
    the total at opening; review #322 M1: received_on may be before the case opened) decide paid / partly paid.
    Without one yet, wait MISSING_GRACE and for a receipts read after the receivable went (review #322 I2), at most
    MISSING_LIMIT, then not needed. Cases opened before ONE-152 have no subject."""
    subject = conn.execute(text("""SELECT source_type, source_external_id, open_minor, receipts_at_open_minor,
        missing_since FROM collection_subjects WHERE case_id = :id"""), {"id": row["id"]}).mappings().first()
    if subject is not None and subject["source_external_id"] is not None:
        received = _confirmed(conn, subject["source_type"], subject["source_external_id"]) - subject["receipts_at_open_minor"]
        if received > 0:
            if received >= subject["open_minor"]:
                return CheckResult(DONE, "Dữ liệu nguồn ghi đã thu đủ (Báo thu đã xác nhận).", "paid", int(received))
            return CheckResult(DONE, "Đã thu một phần (Báo thu đã xác nhận); phần còn lại nguồn đã tất toán cách khác.",
                               "partly_paid", int(received))
        now = conn.scalar(text("SELECT clock_timestamp()"))
        since = subject["missing_since"]
        if since is None:
            conn.execute(text("UPDATE collection_subjects SET missing_since = :now WHERE case_id = :id"),
                         {"now": now, "id": row["id"]})
            return None
        if now < since + MISSING_GRACE:
            return None
        if now < since + MISSING_LIMIT and not _receipts_synced_since(conn, since):
            return None
    return CheckResult(DONE, "Khoản nợ không còn trong dữ liệu nguồn (đã hủy hoặc xóa).", "not_needed")


def settled(conn, row):
    """Close when the data says the debt is over: paid in full, cancelled, or no longer in a live source."""
    r = _receivable(conn, row)
    if r is None:
        return _gone(conn, row)
    # Review #322 L1: the receivable is back (a source missed it once): the wait starts again next time it goes.
    conn.execute(text("""UPDATE collection_subjects SET missing_since = NULL
      WHERE case_id = :id AND missing_since IS NOT NULL"""), {"id": row["id"]})
    if r["cancelled"]:
        return CheckResult(DONE, "Khoản nợ không còn trong dữ liệu nguồn (đã hủy hoặc xóa).", "not_needed")
    if r["paid_minor"] >= r["amount_minor"]:
        return CheckResult(DONE, "Dữ liệu nguồn ghi đã thu đủ.", "paid", int(r["paid_minor"]))
    return None


def _waited(conn, row, wait, then):
    result = settled(conn, row)
    if result is not None:
        return result
    now = conn.scalar(text("SELECT clock_timestamp()"))
    return CheckResult(then, "Hết thời gian chờ, chưa thu đủ.") if now >= row["step_started_at"] + wait else None


def after_wait1(conn, row):
    return _waited(conn, row, WAIT1, "remind2")


def after_wait2(conn, row):
    return _waited(conn, row, WAIT2, "call")


def after_promise(conn, row):
    result = settled(conn, row)
    if result is not None:
        return result
    now = conn.scalar(text("SELECT clock_timestamp()"))
    if row["step_due_at"] is not None and now > row["step_due_at"]:
        return CheckResult("remind3", "Quá ngày khách hứa, chưa thu đủ.")
    return None


H = timedelta(hours=1)
COLLECT = processes.register(Process(
    key=PROCESS_KEY, version=1, title="Thu nợ", outcomes=OUTCOMES,
    steps=(
        Step("remind1", "Nhắc nợ lần 1 (lịch sự, kèm số tiền và nội dung chuyển khoản)", "finance", "person",
             timedelta(hours=24), ("wait1",), check=settled, check_every=H),
        Step("wait1", "Chờ khách trả (3 ngày)", "finance", "A", None, ("remind2",), check=after_wait1, check_every=H),
        Step("remind2", "Nhắc nợ lần 2 (nêu số ngày quá hạn)", "finance", "person", timedelta(hours=24), ("wait2",),
             check=settled, check_every=H, assign_to="department"),
        Step("wait2", "Chờ khách trả (4 ngày)", "finance", "A", None, ("call",), check=after_wait2, check_every=H),
        Step("call", "Gọi khách, ghi lời hứa trả", "sales", "person", timedelta(hours=48), ("remind3", "promised"),
             check=settled, check_every=H, assign_to="department", promise_to="promised"),
        Step("promised", "Chờ tới ngày khách hứa", "sales", "A", None, ("remind3",), check=after_promise,
             check_every=H),
        Step("remind3", "Nhắc nợ lần 3", "finance", "person", timedelta(hours=24), ("owner",), check=settled,
             check_every=H, assign_to="department"),
        Step("owner", "Chủ quyết: gọi tiếp, ngưng bán chịu, xóa nợ hay nhờ pháp lý", "owner", "C",
             timedelta(hours=72), ("call", DONE), check=settled, check_every=H, assign_to="owner"),
    ),
))


def _vnd(minor):
    return f"{int(minor):,}".replace(",", ".") + " đ"


def open_due(conn, org, limit=OPEN_PER_PASS):
    """Open a case for each live receivable due by today (Vietnam date, the organization's zone) that never had
    one. Returns the number opened. Call in a tenant transaction."""
    tz = biz_metrics._timezone(conn)
    rows = conn.execute(text(f"""SELECT r.id, r.amount_minor - r.paid_minor AS open, r.due_date, c.display_name,
        r.external_id, r.source_type, r.source_external_id
      FROM biz_receivables r
      LEFT JOIN biz_customers c ON c.organization_id = r.organization_id AND c.id = r.customer_id
      WHERE {biz_metrics._LIVE.format(t="r")} AND r.amount_minor > r.paid_minor AND r.due_date IS NOT NULL
        AND r.due_date <= (now() AT TIME ZONE :tz)::date
        AND NOT {biz_metrics._CANCELLED_SQL.format(col="r.status")}
        AND NOT EXISTS (SELECT 1 FROM cases k WHERE k.process_key = :p AND k.subject_type = :s
          AND k.subject_ref = r.id::text)
      ORDER BY r.due_date, r.id LIMIT :limit"""),
      {"tz": tz, "p": PROCESS_KEY, "s": SUBJECT, "cancelled": list(biz_metrics.CANCELLED), "limit": limit}).mappings().all()
    opened = 0
    for r in rows:
        name, _hits = support.mask(" ".join(str(r["display_name"] or "khách chưa khớp").split())[:80])
        title = f"Thu nợ {name}: {_vnd(r['open'])} (hạn {r['due_date'].strftime('%d/%m/%Y')})"
        who = cases.suggest_assignee(conn, org, "finance")
        _id, created = cases.open_case(conn, org, COLLECT, title=title[:200], assignee_type="user" if who else None,
                                       assignee_id=who, subject_type=SUBJECT, subject_ref=str(r["id"]))
        if created:
            kind = r["source_type"] if r["source_external_id"] else None
            ref = r["source_external_id"] if r["source_type"] else None
            conn.execute(text("""INSERT INTO collection_subjects(case_id, organization_id, receivable_external_id,
                source_type, source_external_id, open_minor, receipts_at_open_minor)
              VALUES (:case, :org, :ext, :kind, :ref, :open, :before)"""),
                         {"case": _id, "org": org, "ext": r["external_id"], "open": r["open"], "kind": kind, "ref": ref,
                          "before": _confirmed(conn, kind, ref) if ref else 0})
        opened += int(created)
    return opened


def due_organizations(engine):
    with engine.connect() as conn:
        return conn.execute(text("SELECT organization_id FROM collection_due_organizations()")).scalars().all()

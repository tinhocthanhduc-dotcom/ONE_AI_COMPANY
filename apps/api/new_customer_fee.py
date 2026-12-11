"""Fee per new customer and "no new customer, no monthly fee" (ONE-104, docs/PRICING.md, DATA-CONTRACT §83).

Client side (every organization):
* The new customers ONE counted in a closed month are the inquiries with `counted_new` whose first order falls in
  that month (Vietnam date, ONE-099). The client's owner approves that list once, optionally leaving some out with a
  note (`new_customer_reviews`, written once). ONE's fee is computed from the approved number only.
* A month can be approved from SETTLE_DAYS days after it closed, so late order syncs still count.
* Not approved within AUTO_APPROVE_DAYS of the approval case: ONE approves the whole list (Founder, 11/12/2026),
  closes the case with a note and records `new_customer_review.auto_approve`.

ONE side (house organization), see one_billing.fee_round:
* For a paid subscription of a customer linked to a platform organization, every month from FEE_FROM is billed in
  arrears: once the client approved the month (or ONE counted nobody), ONE drafts one invoice "plan price + approved ×
  FEE_MINOR", or none when nobody was approved (the month's plan price is not charged). A customer with two
  subscriptions in a month pays the fee once. Months approved late are still billed.
* ONE reads the client's numbers in the client's own transaction (RLS) and records the read there; never names,
  phones or tax codes.
"""
from datetime import date, timedelta
from uuid import uuid4

import audit
import cases
import processes
from processes import DONE, CheckResult, Process, Step
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

FEE_MINOR = 300_000  # Founder chose one rate for every plan, 11/12/2026
FEE_FROM = date(2026, 12, 1)  # first month billed this way (decided 11/12/2026; earlier months were billed in advance)
MAX_BACK = 24  # months the billing round looks back for a month not settled yet
SETTLE_DAYS = 2
AUTO_APPROVE_DAYS = 7  # Founder, 11/12/2026: not approved within 7 days of the case -> ONE approves the whole list
MAX_LIST = 1000
REVIEW_KEY = "new_customer_review"
REVIEW_SUBJECT = "month"
VN_DATE = "(first_order_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date"


class Invalid(ValueError):
    pass


def next_month(month):
    return date(month.year + month.month // 12, month.month % 12 + 1, 1)


def previous_month(day):
    return (day.replace(day=1) - timedelta(days=1)).replace(day=1)


def ready(month, today):
    """A month's list is final SETTLE_DAYS days after it closed."""
    return today >= next_month(month) + timedelta(days=SETTLE_DAYS)


def counted(conn, month):
    """New customers ONE counted in `month`: one row per counted inquiry (one per customer and first order)."""
    rows = conn.execute(text(f"""SELECT id, name, source, first_order_at, first_order_minor FROM inquiries
      WHERE counted_new AND {VN_DATE} >= :start AND {VN_DATE} < :end ORDER BY first_order_at, id LIMIT :limit"""),
      {"start": month, "end": next_month(month), "limit": MAX_LIST + 1}).mappings().all()
    if len(rows) > MAX_LIST:
        raise Invalid("too many")
    return [dict(r) for r in rows]


def review(conn, month):
    row = conn.execute(text("""SELECT id, month, counted, excluded_ids, approved, note, approved_by, approved_at,
        auto_approved FROM new_customer_reviews WHERE month = :m"""), {"m": month}).mappings().first()
    return dict(row) if row else None


def approve(conn, org, user, month, excluded_ids, note, today):
    """The owner approves the month's list once. Returns the review row; Invalid when not allowed."""
    if not ready(month, today):
        raise Invalid("not ready")
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"ncreview:{org}:{month}"})
    if review(conn, month) is not None:
        raise Invalid("already approved")
    rows = counted(conn, month)
    ids = {str(r["id"]) for r in rows}
    excluded = sorted({str(i) for i in excluded_ids})
    if any(i not in ids for i in excluded):
        raise Invalid("excluded")
    note = " ".join((note or "").split())[:300]
    if excluded and not note:
        raise Invalid("note")
    review_id = uuid4()
    conn.execute(text("""INSERT INTO new_customer_reviews(id, organization_id, month, counted, excluded_ids, approved,
        note, approved_by) VALUES (:id, :org, :m, :counted, CAST(:excluded AS uuid[]), :approved, :note, :user)"""),
        {"id": review_id, "org": org, "m": month, "counted": len(rows), "excluded": excluded,
         "approved": len(rows) - len(excluded), "note": note, "user": user})
    audit.record(conn, org, "new_customer_review.approve", actor_id=user, target_type="new_customer_review",
                 target_id=review_id, metadata={"month": month.isoformat()[:7], "counted": len(rows),
                                                "excluded": len(excluded)})
    return review(conn, month)


def _approved(conn, row):
    if review(conn, date.fromisoformat(row["subject_ref"] + "-01")) is not None:
        return CheckResult(DONE, "Chủ đã duyệt danh sách khách mới.", "approved")
    return None


REVIEW = processes.register(Process(
    key=REVIEW_KEY, version=1, title="Duyệt khách mới tháng trước", outcomes=("approved",),
    steps=(
        Step("approve", "Xem danh sách khách mới ONE đếm được tháng trước, bỏ người không đúng (ghi lý do) rồi duyệt",
             "owner", "C", timedelta(days=3), (DONE,), check=_approved, check_every=timedelta(hours=1),
             assign_to="owner"),
    ),
))


def _owner(conn, org):
    return conn.scalar(text("""SELECT user_id FROM memberships WHERE organization_id=:org AND role='owner'
      AND status='active' AND deleted_at IS NULL ORDER BY created_at, user_id LIMIT 1"""), {"org": org})


def _auto_approve(conn, org, month, ref):
    """Approve the whole list once its first case is AUTO_APPROVE_DAYS old and still nobody approved it. The case is
    closed with a note saying so (that is how the client learns it); audit `new_customer_review.auto_approve`."""
    case = conn.execute(text("""SELECT id, created_at FROM cases WHERE process_key = :p AND subject_type = :s
      AND subject_ref = :r ORDER BY created_at LIMIT 1"""), {"p": REVIEW_KEY, "s": REVIEW_SUBJECT, "r": ref}).mappings().first()
    if case is None or conn.scalar(text("SELECT clock_timestamp()")) < case["created_at"] + timedelta(days=AUTO_APPROVE_DAYS):
        return None
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"ncreview:{org}:{month}"})
    if review(conn, month) is not None:
        return review(conn, month)
    rows = counted(conn, month)
    review_id = uuid4()
    conn.execute(text("""INSERT INTO new_customer_reviews(id, organization_id, month, counted, approved, note,
        auto_approved) VALUES (:id, :org, :m, :n, :n, :note, true)"""),
        {"id": review_id, "org": org, "m": month, "n": len(rows),
         "note": f"ONE tự duyệt: quá {AUTO_APPROVE_DAYS} ngày chưa duyệt"})
    audit.record(conn, org, "new_customer_review.auto_approve", actor_type="system",
                 target_type="new_customer_review", target_id=review_id,
                 metadata={"month": ref, "counted": len(rows), "days": AUTO_APPROVE_DAYS})
    row = conn.execute(text("SELECT * FROM cases WHERE id = :id FOR UPDATE"), {"id": case["id"]}).mappings().first()
    if row["status"] == "open":
        cases.advance(conn, org, row, DONE, actor_type="system", outcome_code="approved",
                      note=f"ONE tự duyệt {len(rows)} khách mới vì quá {AUTO_APPROVE_DAYS} ngày chưa duyệt.")
    return review(conn, month)


def read_for_house(engine, client_org, house, month, today):
    """Numbers of the client's approved month for ONE's invoice, read in the client's transaction.

    Returns {"counted", "excluded", "approved", "approved_at"}, or None while ONE must wait (month not settled, or new
    customers counted but not approved yet: then the client's owner gets one case to approve them)."""
    if not ready(month, today):
        return None
    ref = month.isoformat()[:7]
    with tenant_transaction(engine, TenantContext(client_org)) as conn:
        row = review(conn, month)
        if row is not None:
            result = {"counted": row["counted"], "excluded": len(row["excluded_ids"]), "approved": row["approved"],
                      "approved_at": row["approved_at"]}
        else:
            count = len(counted(conn, month))
            if count == 0:
                result = {"counted": 0, "excluded": 0, "approved": 0,
                          "approved_at": conn.scalar(text("SELECT clock_timestamp()"))}
            else:
                row = _auto_approve(conn, client_org, month, ref)
                if row is not None:
                    result = {"counted": row["counted"], "excluded": 0, "approved": row["approved"],
                              "approved_at": row["approved_at"]}
                else:
                    owner = _owner(conn, client_org)
                    if owner is not None:
                        title = (f"Duyệt {count} khách mới tháng {month.strftime('%m/%Y')} (cơ sở tính phí ONE; "
                                 f"quá {AUTO_APPROVE_DAYS} ngày ONE tự duyệt)")
                        cases.open_case(conn, client_org, REVIEW, title=title[:200], assignee_type="user",
                                        assignee_id=owner, subject_type=REVIEW_SUBJECT, subject_ref=ref)
                    result = None
        audit.record(conn, client_org, "ledger.new_customers_read", actor_type="system", target_type="organization",
                     target_id=client_org, metadata={"house_org": str(house), "month": ref,
                                                     "approved": None if result is None else result["approved"]})
    return result


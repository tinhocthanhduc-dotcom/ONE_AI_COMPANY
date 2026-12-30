"""Inquiries ("khách hỏi") of every organization and the case that answers them (ONE-098, DATA-CONTRACT §78).

The owner chose on 11/12/2026 that ONE is sold as an outsourced sales department paid per new customer. The first
piece is a funnel every client has: each person who asks (call, Zalo, Facebook, website, walk-in, referral...) is
recorded with its source, and a case "Trả lời khách hỏi" opens at once:

  reply (answer within REPLY_MINUTES in working hours; reminder, then CEO, then owner every REPLY_GRACE)
    -> follow (quote, book a visit and close the order; 2 days)

The case follows the inquiry's stage, which the assignee (or an admin) sets: replied/quoted -> follow, won or lost
-> closed with that outcome. Outside working hours (Mon-Sat WORK_START-WORK_END, Vietnam time) the five minutes
start at the next opening. The phone number and tax code are level R (admin+ and the assignee only), never sent to
a model, never in audit metadata. Nothing here sends anything outside the system.
"""
import re
from datetime import datetime, time, timedelta
from statistics import median
from uuid import uuid4
from zoneinfo import ZoneInfo

import audit
import biz_metrics
import cases
import match_keys
import one_leads
import processes
import sales_agent
from processes import DONE, CheckResult, Process, Step
from sqlalchemy import text

PROCESS_KEY = "inquiry"
SUBJECT = "inquiry"
SOURCES = ("phone_call", "zalo", "facebook", "website", "google_maps", "google_ads", "walk_in", "referral",
           "field_visit", "new_business", "other", "zalo_oa", "tiktok", "youtube")  # ONE-162: the last three
STAGES = ("new", "replied", "quoted", "won", "lost")
OPEN_STAGES = ("new", "replied", "quoted")
OUTCOMES = ("won", "lost", "not_needed")
REPLY_MINUTES = 5
REPLY_GRACE = timedelta(minutes=10)
WORK_START = time(7, 30)
WORK_END = time(18, 0)
WORK_DAYS = (0, 1, 2, 3, 4, 5)  # Monday..Saturday
SUMMARY_DAYS = 30
SUMMARY_ROWS = 20000
MAX_LIST = 500
VN = ZoneInfo("Asia/Ho_Chi_Minh")
MINUTE = timedelta(minutes=1)
# ONE-099: first order matching.
MATCH_DAYS = 60  # inquiries older than this without an order are no longer looked at
MATCH_PER_PASS = 200
ORDER_BEFORE = timedelta(days=1)  # an order typed in shortly before the inquiry was recorded still counts


# One normalization for inquiries and synced customers (ONE-099).
Invalid = match_keys.Invalid
phone = match_keys.phone
tax_code = match_keys.tax_code
CAMPAIGN_CODE = re.compile(r"[A-Z0-9][A-Z0-9-]{1,23}")


def campaign_code(value):
    """ONE-113: the campaign code the person read out ("td 136x" -> "TD136X"); None when empty."""
    if value is None:
        return None
    code = "".join(ch for ch in str(value).upper() if not ch.isspace())
    if not code:
        return None
    if not CAMPAIGN_CODE.fullmatch(code) or not any("A" <= ch <= "Z" for ch in code):
        raise Invalid("campaign_code")  # a code has a letter: digits only is a phone number in the wrong box
    return code


def _opening(moment):
    """The working moment at or after `moment` (aware), in Vietnam time."""
    local = moment.astimezone(VN)
    for _ in range(8):
        start = datetime.combine(local.date(), WORK_START, tzinfo=VN)
        end = datetime.combine(local.date(), WORK_END, tzinfo=VN)
        if local.weekday() in WORK_DAYS and local < end:
            return max(local, start)
        local = datetime.combine(local.date() + timedelta(days=1), WORK_START, tzinfo=VN)
    return local


def reply_due(received_at):
    """Deadline of the first answer: REPLY_MINUTES of working time after the inquiry arrived."""
    return _opening(received_at) + timedelta(minutes=REPLY_MINUTES)


def escalation_due(now):
    """Next escalation of an unanswered inquiry: REPLY_GRACE later, moved to working hours (review #220 I2)."""
    return _opening(now + REPLY_GRACE)


def follow_stage(conn, row):
    inquiry = conn.execute(text("""SELECT stage, matched_at, first_order_minor FROM inquiries
      WHERE id = CAST(:id AS uuid)"""), {"id": row["subject_ref"]}).mappings().first()
    if inquiry is None:
        return CheckResult(DONE, "Không còn khách hỏi này.", "not_needed")
    if inquiry["stage"] == "won" and inquiry["matched_at"] is not None:
        # ONE-099: the first order was found in the sales software; its total is the case's result.
        return CheckResult(DONE, "Có đơn đầu tiên trong phần mềm bán hàng.", "won", inquiry["first_order_minor"])
    if inquiry["stage"] == "won":
        return CheckResult(DONE, "Khách đã chốt đơn.", "won")
    if inquiry["stage"] == "lost":
        return CheckResult(DONE, "Khách không mua.", "lost")
    if inquiry["stage"] != "new" and row["step_key"] == "reply":
        return CheckResult("follow", "Đã trả lời khách.")
    return None


INQUIRY = processes.register(Process(
    key=PROCESS_KEY, version=1, title="Trả lời khách hỏi", outcomes=OUTCOMES,
    steps=(
        Step("reply", f"Gọi hoặc nhắn lại khách trong {REPLY_MINUTES} phút", "sales", "person",
             timedelta(minutes=REPLY_MINUTES), ("follow",), check=follow_stage, check_every=MINUTE, form="inquiry",
             grace=escalation_due),
        Step("follow", "Báo giá, hẹn và chốt đơn", "sales", "person", timedelta(days=2), (DONE,),
             check=follow_stage, check_every=timedelta(hours=1), form="inquiry"),
    ),
))


def _owner(conn, org):
    return conn.scalar(text("""SELECT user_id FROM memberships WHERE organization_id=:org AND role='owner'
      AND status='active' AND deleted_at IS NULL ORDER BY created_at, user_id LIMIT 1"""), {"org": org})


def create(conn, org, user, *, name, phone, tax_code, source, source_detail="", need="", assignee=None,
           campaign_code=None, received_at=None, ext_ref=None, due_from=None, with_case=True):
    """Insert an inquiry (values already cleaned and normalized) and open its answering case in the same
    transaction. Returns (inquiry id, case id, received at). ONE-118: a request read from the website keeps the
    time the customer sent it (`received_at`, never later than now) and the feed's id (`ext_ref`). ONE-126: a
    Messenger conversation is read late (every 15 minutes at best), so its five minutes count from `due_from`, the
    moment ONE saw it. ONE-242: with_case=False records the inquiry only (case id None)."""
    inquiry_id = uuid4()
    now = conn.scalar(text("SELECT clock_timestamp()"))
    received = min(received_at, now) if received_at is not None else now
    conn.execute(text("""INSERT INTO inquiries(id, organization_id, name, phone, tax_code, source, source_detail, need,
        campaign_code, received_at, created_by, ext_ref)
        VALUES (:id, :org, :name, :phone, :code, :source, :detail, :need, :campaign, :at, :user, :ext)"""),
                 {"id": inquiry_id, "org": org, "name": name, "phone": phone, "code": tax_code, "source": source,
                  "detail": source_detail, "need": need, "campaign": campaign_code, "at": received, "user": user,
                  "ext": ext_ref})
    case_id = open_case(conn, org, inquiry_id, name, max(received, due_from) if due_from else received, user,
                        assignee=assignee) if with_case else None
    return inquiry_id, case_id, received


def open_case(conn, org, inquiry_id, name, received_at, created_by, assignee=None):
    """The answering case of a new inquiry, given to `assignee` or the least loaded sales staff (else the owner),
    due REPLY_MINUTES of working time after it arrived. Returns the case id."""
    who = assignee or cases.suggest_assignee(conn, org, "sales") or _owner(conn, org)
    title = f"Khách hỏi: {one_leads.mask(name, 150)[0] or 'khách'}"[:200]
    case_id, created = cases.open_case(conn, org, INQUIRY, title=title, assignee_type="user" if who else None,
                                       assignee_id=who, subject_type=SUBJECT, subject_ref=str(inquiry_id),
                                       created_by=created_by)
    if created:
        conn.execute(text("UPDATE cases SET step_due_at=:due, version=version+1 WHERE id=:id"),
                     {"due": reply_due(received_at), "id": case_id})
    return case_id


def sync_case(conn, org, inquiry_id):
    """Apply the stage to the open case now (the case tick would do it within a minute)."""
    row = conn.execute(text("""SELECT * FROM cases WHERE process_key=:p AND subject_type=:s AND subject_ref=:r
      AND status='open' FOR UPDATE"""), {"p": PROCESS_KEY, "s": SUBJECT, "r": str(inquiry_id)}).mappings().first()
    if row is None:
        return
    result = follow_stage(conn, row)
    if result is not None:
        cases.advance(conn, org, row, result.to_step, actor_type="system", note=result.note,
                      outcome_code=result.outcome_code, outcome_amount_minor=result.outcome_amount_minor)


def assigned_to(conn, inquiry_id, user_id):
    """True when the inquiry's open case (or one closed in the last 7 days) is assigned to `user_id`."""
    return bool(conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM cases WHERE process_key=:p AND subject_type=:s
        AND subject_ref=:r AND assignee_type='user' AND assignee_id=:u
        AND (status='open' OR closed_at >= now() - interval '7 days'))"""),
        {"p": PROCESS_KEY, "s": SUBJECT, "r": str(inquiry_id), "u": user_id}))


def summary(conn, days=SUMMARY_DAYS):
    """Per source over the last `days`: received, answered, answered on time, median minutes to the first answer,
    won, lost (code-computed; working hours as in reply_due)."""
    # Review #224 I1: an inquiry made from a business the staff called (ONE-100) was not a person asking; it is
    # counted as received/won/lost but not in the five-minute answer figures.
    rows = conn.execute(text("""SELECT source, stage, received_at, first_reply_at, no_reply,
        EXISTS (SELECT 1 FROM prospects p WHERE p.inquiry_id = i.id) AS outbound FROM inquiries i
      WHERE received_at >= now() - make_interval(days => :days) ORDER BY received_at DESC LIMIT :limit"""),
      {"days": days, "limit": SUMMARY_ROWS}).mappings().all()
    by = {}
    for r in rows:
        s = by.setdefault(r["source"], {"source": r["source"], "received": 0, "replied": 0, "on_time": 0, "won": 0,
                                        "lost": 0, "outbound": 0, "_minutes": []})
        s["received"] += 1
        s["won"] += r["stage"] == "won"
        s["lost"] += r["stage"] == "lost"
        if r["outbound"]:
            s["outbound"] += 1
        elif r["first_reply_at"] is not None and not r["no_reply"]:
            s["replied"] += 1
            s["on_time"] += r["first_reply_at"] <= reply_due(r["received_at"])
            start = _opening(r["received_at"])
            s["_minutes"].append(max(0.0, (r["first_reply_at"] - start).total_seconds() / 60))
    out = []
    for s in sorted(by.values(), key=lambda x: (-x["received"], x["source"])):
        minutes = s.pop("_minutes")
        s["median_reply_minutes"] = round(median(minutes), 1) if minutes else None
        inbound = s["received"] - s["outbound"]
        s["on_time_percent"] = round(s["on_time"] * 100 / inbound) if inbound else None
        out.append(s)
    total = {k: sum(s[k] for s in out) for k in ("received", "replied", "on_time", "won", "lost", "outbound")}
    inbound = total["received"] - total["outbound"]
    total["on_time_percent"] = round(total["on_time"] * 100 / inbound) if inbound else None
    return {"days": days, "sources": out, "total": total, "truncated": len(rows) >= SUMMARY_ROWS}


# ---- ONE-099: the first order of each inquiry, and new customers by source --------------------------------------

def _live(t):
    return biz_metrics._LIVE.format(t=t)


def _not_cancelled(col):
    return f"NOT {biz_metrics._CANCELLED_SQL.format(col=col)}"


def _order_by_ref(conn, ref, params):
    """ONE-119: the earliest live, not cancelled order that carries the inquiry's code, with its customer."""
    return conn.execute(text(f"""SELECT o.id, o.customer_id, o.ordered_at, o.total_minor, c.display_name
      FROM biz_orders o LEFT JOIN biz_customers c ON c.id = o.customer_id
      WHERE o.extra->>'one_ref' = :ref AND {_live("o")} AND {_not_cancelled("o.status")}
      ORDER BY o.ordered_at, o.id LIMIT 1"""), params | {"ref": ref}).mappings().first()


def match_orders(conn, org, limit=MATCH_PER_PASS):
    """Find the first order of inquiries not matched yet (last MATCH_DAYS days). ONE-119: first an order of the
    sales software that carries the inquiry's code (ref); else customers whose phone or tax code hash equals the
    inquiry's, then their earliest live, not cancelled order placed since ORDER_BEFORE before the inquiry. Records
    it once, moves an open inquiry to "won" and closes its case. Returns the number matched. Without
    ONE_CONTACT_HASH_KEY only the code is used."""
    hashing = match_keys.enabled()
    rows = conn.execute(text("""SELECT id, ref, phone, tax_code, received_at, stage FROM inquiries
      WHERE matched_at IS NULL AND received_at >= now() - make_interval(days => :days)
      ORDER BY received_at, id LIMIT :limit"""), {"days": MATCH_DAYS, "limit": limit}).mappings().all()
    matched = 0
    params = {"cancelled": list(biz_metrics.CANCELLED)}
    for r in rows:
        since = r["received_at"] - ORDER_BEFORE
        by_ref = _order_by_ref(conn, r["ref"], params)
        if by_ref is not None:
            order, by = by_ref, "ref"
            ids = [order["customer_id"]] if order["customer_id"] is not None else []
            name = order["display_name"]
        else:
            if not hashing:
                continue
            ph, th = match_keys.digest("phone", r["phone"], org), match_keys.digest("tax", r["tax_code"], org)
            if ph is None and th is None:
                continue
            customers = conn.execute(text(f"""SELECT c.id, c.display_name, (c.phone_hash = :ph) AS by_phone
              FROM biz_customers c WHERE (c.phone_hash = :ph OR c.tax_hash = :th) AND {_live("c")}"""),
              {"ph": ph, "th": th}).mappings().all()
            if not customers:
                continue
            ids = [c["id"] for c in customers]
            order = conn.execute(text(f"""SELECT o.id, o.customer_id, o.ordered_at, o.total_minor FROM biz_orders o
              WHERE o.customer_id = ANY(:ids) AND o.ordered_at >= :since AND {_live("o")} AND {_not_cancelled("o.status")}
              ORDER BY o.ordered_at, o.id LIMIT 1"""), params | {"ids": ids, "since": since}).mappings().first()
            if order is None:
                continue
            customer = next(c for c in customers if c["id"] == order["customer_id"])
            by, name = "phone" if customer["by_phone"] else "tax_code", customer["display_name"]
        # A customer the code names but the software did not link is not known to be new: never counted.
        bought_before = True if not ids else conn.scalar(text(f"""SELECT EXISTS(SELECT 1 FROM biz_orders o
          WHERE o.customer_id = ANY(:ids) AND o.ordered_at < LEAST(:since, :oat) AND {_live("o")}
            AND {_not_cancelled("o.status")})"""), params | {"ids": ids, "since": since, "oat": order["ordered_at"]})
        # Review #222 M1: a person who asked twice (a call, then Zalo) is one new customer. Only the earliest
        # inquiry of this customer/first order counts; the others close as won but are not counted again.
        counted = not bought_before and not conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM inquiries
          WHERE counted_new AND (first_order_id = :oid OR customer_id = ANY(:ids)))"""), {"oid": order["id"], "ids": ids})
        conn.execute(text("""UPDATE inquiries SET matched_at=clock_timestamp(), matched_by=:by, customer_id=:cid,
            customer_name=:cname, first_order_id=:oid, first_order_at=:oat, first_order_minor=:total,
            customer_was_new=:new, counted_new=:counted, no_reply = no_reply OR stage = 'new',
            stage=CASE WHEN stage IN ('new', 'replied', 'quoted') THEN 'won' ELSE stage END,
            first_reply_at=COALESCE(first_reply_at, GREATEST(received_at, LEAST(CAST(:oat AS timestamptz), clock_timestamp()))),
            updated_at=now(), version=version+1 WHERE id=:id"""),
                     {"by": by, "cid": order["customer_id"],
                      "cname": one_leads.mask(sales_agent._display(name, 300), 300)[0] if name else None,
                      "oid": order["id"], "oat": order["ordered_at"], "total": order["total_minor"], "new": not bought_before,
                      "counted": counted, "id": r["id"]})
        sync_case(conn, org, r["id"])
        audit.record(conn, org, "inquiry.match", actor_type="system", target_type="inquiry", target_id=r["id"],
                     metadata={"matched_by": by, "customer_was_new": not bought_before, "counted_new": counted,
                               "stage_before": r["stage"]})
        matched += 1
    return matched


def link_quotes(conn, org, limit=MATCH_PER_PASS):
    """ONE-119: an open inquiry (new or replied) whose code is on a quote the sales software sent (or the customer
    accepted) moves to "quoted"; its answering case follows. Returns the number moved."""
    rows = conn.execute(text(f"""SELECT i.id, i.stage, min(q.quoted_at) AS quoted_at FROM inquiries i
      JOIN biz_quotes q ON q.one_ref = i.ref AND q.status IN ('sent', 'accepted') AND {_live("q")}
      WHERE i.stage IN ('new', 'replied') AND i.received_at >= now() - make_interval(days => :days)
      GROUP BY i.id, i.stage ORDER BY min(q.quoted_at), i.id LIMIT :limit"""),
                        {"days": MATCH_DAYS, "limit": limit}).mappings().all()
    for r in rows:
        conn.execute(text("""UPDATE inquiries SET stage='quoted',
            first_reply_at=COALESCE(first_reply_at, GREATEST(received_at, LEAST(CAST(:at AS timestamptz), clock_timestamp()))),
            updated_at=now(), version=version+1 WHERE id=:id"""), {"at": r["quoted_at"], "id": r["id"]})
        sync_case(conn, org, r["id"])
        audit.record(conn, org, "inquiry.quoted", actor_type="system", target_type="inquiry", target_id=r["id"],
                     metadata={"stage_before": r["stage"], "via": "ref"})
    return len(rows)


def due_organizations(engine):
    """Organizations with an orders or (ONE-119) quotes source: only they can have a first order or quote to find."""
    with engine.connect() as conn:
        return conn.execute(text("""SELECT organization_id FROM source_organizations('orders')
          UNION SELECT organization_id FROM source_organizations('quotes')""")).scalars().all()


def new_customers(conn, month_start, month_end):
    """New customers whose first order falls in [month_start, month_end) (Vietnam dates): through inquiries by
    source (first order total), and every customer of the sales software whose first ever order is in the month."""
    rows = conn.execute(text("""SELECT source, count(*) AS customers, coalesce(sum(first_order_minor), 0) AS first_orders_minor
      FROM inquiries WHERE counted_new
        AND (first_order_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date >= :start
        AND (first_order_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date < :end
      GROUP BY source ORDER BY count(*) DESC, source"""), {"start": month_start, "end": month_end}).mappings().all()
    all_new = conn.scalar(text(f"""SELECT count(*) FROM (SELECT o.customer_id FROM biz_orders o
        WHERE o.customer_id IS NOT NULL AND {_live("o")} AND {_not_cancelled("o.status")}
        GROUP BY o.customer_id
        HAVING (min(o.ordered_at) AT TIME ZONE 'Asia/Ho_Chi_Minh')::date >= :start
          AND (min(o.ordered_at) AT TIME ZONE 'Asia/Ho_Chi_Minh')::date < :end) first_orders"""),
      {"start": month_start, "end": month_end, "cancelled": list(biz_metrics.CANCELLED)})
    by_source = [{"source": r["source"], "customers": int(r["customers"]), "first_orders_minor": int(r["first_orders_minor"])}
                 for r in rows]
    returning = conn.scalar(text("""SELECT count(*) FROM inquiries WHERE matched_at IS NOT NULL AND NOT customer_was_new
        AND (first_order_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date >= :start
        AND (first_order_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date < :end"""), {"start": month_start, "end": month_end})
    repeated = conn.scalar(text("""SELECT count(*) FROM inquiries WHERE customer_was_new AND NOT counted_new
        AND (first_order_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date >= :start
        AND (first_order_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date < :end"""), {"start": month_start, "end": month_end})
    return {"by_source": by_source, "repeat_inquiries": int(repeated), "via_inquiries": sum(s["customers"] for s in by_source),
            "via_inquiries_minor": sum(s["first_orders_minor"] for s in by_source),
            "returning_via_inquiries": int(returning), "all_new_customers": int(all_new or 0)}


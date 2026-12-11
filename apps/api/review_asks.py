"""Ask customers for a review and a referral after an order, as cases (ONE-101, DATA-CONTRACT §81; lộ trình việc 4).

Every pass the worker looks at orders placed WAIT_DAYS..LOOK_BACK_DAYS ago (live, not cancelled, with a customer)
and opens a few cases "Xin đánh giá + giới thiệu" (at most PER_DAY a Vietnam day, MAX_OPEN open). A customer is
asked at most once per COOL_DOWN_DAYS, whatever the number of orders. First orders come first (a new customer is the
most willing), then the largest orders. When the customer came through an inquiry (§79), the case shows that phone
to the assignee; otherwise the assignee looks the customer up by code in the sales software.

The assignee records the result once:
  asked -> left a review (yes/no) and, optionally, a referral: a person to contact, which becomes an inquiry (§78,
           source "referral") in the five-minute funnel, matched with its first order like any other
  declined / unreachable -> closed with a note
ONE sends nothing: the person asks the customer, by phone, Zalo or in person, with the review link of the settings.
"""
from datetime import datetime, timedelta
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

import audit
import biz_metrics
import cases
import inquiries
import one_leads
import processes
import sales_agent
from processes import DONE, CheckResult, Process, Step
from sqlalchemy import text

PROCESS_KEY = "review_ask"
SUBJECT = "review_ask"
OUTCOMES = ("referred", "reviewed", "asked", "declined", "unreachable", "not_needed")
STAFF_RESULTS = ("asked", "declined", "unreachable")
WAIT_DAYS = 2  # the goods have arrived and been used a little
LOOK_BACK_DAYS = 14  # older orders are too late to ask about
COOL_DOWN_DAYS = 180  # one customer is asked at most twice a year
PER_DAY = 10
MAX_OPEN = 20
MAX_LIST = 500
VN = ZoneInfo("Asia/Ho_Chi_Minh")
# Review links staff may send: Google Maps / Business Profile short links only (no tracking or other sites).
REVIEW_HOSTS = ("g.page", "maps.app.goo.gl", "search.google.com", "www.google.com", "google.com", "g.co")


class Invalid(ValueError):
    pass


def follow_result(conn, row):
    a = conn.execute(text("""SELECT result, reviewed, referral_inquiry_id FROM review_asks
      WHERE id = CAST(:id AS uuid)"""), {"id": row["subject_ref"]}).mappings().first()
    if a is None:
        return CheckResult(DONE, "Không còn lượt hỏi này.", "not_needed")
    if a["result"] == "pending":
        return None
    return CheckResult(DONE, "Đã ghi kết quả.", outcome(a))


def outcome(a):
    if a["result"] != "asked":
        return a["result"]
    return "referred" if a["referral_inquiry_id"] else "reviewed" if a["reviewed"] else "asked"


REVIEW_ASK = processes.register(Process(
    key=PROCESS_KEY, version=1, title="Xin đánh giá + giới thiệu", outcomes=OUTCOMES,
    steps=(
        Step("ask", "Hỏi khách hài lòng không, xin đánh giá và người giới thiệu", "sales", "person",
             timedelta(days=3), (DONE,), check=follow_result, check_every=timedelta(hours=1), form="review_ask"),
    ),
))


def clean_url(value):
    """'' or an https Google Maps/Business review link without user info, port or fragment; Invalid otherwise."""
    value = (value or "").strip()
    if not value:
        return ""
    if len(value) > 300 or any(ch.isspace() for ch in value):
        raise Invalid("review_url")
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise Invalid("review_url") from None
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or parts.username or parts.password or port is not None or parts.fragment \
            or host not in REVIEW_HOSTS:
        raise Invalid("review_url")
    if host in ("www.google.com", "google.com") and not parts.path.startswith("/maps"):
        raise Invalid("review_url")
    # Review #226 L2: no path tricks, and search.google.com only for its review form.
    if ".." in parts.path or "%2e" in value.lower() or "%2f" in value.lower() or "\\" in value:
        raise Invalid("review_url")
    if host == "search.google.com" and not parts.path.startswith("/local/writereview"):
        raise Invalid("review_url")
    return value


def review_url(conn):
    return conn.scalar(text("SELECT review_url FROM review_settings")) or ""


def set_review_url(conn, org, user, url):
    url = clean_url(url)
    conn.execute(text("""INSERT INTO review_settings(organization_id, review_url, updated_by) VALUES (:org, :url, :u)
      ON CONFLICT (organization_id) DO UPDATE SET review_url = EXCLUDED.review_url, updated_by = EXCLUDED.updated_by,
        updated_at = now(), version = review_settings.version + 1"""), {"org": org, "url": url, "u": user})
    audit.record(conn, org, "review.settings", actor_id=user, target_type="organization", target_id=org,
                 metadata={"has_url": bool(url)})
    return url


def _live(t):
    return biz_metrics._LIVE.format(t=t)


def _not_cancelled(col):
    return f"NOT {biz_metrics._CANCELLED_SQL.format(col=col)}"


def open_due(conn, org, now=None):
    """Open today's cases: up to PER_DAY a day and MAX_OPEN open; first orders first, then the largest."""
    now = now or conn.scalar(text("SELECT clock_timestamp()"))
    day_start = datetime.combine(now.astimezone(VN).date(), datetime.min.time(), tzinfo=VN)
    opened_today = conn.scalar(text("SELECT count(*) FROM cases WHERE process_key=:p AND created_at >= :since"),
                               {"p": PROCESS_KEY, "since": day_start})
    open_now = conn.scalar(text("SELECT count(*) FROM cases WHERE process_key=:p AND status='open'"), {"p": PROCESS_KEY})
    room = min(PER_DAY - opened_today, MAX_OPEN - open_now)
    if room <= 0:
        return 0
    params = {"cancelled": list(biz_metrics.CANCELLED), "from": now - timedelta(days=LOOK_BACK_DAYS),
              "to": now - timedelta(days=WAIT_DAYS), "cool": now - timedelta(days=COOL_DOWN_DAYS), "limit": room}
    # One order per customer (their latest in the window); skip customers asked within the cool-down.
    rows = conn.execute(text(f"""SELECT * FROM (
        SELECT DISTINCT ON (o.customer_id) o.id, o.customer_id, o.ordered_at, o.total_minor, c.code, c.display_name,
          NOT EXISTS (SELECT 1 FROM biz_orders p WHERE p.customer_id = o.customer_id AND p.ordered_at < o.ordered_at
            AND {_live("p")} AND {_not_cancelled("p.status")}) AS first_order
        FROM biz_orders o JOIN biz_customers c ON c.id = o.customer_id AND {_live("c")}
        WHERE o.ordered_at >= :from AND o.ordered_at < :to AND {_live("o")} AND {_not_cancelled("o.status")}
          AND NOT EXISTS (SELECT 1 FROM review_asks r WHERE r.customer_id = o.customer_id AND r.created_at >= :cool)
          AND NOT EXISTS (SELECT 1 FROM review_asks r WHERE r.order_id = o.id)
        ORDER BY o.customer_id, o.ordered_at DESC, o.id) pick
      ORDER BY first_order DESC, total_minor DESC NULLS LAST, ordered_at DESC, id LIMIT :limit"""), params).mappings().all()
    opened = 0
    for r in rows:
        inquiry = conn.scalar(text("""SELECT id FROM inquiries WHERE customer_id = :c AND phone IS NOT NULL
          ORDER BY received_at DESC LIMIT 1"""), {"c": r["customer_id"]})
        name = one_leads.mask(sales_agent._display(r["display_name"], 300), 300)[0]
        ask_id = uuid4()
        conn.execute(text("""INSERT INTO review_asks(id, organization_id, customer_id, customer_code, customer_name,
            order_id, order_at, order_minor, first_order, inquiry_id) VALUES (:id, :org, :c, :code, :name, :o, :at,
            :total, :first, :inq)"""),
                     {"id": ask_id, "org": org, "c": r["customer_id"], "code": (r["code"] or "")[:100], "name": name,
                      "o": r["id"], "at": r["ordered_at"], "total": max(int(r["total_minor"] or 0), 0),
                      "first": r["first_order"], "inq": inquiry})
        who = cases.suggest_assignee(conn, org, "sales") or inquiries._owner(conn, org)
        cases.open_case(conn, org, REVIEW_ASK, title=f"Xin đánh giá: {name or r['code'] or 'khách'}"[:200],
                        assignee_type="user" if who else None, assignee_id=who,
                        subject_type=SUBJECT, subject_ref=str(ask_id))
        opened += 1
    return opened


def due_organizations(engine):
    """Organizations with an orders source (only they have orders to ask about)."""
    with engine.connect() as conn:
        return conn.execute(text("SELECT organization_id FROM source_organizations('orders')")).scalars().all()


def assigned_to(conn, ask_id, user_id):
    return bool(conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM cases WHERE process_key=:p AND subject_type=:s
        AND subject_ref=:r AND status='open' AND assignee_type='user' AND assignee_id=:u)"""),
        {"p": PROCESS_KEY, "s": SUBJECT, "r": str(ask_id), "u": user_id}))


def record(conn, org, ask_id, result, user, *, reviewed=False, note="", referral=None):
    """The assignee's (or an admin's) result, once. `referral` = {name, phone, tax_code, need} makes an inquiry.
    Returns the referral inquiry id or None."""
    if result not in STAFF_RESULTS:
        raise Invalid("result")
    a = conn.execute(text("SELECT * FROM review_asks WHERE id=:id FOR UPDATE"), {"id": ask_id}).mappings().first()
    if a is None:
        raise Invalid("not_found")
    if a["result"] != "pending":
        raise Invalid("final")
    note = one_leads.mask(note, 300)[0]
    if result != "asked" and (reviewed or referral):
        raise Invalid("result")
    if result != "asked" and not note:
        raise Invalid("note")
    referral_id = None
    if referral:
        name = one_leads.mask(referral.get("name"), 200)[0]
        try:
            phone = inquiries.phone(referral.get("phone"))
            tax = inquiries.tax_code(referral.get("tax_code"))
        except inquiries.Invalid as error:
            raise Invalid(str(error)) from None
        if not name:
            raise Invalid("referral_name")
        if phone is None and tax is None:
            raise Invalid("referral_contact")
        detail = f"Giới thiệu bởi khách {a['customer_code'] or a['customer_name']}"[:100]
        referral_id, _case, _at = inquiries.create(conn, org, user, name=name, phone=phone, tax_code=tax,
                                                   source="referral", source_detail=detail,
                                                   need=one_leads.mask(referral.get("need"), 1000)[0])
        audit.record(conn, org, "inquiry.create", actor_id=user, target_type="inquiry", target_id=referral_id,
                     metadata={"source": "referral", "has_phone": phone is not None, "has_tax_code": tax is not None,
                               "from": "review_ask"})
    conn.execute(text("""UPDATE review_asks SET result=:r, reviewed=:rev, result_note=:note, result_at=clock_timestamp(),
        referral_inquiry_id=:ref, updated_by=:u, updated_at=now(), version=version+1 WHERE id=:id"""),
                 {"r": result, "rev": bool(reviewed), "note": note, "ref": referral_id, "u": user, "id": ask_id})
    row = conn.execute(text("""SELECT * FROM cases WHERE process_key=:p AND subject_type=:s AND subject_ref=:r
      AND status='open' FOR UPDATE"""), {"p": PROCESS_KEY, "s": SUBJECT, "r": str(ask_id)}).mappings().first()
    done = {"result": result, "reviewed": bool(reviewed), "referral_inquiry_id": referral_id}
    if row is not None:
        cases.advance(conn, org, row, DONE, actor_type="user", actor_id=user, note=note, outcome_code=outcome(done))
    audit.record(conn, org, "review_ask.result", actor_id=user, target_type="review_ask", target_id=ask_id,
                 metadata={"result": result, "reviewed": bool(reviewed), "referral": referral_id is not None})
    return referral_id


def summary(conn, days=90):
    """Counts over the last `days`: asked, reviews, referrals, and referral inquiries that became new customers."""
    since = datetime.now(VN) - timedelta(days=days)
    r = conn.execute(text("""SELECT count(*) AS opened,
        count(*) FILTER (WHERE result = 'asked') AS asked,
        count(*) FILTER (WHERE reviewed) AS reviewed,
        count(*) FILTER (WHERE referral_inquiry_id IS NOT NULL) AS referrals,
        count(*) FILTER (WHERE result IN ('declined', 'unreachable')) AS not_asked,
        count(*) FILTER (WHERE result = 'pending') AS pending
      FROM review_asks WHERE created_at >= :since"""), {"since": since}).mappings().one()
    won = conn.scalar(text("""SELECT count(*) FROM review_asks a JOIN inquiries i ON i.id = a.referral_inquiry_id
      WHERE a.created_at >= :since AND i.counted_new"""), {"since": since})
    return {k: int(v) for k, v in r.items()} | {"referral_new_customers": int(won or 0), "days": days}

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

ONE-164 (Founder 16/12/2026, ZNS template "Hỏi thăm sau sửa chữa và mời đánh giá" approved by Zalo): after a repair
(a completed service ticket, not periodic ink delivery) ONE also opens a review ask with channel `zns`, at most
ZNS_PER_DAY a day and one per customer per ZNS_COOL_DOWN_DAYS (any review ask counts). It opens no case: the sales app
(scope messages.send, the one tied to the customer source) takes it, the owner approves the round in the app, the app
sends one ZNS and reports once: sent -> asked; no_phone / blocked / failed -> unreachable; dropped -> not_needed.
The owner's switch `zns_followup` ("Tin gửi đi") pauses the hand-out. Asks not handed out within HAND_DAYS, or handed
out and not reported within REPORT_DAYS, close as not_needed.
ONE-239 (ADR-0010): the sales app picks these customers itself again, so the worker opens no new one; open_followups
stays for the asks a later plan may propose, and what was handed out still reports or runs out.
"""
from datetime import datetime, timedelta
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

import app_outbox
import audit
import biz_metrics
import cases
import inquiries
import one_leads
import processes
import sales_agent
import send_switches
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
# ONE-197 (A3): a review ask nobody made within STALE_DAYS closes by itself (not_needed), so stale asks neither wait
# for the owner nor fill MAX_OPEN. One whose AI message sits with the sending app is left alone.
STALE_DAYS = 5
MAX_LIST = 500
VN = ZoneInfo("Asia/Ho_Chi_Minh")
# ONE-164: ZNS follow-up after a repair.
ZNS_KIND = "zns_followup"
ZNS_WAIT_DAYS, ZNS_LOOK_DAYS = 2, 7  # completed 2..7 days ago (as the app's own follow-up did)
ZNS_COOL_DOWN_DAYS = 90
ZNS_PER_DAY = 30
HAND_DAYS = 5
REPORT_DAYS = 7
ZNS_TAKE = 50
PERIODIC_KINDS = ("MUC_DINH_KY",)  # periodic ink delivery: nothing was repaired
ZNS_RESULTS = {"sent": "asked", "no_phone": "unreachable", "blocked": "unreachable", "failed": "unreachable",
               "dropped": "not_needed"}
ZNS_NOTES = {"sent": "Đã gửi ZNS hỏi thăm + mời đánh giá", "no_phone": "Khách không có số di động dùng Zalo",
             "blocked": "Khách không nhận tin (đã chặn / ngừng nhận)", "failed": "Zalo không gửi được",
             "dropped": "Chủ bỏ khỏi đợt gửi"}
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
    expire_stale(conn, org, now)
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
          AND {biz_metrics.CONTACTABLE.format(t="c")}
        WHERE o.ordered_at >= :from AND o.ordered_at < :to AND {_live("o")} AND {_not_cancelled("o.status")}
          AND NOT EXISTS (SELECT 1 FROM review_asks r WHERE r.customer_id = o.customer_id AND r.created_at >= :cool)
          AND NOT EXISTS (SELECT 1 FROM review_asks r WHERE r.order_id = o.id)
        ORDER BY o.customer_id, o.ordered_at DESC, o.id) pick
      ORDER BY first_order DESC, total_minor DESC NULLS LAST, ordered_at DESC, id LIMIT :limit"""), params).mappings().all()
    import agent_staff  # imported late: agent_staff imports this module lazily too
    ai_sales = "sales" in agent_staff.enabled(conn)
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
        # ONE-197: with "AI làm thay" on for sales and no staff, the case stays unassigned so the agent writes it.
        who = cases.suggest_assignee(conn, org, "sales") or (None if ai_sales else inquiries._owner(conn, org))
        cases.open_case(conn, org, REVIEW_ASK, title=f"Xin đánh giá: {name or r['code'] or 'khách'}"[:200],
                        assignee_type="user" if who else None, assignee_id=who,
                        subject_type=SUBJECT, subject_ref=str(ask_id))
        opened += 1
    return opened


def expire_stale(conn, org, now=None):
    """ONE-197: open review asks older than STALE_DAYS close as not_needed (the customer was not asked in time).
    Also runs while the process is switched off (ONE-231)."""
    now = now or conn.scalar(text("SELECT clock_timestamp()"))
    rows = conn.execute(text("""SELECT c.*, a.id AS ask_id FROM cases c
      JOIN review_asks a ON a.id = CAST(c.subject_ref AS uuid) AND a.result = 'pending'
      WHERE c.process_key = :p AND c.subject_type = :s AND c.status = 'open' AND c.created_at < :before
        AND NOT EXISTS (SELECT 1 FROM app_outbox o WHERE o.case_id = c.id AND o.status IN ('queued', 'claimed'))
      ORDER BY c.created_at, c.id LIMIT :n FOR UPDATE OF c, a SKIP LOCKED"""),
                        {"p": PROCESS_KEY, "s": SUBJECT, "before": now - timedelta(days=STALE_DAYS),
                         "n": MAX_LIST}).mappings().all()
    note = f"Quá {STALE_DAYS} ngày chưa hỏi được khách, ONE tự đóng"
    for row in rows:
        conn.execute(text("""UPDATE review_asks SET result='not_needed', result_note=:note, result_at=:now,
            updated_at=now(), version=version+1 WHERE id=:id"""), {"note": note, "now": now, "id": row["ask_id"]})
        conn.execute(text("""UPDATE case_drafts SET status='stale', decided_at=now() WHERE case_id=:c
          AND status='pending'"""), {"c": row["id"]})
        cases.advance(conn, org, row, DONE, actor_type="system", note=note, outcome_code="not_needed", now=now)
    if rows:
        audit.record(conn, org, "review_ask.expire", actor_type="system", target_type="organization", target_id=org,
                     metadata={"count": len(rows)})
    return len(rows)


def due_organizations(engine):
    """Organizations with an orders or a service tickets source (only they have something to ask about)."""
    with engine.connect() as conn:
        return conn.execute(text("""SELECT organization_id FROM source_organizations('orders')
          UNION SELECT organization_id FROM source_organizations('service_tickets')""")).scalars().all()


def _day_start(now):
    return datetime.combine(now.astimezone(VN).date(), datetime.min.time(), tzinfo=VN)


def open_followups(conn, org, now=None):
    """ONE-164: open today's ZNS review asks after repairs. Only when an app may send (scope messages.send, tied to a
    customer source) and only for customers of that source. Latest repair per customer, oldest first."""
    now = now or conn.scalar(text("SELECT clock_timestamp()"))
    expire_followups(conn, org, now)
    try:
        app = app_outbox.sending_app(conn)
    except app_outbox.OutboxError:
        return 0
    if app is None or app["customer_source_id"] is None:
        return 0
    opened_today = conn.scalar(text("""SELECT count(*) FROM review_asks WHERE channel='zns' AND created_at >= :since"""),
                               {"since": _day_start(now)})
    room = ZNS_PER_DAY - opened_today
    if room <= 0:
        return 0
    rows = conn.execute(text(f"""SELECT * FROM (
        SELECT DISTINCT ON (t.customer_id) t.id, t.external_id, t.customer_id, t.completed_at,
          coalesce(t.total_minor, 0) AS total_minor, c.code, c.display_name
        FROM biz_service_tickets t JOIN biz_customers c ON c.id = t.customer_id AND {_live("c")}
          AND c.source_id = :src
        WHERE t.status = 'completed' AND t.completed_at >= :from AND t.completed_at < :to AND {_live("t")}
          AND (t.kind IS NULL OR t.kind <> ALL(:periodic))
          AND NOT EXISTS (SELECT 1 FROM review_asks r WHERE r.customer_id = t.customer_id AND r.created_at >= :cool)
          AND NOT EXISTS (SELECT 1 FROM review_asks r WHERE r.service_ticket_id = t.id)
        ORDER BY t.customer_id, t.completed_at DESC, t.id) pick
      ORDER BY completed_at, id LIMIT :limit"""),
                        {"src": app["customer_source_id"], "from": now - timedelta(days=ZNS_LOOK_DAYS),
                         "to": now - timedelta(days=ZNS_WAIT_DAYS), "periodic": list(PERIODIC_KINDS),
                         "cool": now - timedelta(days=ZNS_COOL_DOWN_DAYS), "limit": room}).mappings().all()
    for r in rows:
        ask_id = uuid4()
        name = one_leads.mask(sales_agent._display(r["display_name"], 300), 300)[0]
        conn.execute(text("""INSERT INTO review_asks(id, organization_id, customer_id, customer_code, customer_name,
            order_id, order_at, order_minor, first_order, service_ticket_id, ticket_external_id, channel)
          VALUES (:id, :org, :c, :code, :name, NULL, :at, :total, false, :t, :ext, 'zns')"""),
                     {"id": ask_id, "org": org, "c": r["customer_id"], "code": (r["code"] or "")[:100], "name": name,
                      "at": r["completed_at"], "total": max(int(r["total_minor"]), 0), "t": r["id"],
                      "ext": r["external_id"][:200]})
        audit.record(conn, org, "review_ask.zns_open", actor_type="system", target_type="review_ask",
                     target_id=ask_id, metadata={})
    return len(rows)


def expire_followups(conn, org, now=None):
    """ZNS asks no app took within HAND_DAYS, or took and never reported within REPORT_DAYS, close as not_needed."""
    now = now or conn.scalar(text("SELECT clock_timestamp()"))
    n = conn.execute(text("""UPDATE review_asks SET result='not_needed', result_at=:now, updated_at=now(),
        version=version+1,
        result_note=CASE WHEN handed_at IS NULL THEN 'App chưa nhận để gửi' ELSE 'App không báo kết quả gửi' END
      WHERE channel='zns' AND result='pending'
        AND ((handed_at IS NULL AND created_at < :hand) OR (handed_at IS NOT NULL AND handed_at < :report))"""),
                     {"now": now, "hand": now - timedelta(days=HAND_DAYS),
                      "report": now - timedelta(days=REPORT_DAYS)}).rowcount
    if n:
        audit.record(conn, org, "review_ask.zns_expire", actor_type="system", target_type="organization",
                     target_id=org, metadata={"count": n})
    return n


def take_followups(conn, app_id, now=None):
    """ZNS asks for the app to send (each handed out once). None while the owner pauses `zns_followup`; [] when there is
    nothing. Items: id, customer_code, ticket_external_id, completed_at."""
    now = now or conn.scalar(text("SELECT clock_timestamp()"))
    if not send_switches.effective(conn).get(ZNS_KIND, False):
        return None
    app = conn.execute(text("""SELECT id, customer_source_id FROM connected_apps WHERE id=:id AND status='active'
      AND 'messages.send' = ANY(scopes)"""), {"id": app_id}).mappings().first()
    if app is None or app["customer_source_id"] is None:
        return []
    rows = conn.execute(text(f"""SELECT r.id, c.external_id AS customer_code, r.ticket_external_id, r.order_at
      FROM review_asks r JOIN biz_customers c ON c.id = r.customer_id AND c.source_id = :src AND {_live("c")}
      WHERE r.channel='zns' AND r.result='pending' AND r.handed_at IS NULL
      ORDER BY r.created_at, r.id LIMIT :n FOR UPDATE OF r SKIP LOCKED"""),
                        {"src": app["customer_source_id"], "n": ZNS_TAKE}).mappings().all()
    out = []
    for r in rows:
        conn.execute(text("""UPDATE review_asks SET handed_at=:now, handed_app_id=:app, updated_at=now(),
        version=version+1 WHERE id=:id"""),
                     {"now": now, "app": app_id, "id": r["id"]})
        out.append({"id": str(r["id"]), "customer_code": r["customer_code"],
                    "ticket_external_id": r["ticket_external_id"], "completed_at": r["order_at"].isoformat()})
    return out


def report_followup(conn, org, app_id, ask_id, result):
    """The app's result for an ask it took, once. Returns the review ask result."""
    if result not in ZNS_RESULTS:
        raise Invalid("result")
    a = conn.execute(text("""SELECT * FROM review_asks WHERE id=:id AND channel='zns' AND handed_app_id=:app
      FOR UPDATE"""), {"id": ask_id, "app": app_id}).mappings().first()
    if a is None:
        raise Invalid("not_found")
    final = ZNS_RESULTS[result]
    if a["result"] != "pending":
        if a["result"] == final:
            return final  # the same report again
        raise Invalid("final")
    conn.execute(text("""UPDATE review_asks SET result=:r, result_note=:note, result_at=clock_timestamp(),
        updated_at=now(), version=version+1 WHERE id=:id"""), {"r": final, "note": ZNS_NOTES[result], "id": ask_id})
    audit.record(conn, org, "review_ask.zns_result", actor_type="system", target_type="review_ask", target_id=ask_id,
                 metadata={"result": result, "app_id": str(app_id)})
    return final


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

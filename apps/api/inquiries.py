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
import unicodedata
from datetime import datetime, time, timedelta
from statistics import median
from zoneinfo import ZoneInfo

import cases
import one_leads
import processes
from processes import DONE, CheckResult, Process, Step
from sqlalchemy import text

PROCESS_KEY = "inquiry"
SUBJECT = "inquiry"
SOURCES = ("phone_call", "zalo", "facebook", "website", "google_maps", "google_ads", "walk_in", "referral",
           "field_visit", "other")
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
PHONE = re.compile(r"^0[0-9]{9,10}$")
TAX_CODE = re.compile(r"^[0-9]{10}(-[0-9]{3})?$")
MINUTE = timedelta(minutes=1)


class Invalid(ValueError):
    pass


def phone(value):
    """0XXXXXXXXX(X) from what a person typed (+84/84 prefix, spaces, dots, dashes); None when empty."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str):
        raise Invalid("phone")
    digits = re.sub(r"[\s.\-()]", "", unicodedata.normalize("NFKC", value))
    if digits.startswith("+84"):
        digits = "0" + digits[3:]
    elif digits.startswith("84") and len(digits) in (11, 12):
        digits = "0" + digits[2:]
    if not PHONE.fullmatch(digits):
        raise Invalid("phone")
    return digits


def tax_code(value):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str):
        raise Invalid("tax_code")
    code = re.sub(r"\s", "", unicodedata.normalize("NFKC", value))
    if not TAX_CODE.fullmatch(code):
        raise Invalid("tax_code")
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


def follow_stage(conn, row):
    inquiry = conn.execute(text("SELECT stage FROM inquiries WHERE id = CAST(:id AS uuid)"),
                           {"id": row["subject_ref"]}).mappings().first()
    if inquiry is None:
        return CheckResult(DONE, "Không còn khách hỏi này.", "not_needed")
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
             grace=REPLY_GRACE),
        Step("follow", "Báo giá, hẹn và chốt đơn", "sales", "person", timedelta(days=2), (DONE,),
             check=follow_stage, check_every=timedelta(hours=1), form="inquiry"),
    ),
))


def _owner(conn, org):
    return conn.scalar(text("""SELECT user_id FROM memberships WHERE organization_id=:org AND role='owner'
      AND status='active' AND deleted_at IS NULL ORDER BY created_at, user_id LIMIT 1"""), {"org": org})


def open_case(conn, org, inquiry_id, name, received_at, created_by):
    """The answering case of a new inquiry, given to the least loaded sales staff (else the owner), due
    REPLY_MINUTES of working time after it arrived. Returns the case id."""
    who = cases.suggest_assignee(conn, org, "sales") or _owner(conn, org)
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
                      outcome_code=result.outcome_code)


def assigned_to(conn, inquiry_id, user_id):
    """True when the inquiry's open case (or one closed in the last 7 days) is assigned to `user_id`."""
    return bool(conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM cases WHERE process_key=:p AND subject_type=:s
        AND subject_ref=:r AND assignee_type='user' AND assignee_id=:u
        AND (status='open' OR closed_at >= now() - interval '7 days'))"""),
        {"p": PROCESS_KEY, "s": SUBJECT, "r": str(inquiry_id), "u": user_id}))


def summary(conn, days=SUMMARY_DAYS):
    """Per source over the last `days`: received, answered, answered on time, median minutes to the first answer,
    won, lost (code-computed; working hours as in reply_due)."""
    rows = conn.execute(text("""SELECT source, stage, received_at, first_reply_at FROM inquiries
      WHERE received_at >= now() - make_interval(days => :days) ORDER BY received_at DESC LIMIT :limit"""),
      {"days": days, "limit": SUMMARY_ROWS}).mappings().all()
    by = {}
    for r in rows:
        s = by.setdefault(r["source"], {"source": r["source"], "received": 0, "replied": 0, "on_time": 0, "won": 0,
                                        "lost": 0, "_minutes": []})
        s["received"] += 1
        s["won"] += r["stage"] == "won"
        s["lost"] += r["stage"] == "lost"
        if r["first_reply_at"] is not None:
            s["replied"] += 1
            s["on_time"] += r["first_reply_at"] <= reply_due(r["received_at"])
            start = _opening(r["received_at"])
            s["_minutes"].append(max(0.0, (r["first_reply_at"] - start).total_seconds() / 60))
    out = []
    for s in sorted(by.values(), key=lambda x: (-x["received"], x["source"])):
        minutes = s.pop("_minutes")
        s["median_reply_minutes"] = round(median(minutes), 1) if minutes else None
        s["on_time_percent"] = round(s["on_time"] * 100 / s["received"]) if s["received"] else None
        out.append(s)
    total = {k: sum(s[k] for s in out) for k in ("received", "replied", "on_time", "won", "lost")}
    total["on_time_percent"] = round(total["on_time"] * 100 / total["received"]) if total["received"] else None
    return {"days": days, "sources": out, "total": total, "truncated": len(rows) >= SUMMARY_ROWS}

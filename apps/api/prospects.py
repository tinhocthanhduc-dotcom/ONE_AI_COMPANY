"""Businesses around the shop to call or visit, as cases (ONE-100, DATA-CONTRACT §80; lộ trình việc 3).

The owner pastes a list (newly registered companies, a Google Maps list, a directory). Every morning the worker
opens a few cases "Gọi/ghé doanh nghiệp" (at most PER_DAY a day, MAX_OPEN open), grouped by district so one person
can visit neighbours in one round, newest registrations first. A business already in the sales software (same phone
or tax code hash, §79) is marked "customer" and skipped. The assignee records the result:

  interested -> an inquiry (§78) in the five-minute funnel, already answered by this person, who keeps it
  not_interested / unreachable -> closed with the reason

Nothing here calls anyone, sends anything or reads a web page: the list comes from the owner.
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import audit
import biz_metrics
import cases
import inquiries
import match_keys
import one_leads
import processes
from processes import DONE, CheckResult, Process, Step
from sqlalchemy import text

PROCESS_KEY = "prospect"
SUBJECT = "prospect"
LIST_KINDS = ("new_business", "google_maps", "other")
OUTCOMES = ("interested", "not_interested", "unreachable", "customer", "not_needed")
STAFF_RESULTS = ("interested", "not_interested", "unreachable")
INQUIRY_SOURCE = {"new_business": "new_business", "google_maps": "google_maps", "other": "field_visit"}
PER_DAY = 10  # new cases a day per organization (one person's calls and visits)
MAX_OPEN = 20
MAX_IMPORT = 500
MAX_LIST = 500
VN = ZoneInfo("Asia/Ho_Chi_Minh")


class Invalid(ValueError):
    pass


def follow_status(conn, row):
    p = conn.execute(text("SELECT status FROM prospects WHERE id = CAST(:id AS uuid)"),
                     {"id": row["subject_ref"]}).mappings().first()
    if p is None:
        return CheckResult(DONE, "Không còn doanh nghiệp này.", "not_needed")
    if p["status"] in ("interested", "not_interested", "unreachable", "customer"):
        return CheckResult(DONE, "Đã ghi kết quả.", p["status"])
    return None


PROSPECT = processes.register(Process(
    key=PROCESS_KEY, version=1, title="Gọi/ghé doanh nghiệp", outcomes=OUTCOMES,
    steps=(
        Step("contact", "Gọi hoặc ghé doanh nghiệp, ghi kết quả", "sales", "person", timedelta(days=2), (DONE,),
             check=follow_status, check_every=timedelta(hours=1), form="prospect"),
    ),
))


def clean_row(raw):
    """One pasted row -> values to insert, or Invalid(code)."""
    if not isinstance(raw, dict):
        raise Invalid("row")
    name = one_leads.mask(raw.get("name"), 200)[0]
    if not name:
        raise Invalid("name")
    try:
        phone = match_keys.phone(raw.get("phone"))
        tax = match_keys.tax_code(raw.get("tax_code"))
    except match_keys.Invalid as error:
        raise Invalid(str(error)) from None
    address = one_leads.mask(raw.get("address"), 300)[0]
    if phone is None and tax is None and not address:
        raise Invalid("contact")
    registered = raw.get("registered_on")
    if registered not in (None, ""):
        try:
            registered = datetime.strptime(str(registered), "%Y-%m-%d").date()
        except ValueError:
            raise Invalid("registered_on") from None
    else:
        registered = None
    return {"name": name, "phone": phone, "tax_code": tax, "address": address,
            "district": one_leads.clean(raw.get("district"), 100), "industry": one_leads.clean(raw.get("industry"), 100),
            "registered_on": registered}


def import_rows(conn, org, user, rows, list_kind, list_name):
    """Insert pasted rows; a phone or tax code already in the list is skipped. Returns counts."""
    if list_kind not in LIST_KINDS:
        raise Invalid("list_kind")
    counts = {"added": 0, "duplicate": 0, "invalid": 0}
    name = one_leads.clean(list_name, 100)
    for raw in rows[:MAX_IMPORT]:
        try:
            v = clean_row(raw)
        except Invalid:
            counts["invalid"] += 1
            continue
        added = conn.execute(text("""INSERT INTO prospects(id, organization_id, name, phone, tax_code, address, district,
            industry, list_kind, list_name, registered_on, created_by)
          VALUES (gen_random_uuid(), :org, :name, :phone, :tax_code, :address, :district, :industry, :kind, :list,
            :registered_on, :user) ON CONFLICT DO NOTHING RETURNING id"""),
                             v | {"org": org, "kind": list_kind, "list": name, "user": user}).scalar()
        counts["added" if added else "duplicate"] += 1
    audit.record(conn, org, "prospect.import", actor_id=user, target_type="organization", target_id=org,
                 metadata={"list_kind": list_kind} | counts)
    return counts


def _already_customer(conn, org, phone, tax):
    ph, th = match_keys.digest("phone", phone, org), match_keys.digest("tax", tax, org)
    if ph is None and th is None:
        return False
    return bool(conn.scalar(text(f"""SELECT EXISTS(SELECT 1 FROM biz_customers c
      WHERE (c.phone_hash = :ph OR c.tax_hash = :th) AND {biz_metrics._LIVE.format(t="c")})"""), {"ph": ph, "th": th}))


def open_due(conn, org, now=None):
    """Open today's "Gọi/ghé" cases: up to PER_DAY a day (Vietnam date) and MAX_OPEN open, by district then newest
    registration. Businesses already buying are marked "customer". Returns the number opened."""
    now = now or conn.scalar(text("SELECT clock_timestamp()"))
    day_start = datetime.combine(now.astimezone(VN).date(), datetime.min.time(), tzinfo=VN)
    opened_today = conn.scalar(text("""SELECT count(*) FROM cases WHERE process_key=:p AND created_at >= :since"""),
                               {"p": PROCESS_KEY, "since": day_start})
    open_now = conn.scalar(text("SELECT count(*) FROM cases WHERE process_key=:p AND status='open'"), {"p": PROCESS_KEY})
    # Review #224 L2: a business whose case was cancelled (or lost) goes back to the queue instead of staying
    # "contacting" with nobody on it.
    conn.execute(text("""UPDATE prospects p SET status='new', status_note='Việc trước đã hủy, xếp lại hàng chờ',
        updated_at=now(), version=version+1
      WHERE p.status = 'contacting' AND NOT EXISTS (SELECT 1 FROM cases k WHERE k.process_key=:p
        AND k.subject_type=:s AND k.subject_ref = p.id::text AND k.status = 'open')"""),
                 {"p": PROCESS_KEY, "s": SUBJECT})
    room = min(PER_DAY - opened_today, MAX_OPEN - open_now)
    if room <= 0:
        return 0
    # The district with the most waiting businesses first, so a round of visits stays in one area.
    rows = conn.execute(text("""SELECT p.id, p.name, p.phone, p.tax_code FROM prospects p
      JOIN (SELECT district, count(*) AS n FROM prospects WHERE status = 'new' GROUP BY district) d
        ON d.district = p.district
      WHERE p.status = 'new' ORDER BY d.n DESC, p.district, p.registered_on DESC NULLS LAST, p.created_at, p.id
      LIMIT :limit"""), {"limit": room * 3}).mappings().all()
    opened = 0
    for r in rows:
        if opened >= room:
            break
        if _already_customer(conn, org, r["phone"], r["tax_code"]):
            conn.execute(text("""UPDATE prospects SET status='customer', status_note='Đã là khách trong phần mềm bán hàng',
                updated_at=now(), version=version+1 WHERE id=:id"""), {"id": r["id"]})
            continue
        who = cases.suggest_assignee(conn, org, "sales") or inquiries._owner(conn, org)
        _case, created = cases.open_case(conn, org, PROSPECT, title=f"Gọi/ghé: {r['name']}"[:200],
                                         assignee_type="user" if who else None, assignee_id=who,
                                         subject_type=SUBJECT, subject_ref=str(r["id"]))
        if created:
            conn.execute(text("""UPDATE prospects SET status='contacting', updated_at=now(), version=version+1
              WHERE id=:id"""), {"id": r["id"]})
            opened += 1
    return opened


def due_organizations(engine):
    with engine.connect() as conn:
        return conn.execute(text("SELECT organization_id FROM prospect_due_organizations()")).scalars().all()


def assigned_to(conn, prospect_id, user_id):
    return bool(conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM cases WHERE process_key=:p AND subject_type=:s
        AND subject_ref=:r AND status='open' AND assignee_type='user' AND assignee_id=:u)"""),
        {"p": PROCESS_KEY, "s": SUBJECT, "r": str(prospect_id), "u": user_id}))


def record(conn, org, prospect_id, result, user, note=""):
    """The assignee's (or an admin's) result. "interested" creates an answered inquiry kept by `user`."""
    if result not in STAFF_RESULTS:
        raise Invalid("result")
    p = conn.execute(text("SELECT * FROM prospects WHERE id=:id FOR UPDATE"), {"id": prospect_id}).mappings().first()
    if p is None:
        raise Invalid("not_found")
    if p["status"] not in ("new", "contacting", "unreachable"):
        raise Invalid("final")
    note = one_leads.mask(note, 300)[0]
    if result != "interested" and not note:
        raise Invalid("note")
    inquiry_id = None
    if result == "interested":
        inquiry_id, _case, _at = inquiries.create(
            conn, org, user, name=p["name"], phone=p["phone"], tax_code=p["tax_code"],
            source=INQUIRY_SOURCE[p["list_kind"]], source_detail=p["list_name"], need=note, assignee=user)
        # This person is already talking to the business: the inquiry starts answered.
        conn.execute(text("""UPDATE inquiries SET stage='replied', first_reply_at=clock_timestamp(), updated_by=:u,
            updated_at=now(), version=version+1 WHERE id=:id"""), {"u": user, "id": inquiry_id})
        inquiries.sync_case(conn, org, inquiry_id)
        audit.record(conn, org, "inquiry.create", actor_id=user, target_type="inquiry", target_id=inquiry_id,
                     metadata={"source": INQUIRY_SOURCE[p["list_kind"]], "has_phone": p["phone"] is not None,
                               "has_tax_code": p["tax_code"] is not None, "from": "prospect"})
    conn.execute(text("""UPDATE prospects SET status=:s, status_note=:note, inquiry_id=:inq, updated_by=:u,
        updated_at=now(), version=version+1 WHERE id=:id"""),
                 {"s": result, "note": note, "inq": inquiry_id, "u": user, "id": prospect_id})
    row = conn.execute(text("""SELECT * FROM cases WHERE process_key=:p AND subject_type=:s AND subject_ref=:r
      AND status='open' FOR UPDATE"""), {"p": PROCESS_KEY, "s": SUBJECT, "r": str(prospect_id)}).mappings().first()
    if row is not None:
        cases.advance(conn, org, row, DONE, actor_type="user", actor_id=user, note=note, outcome_code=result)
    audit.record(conn, org, "prospect.result", actor_id=user, target_type="prospect", target_id=prospect_id,
                 metadata={"result": result, "inquiry": inquiry_id is not None})
    return inquiry_id

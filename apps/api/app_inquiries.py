"""ONE-127: new inquiries a department app sends from the channels it runs (DATA-CONTRACT §96, Founder 12/12/2026).

The marketing app runs channels ONE does not read itself (comments under the Facebook Page's posts, later Zalo OA or
marketplace chats). Each person who asks there becomes an inquiry here, so the five-minute answering case opens for
the least loaded sales person and the KPI counts every channel. Nobody types it twice.

POST /ext/v1/inquiries (key with scope inquiries.write) carries the app's recent items, sent again on every pass:

- an item never seen (by the app's own id) asked in the last LOOKBACK becomes an inquiry: no name, phone or tax code
  (staff fill them in later, POST /org/inquiries/{id}/contact), the masked text of what was asked, the campaign code
  the person used, the time the person asked. The five minutes count from the moment ONE received it (the app reads
  its channel every few minutes). At most MAX_PER_HOUR per app per hour; the rest is skipped and comes again with the
  app's next pass;
- an item already seen with `replied_at` (the app's channel answered it) moves a "new" inquiry to "replied";
- source "website" never creates an inquiry: the site's forms reach ONE directly (ONE-118), so it would be counted
  twice. ONE-242: the sales app reads the same feed and answers those customers itself; an item it sends (by the
  feed's id) is tied to the inquiry ONE already read, its `replied_at` moves that inquiry, and the answer lists the
  ids ONE has under "website". web_form then stops opening a second answering case (see web_form.record).

The app's ids stay in app_inquiries; the inquiry keeps only "app:" and a hash of the app and its id.
"""
import hashlib
from datetime import timedelta

import audit
import inquiries
import one_leads
from sqlalchemy import text

LOOKBACK = timedelta(hours=48)
REPLY_DAYS = 7
FUTURE_SLACK = timedelta(minutes=5)
MAX_ITEMS = 100
MAX_PER_HOUR = 30
WEBSITE = "website"
CLAIM_DAYS = 30  # an app that took a website request this recently is the one answering them
SOURCES = ("phone_call", "zalo", "facebook", "google_maps", "google_ads", "referral", "other", "zalo_oa", "tiktok",
           "youtube")
NAMES = {"phone_call": "Khách gọi điện", "zalo": "Khách Zalo", "facebook": "Khách Facebook",
         "google_maps": "Khách Google Maps", "google_ads": "Khách quảng cáo Google", "referral": "Khách được giới thiệu",
         "other": "Khách hỏi từ app", "zalo_oa": "Khách Zalo OA", "tiktok": "Khách TikTok", "youtube": "Khách YouTube"}


class Invalid(ValueError):
    """Refused input; the message is a short, safe field name."""


def ref(app_id, ext_id):
    """The inquiry's ext_ref: a hash, so the app's own ids never sit in inquiries."""
    return "app:" + hashlib.sha256(f"{app_id}:{ext_id}".encode()).hexdigest()[:40]


def _created_by(conn, app_id):
    return conn.scalar(text("SELECT created_by FROM connected_apps WHERE id=:id"), {"id": app_id})


def _room(conn, app_id):
    used = conn.scalar(text("""SELECT count(*) FROM app_inquiries a JOIN inquiries i ON i.id = a.inquiry_id
      WHERE a.app_id=:app AND i.source <> 'website'
        AND a.created_at > clock_timestamp() - interval '1 hour'"""), {"app": app_id}) or 0
    return max(MAX_PER_HOUR - used, 0)


def website_claimed(conn):
    """True when an app of this organization answers the website's requests itself (ONE-242)."""
    return bool(conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM app_inquiries a JOIN inquiries i ON i.id = a.inquiry_id
      JOIN connected_apps p ON p.id = a.app_id AND p.status = 'active'
      WHERE i.source = 'website' AND a.created_at > now() - make_interval(days => :days))"""), {"days": CLAIM_DAYS}))


def _tie_website(conn, org, app_id, items, known):
    """Tie the app's website items to the inquiries ONE read from the same feed; adds them to `known`."""
    refs = {f"web:{i['id']}": i["id"] for i in items if i["source"] == WEBSITE and i["id"] not in known}
    if not refs:
        return
    for inquiry_id, ext_ref in conn.execute(text("""SELECT id, ext_ref FROM inquiries i WHERE source = 'website'
        AND ext_ref = ANY(:refs) AND NOT EXISTS (SELECT 1 FROM app_inquiries a WHERE a.inquiry_id = i.id)"""),
            {"refs": list(refs)}).all():
        conn.execute(text("""INSERT INTO app_inquiries(organization_id, app_id, ext_id, inquiry_id)
          VALUES (:org, :app, :ext, :inq)"""), {"org": org, "app": app_id, "ext": refs[ext_ref], "inq": inquiry_id})
        known[refs[ext_ref]] = inquiry_id


def _reply(conn, org, inquiry_id, replied_at, now):
    """Move a "new" inquiry to "replied" at the time the app's channel answered. True when it moved."""
    row = conn.execute(text("SELECT stage, received_at FROM inquiries WHERE id=:id FOR UPDATE"),
                       {"id": inquiry_id}).mappings().first()
    if row is None or row["stage"] != "new":
        return False
    answered = min(max(replied_at, row["received_at"]), now)
    conn.execute(text("""UPDATE inquiries SET stage='replied', stage_at=now(), first_reply_at=:at, updated_at=now(),
        version=version+1 WHERE id=:id AND stage='new'"""), {"at": answered, "id": inquiry_id})
    inquiries.sync_case(conn, org, inquiry_id)
    audit.record(conn, org, "inquiry.stage", actor_type="system", target_type="inquiry", target_id=inquiry_id,
                 metadata={"from": "new", "to": "replied", "first_reply": True, "via": "connected_app"})
    return True


def record(conn, org, app, items):
    """Apply an app's recent items (validated by the route). Returns counts {created, replied, known, skipped}, and
    "website": the ids of website items ONE has, when the app sent any."""
    if len(items) > MAX_ITEMS:
        raise Invalid("items")
    if len({i["id"] for i in items}) != len(items):
        raise Invalid("duplicate")
    now = conn.scalar(text("SELECT clock_timestamp()"))
    app_id = app["app_id"]
    # One pass at a time per app: the same item never opens two inquiries.
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"app_inquiries:{app_id}"})
    ids = [i["id"] for i in items]
    known = dict(conn.execute(text("""SELECT ext_id, inquiry_id FROM app_inquiries
      WHERE app_id=:app AND ext_id = ANY(:ids)"""), {"app": app_id, "ids": ids}).all()) if ids else {}
    _tie_website(conn, org, app_id, items, known)
    room = _room(conn, app_id)
    created_by = _created_by(conn, app_id)
    counts = {"created": 0, "replied": 0, "known": 0, "skipped": {}}

    def skip(reason):
        counts["skipped"][reason] = counts["skipped"].get(reason, 0) + 1

    for item in sorted(items, key=lambda i: (i["received_at"], i["id"])):
        replied = item.get("replied_at")
        if replied is not None and replied < item["received_at"] - FUTURE_SLACK:
            replied = None  # an answer before the question is not an answer to it
        if item["id"] in known:
            counts["known"] += 1
            inquiry_id = known[item["id"]]
            if replied is not None and item["received_at"] >= now - timedelta(days=REPLY_DAYS):
                counts["replied"] += _reply(conn, org, inquiry_id, replied, now)
            continue
        if item["source"] not in SOURCES:
            skip("source")
            continue
        if not now - LOOKBACK <= item["received_at"] <= now + FUTURE_SLACK:
            skip("old" if item["received_at"] < now else "future")
            continue
        if counts["created"] >= room:
            skip("hourly_cap")
            continue
        try:
            campaign = inquiries.campaign_code(item.get("campaign_code"))
        except inquiries.Invalid:
            campaign = None
        need, need_hits = one_leads.mask(item.get("need") or "", 1000)
        detail, detail_hits = one_leads.mask(item.get("detail") or "", 100)
        received = min(item["received_at"], now)
        inquiry_id, _case, _at = inquiries.create(
            conn, org, created_by, name=NAMES[item["source"]], phone=None, tax_code=None, source=item["source"],
            source_detail=detail or app["name"][:100], need=need, campaign_code=campaign, received_at=received,
            ext_ref=ref(app_id, item["id"]), due_from=now)
        conn.execute(text("""INSERT INTO app_inquiries(organization_id, app_id, ext_id, inquiry_id)
          VALUES (:org, :app, :ext, :inq)"""), {"org": org, "app": app_id, "ext": item["id"], "inq": inquiry_id})
        audit.record(conn, org, "inquiry.create", actor_type="system", target_type="inquiry", target_id=inquiry_id,
                     metadata={"source": item["source"], "via": "connected_app", "app_id": str(app_id),
                               "has_phone": False, "has_tax_code": False, "campaign_code": campaign,
                               "masked_values": need_hits + detail_hits})
        counts["created"] += 1
        if replied is not None:
            counts["replied"] += _reply(conn, org, inquiry_id, replied, now)
    counted = {k: v for k, v in counts.items() if k != "skipped"} | {"skipped": sum(counts["skipped"].values())}
    if any(i["source"] == WEBSITE for i in items):
        counts["website"] = [i["id"] for i in items if i["source"] == WEBSITE and i["id"] in known]
    audit.record(conn, org, "app_inquiries.sync", actor_type="system", target_type="connected_app", target_id=app_id,
                 metadata=counted)
    return counts

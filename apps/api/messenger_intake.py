"""The first Messenger message of a new customer becomes an inquiry (ONE-126, DATA-CONTRACT §95).

The Messenger source (ONE-066) syncs the Page's conversations of the last days into biz_conversations. Every
PASS_EVERY seconds the worker looks at them, per organization with a live Messenger source:

- a conversation it never saw before (messenger_seen, by a hash of source and conversation id) whose customer wrote
  in the last LOOKBACK, and that the Page had not answered before the intake started, is a new person: it becomes
  an inquiry (source "facebook", detail "Messenger", no name, no phone yet; the need is the customer's masked
  messages) and its five-minute answering case opens for the least loaded sales person. The deadline counts from
  the moment ONE saw it, because the source is read at most every 15 minutes; the inquiry keeps the time the
  customer wrote;
- the first pass of an organization records the conversations already there without opening anything (baseline),
  so switching it on never floods the sales team; at most MAX_PER_HOUR inquiries per hour, the rest wait;
- when the Page answers on Messenger (synced last_page_at more than AUTO_REPLY after the customer wrote: an
  automatic reply is not an answer), a "new" inquiry moves to "replied" with that time as its first answer, and its
  case moves on to the quote step.

Staff fill in the phone or tax code later (POST /org/inquiries/{id}/contact) so the first order can be matched.
Facebook's ids (conversation, PSID) never reach the inquiry. Nothing is sent anywhere.
"""
import hashlib
import logging
import os
from datetime import UTC, datetime, timedelta

import audit
import inquiries
from sqlalchemy import text

LOGGER = logging.getLogger("one.messenger_intake")
PASS_EVERY = 60  # seconds
LOOKBACK = timedelta(hours=48)  # an unseen conversation whose customer wrote earlier is only recorded as seen
REPLY_DAYS = 7  # "new" inquiries from Messenger checked for the Page's answer
MAX_PER_HOUR = 30
# Review #270 L2: a Page message this soon after the customer's is the Page's automatic reply (Instant Reply,
# away message), not a person answering.
AUTO_REPLY = timedelta(seconds=60)
MAX_CONVERSATIONS = 1000
NAME = "Khách Messenger"
DETAIL = "Messenger"
EMPTY_NEED = "Nhắn Fanpage (chưa có nội dung chữ)"


def enabled(env=None):
    env = os.environ if env is None else env
    return env.get("MESSENGER_INTAKE_ENABLED", "1") == "1"


def ref(source_id, external_id):
    """The conversation's key in ONE: a hash, so Facebook's ids never sit in inquiries."""
    return "fb:" + hashlib.sha256(f"{source_id}:{external_id}".encode()).hexdigest()[:40]


def _conversations(conn, since):
    return conn.execute(text("""SELECT c.source_id, c.external_id, c.last_customer_at, c.last_page_at, c.message,
        s.created_by FROM biz_conversations c
      JOIN data_sources s ON s.organization_id = c.organization_id AND s.id = c.source_id
      WHERE s.kind = 'facebook_messenger' AND s.status = 'active' AND c.last_customer_at >= :since
      ORDER BY c.last_customer_at, c.id LIMIT :limit"""), {"since": since, "limit": MAX_CONVERSATIONS}).mappings().all()


def _status(conn, org, now):
    """(started_at, inquiries still allowed this hour); creates the status row (baseline) on the first pass."""
    row = conn.execute(text("SELECT * FROM messenger_intake_status FOR UPDATE")).mappings().first()
    if row is None:
        conn.execute(text("""INSERT INTO messenger_intake_status(organization_id, started_at, checked_at)
          VALUES (:org, :now, :now)"""), {"org": org, "now": now})
        return now, 0, True
    used = row["hour_created"] if row["hour_start"] and row["hour_start"] > now - timedelta(hours=1) else 0
    return row["started_at"], max(MAX_PER_HOUR - used, 0), False


def _count(conn, now, created):
    conn.execute(text("""UPDATE messenger_intake_status SET checked_at = :now,
        total_created = total_created + :n,
        hour_created = CASE WHEN hour_start > CAST(:now AS timestamptz) - interval '1 hour' THEN hour_created + :n
          ELSE :n END,
        hour_start = CASE WHEN hour_start > CAST(:now AS timestamptz) - interval '1 hour' THEN hour_start
          WHEN :n > 0 THEN CAST(:now AS timestamptz) ELSE NULL END"""), {"now": now, "n": created})


def _seen(conn, key, inquiry_id=None):
    conn.execute(text("""INSERT INTO messenger_seen(organization_id, ref, inquiry_id)
      VALUES (NULLIF(current_setting('app.organization_id', true), '')::uuid, :ref, :inq)
      ON CONFLICT DO NOTHING"""), {"ref": key, "inq": inquiry_id})


def record_new(conn, org, now):
    """Open an inquiry for each new Messenger conversation. Returns (created, skipped by reason)."""
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('messenger_intake:' || :org, 0))"),
                 {"org": str(org)})
    started, room, baseline = _status(conn, org, now)
    rows = _conversations(conn, now - timedelta(days=REPLY_DAYS))
    known = set(conn.execute(text("SELECT ref FROM messenger_seen")).scalars().all())
    created, skipped = 0, {}
    for r in rows:
        key = ref(r["source_id"], r["external_id"])
        if key in known:
            continue
        known.add(key)
        # The Page answered before the intake started: a person already talking with the business.
        old = r["last_page_at"] is not None and r["last_page_at"] < started
        if baseline or old or r["last_customer_at"] < now - LOOKBACK or r["last_customer_at"] < started:
            _seen(conn, key)
            skipped["known"] = skipped.get("known", 0) + 1
            continue
        if created >= room:
            skipped["hourly_cap"] = skipped.get("hourly_cap", 0) + 1  # stays unseen: next hour
            continue
        need = (r["message"] or "").strip() or EMPTY_NEED
        inquiry_id, _case, _at = inquiries.create(
            conn, org, r["created_by"], name=NAME, phone=None, tax_code=None, source="facebook",
            source_detail=DETAIL, need=need[:1000], received_at=r["last_customer_at"], ext_ref=key, due_from=now)
        _seen(conn, key, inquiry_id)
        audit.record(conn, org, "inquiry.create", actor_type="system", target_type="inquiry", target_id=inquiry_id,
                     metadata={"source": "facebook", "via": "messenger", "has_phone": False, "has_tax_code": False})
        created += 1
    _count(conn, now, created)
    return created, skipped


def record_replies(conn, org, now):
    """Move "new" Messenger inquiries the Page has answered to "replied". Returns how many moved."""
    waiting = conn.execute(text("""SELECT id, ext_ref, received_at FROM inquiries
      WHERE stage = 'new' AND ext_ref LIKE 'fb:%' AND received_at >= :since FOR UPDATE"""),
      {"since": now - timedelta(days=REPLY_DAYS)}).mappings().all()
    if not waiting:
        return 0
    by_ref = {w["ext_ref"]: w for w in waiting}
    moved = 0
    for r in _conversations(conn, now - timedelta(days=REPLY_DAYS)):
        w = by_ref.get(ref(r["source_id"], r["external_id"]))
        if w is None or r["last_page_at"] is None or r["last_page_at"] < w["received_at"] + AUTO_REPLY:
            continue
        answered = min(r["last_page_at"], now)
        conn.execute(text("""UPDATE inquiries SET stage = 'replied', stage_at = now(), first_reply_at = :at,
            updated_at = now(), version = version + 1 WHERE id = :id AND stage = 'new'"""),
                     {"at": answered, "id": w["id"]})
        inquiries.sync_case(conn, org, w["id"])
        audit.record(conn, org, "inquiry.stage", actor_type="system", target_type="inquiry", target_id=w["id"],
                     metadata={"from": "new", "to": "replied", "first_reply": True, "via": "messenger"})
        moved += 1
    return moved


def run(engine, org, now=None):
    """One organization's pass. Returns (inquiries opened, inquiries answered on Messenger)."""
    from tenant import TenantContext, tenant_transaction

    now = now or datetime.now(UTC)
    with tenant_transaction(engine, TenantContext(org)) as conn:
        created, skipped = record_new(conn, org, now)
        moved = record_replies(conn, org, now)
    if skipped.get("hourly_cap"):
        LOGGER.info("messenger intake over the hourly cap for organization %s: %s", org, skipped)
    return created, moved


def due_organizations(engine):
    with engine.connect() as conn:
        return conn.execute(text("SELECT organization_id FROM messenger_intake_organizations()")).scalars().all()

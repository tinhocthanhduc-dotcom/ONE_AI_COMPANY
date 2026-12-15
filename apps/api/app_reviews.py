"""ONE-160: Google reviews from the marketing app and the replies the owner approves (DATA-CONTRACT §109).

Founder 15/12/2026 13:51 VN: the marketing app keeps the only Google Business Profile connection. It reads the
profile's reviews and sends them here (scope reviews.write); Customer Care shows them with the agent's draft; the owner
approves each reply ("Duyệt và đăng lên Google"); the app takes it (scope reviews.reply), posts it with Google's
updateReply and reports the result. Google replaces a reply on a second updateReply, so posting the same id again is
harmless. Nothing is posted without the owner; nothing here calls a model or the outside world.

- record: the app's recent reviews (at most MAX_ITEMS a call), upserted by Google's review id. The reviewer's name is
  never received; the comment is masked (support.mask) before it is stored.
- queue / cancel: the owner approves a reply (or takes it back before the app took it, or after CLAIM_STUCK without a
  report: it may have gone out, so it is recorded as failed). At most PER_DAY replies a day.
- take / report: the app's side. A claimed reply not reported within CLAIM_AGAIN is handed out again with the same id.
"""
import hashlib
from datetime import timedelta
from uuid import uuid4

import audit
import support
from sqlalchemy import text

MAX_ITEMS = 300
MAX_BODY = 4000
MAX_COMMENT = 4000
PER_DAY = 50
TAKE = 20
CLAIM_AGAIN = timedelta(minutes=15)
CLAIM_STUCK = timedelta(hours=1)
FUTURE_SLACK = timedelta(minutes=5)
RESULTS = ("posted", "failed")
DRAFT_DAYS = 14


class ReplyError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def record(conn, org, app, items):
    """Upsert an app's recent reviews (validated by the route). Returns {created, updated, skipped}."""
    if len({i["id"] for i in items}) != len(items):
        raise ReplyError("duplicate")
    now = conn.scalar(text("SELECT clock_timestamp()"))
    app_id = app["app_id"]
    counts = {"created": 0, "updated": 0, "skipped": 0, "masked": 0}
    for item in items:
        if item["created_at"] > now + FUTURE_SLACK:
            counts["skipped"] += 1
            continue
        comment, hits = support.mask(item.get("comment") or "")
        counts["masked"] += hits
        replied = bool(item.get("replied"))
        values = {"org": org, "app": app_id, "ext": item["id"], "loc": item["location"], "at": item["created_at"],
                  "rating": item["rating"], "comment": comment[:MAX_COMMENT] or None, "replied": replied,
                  "replied_at": item.get("replied_at") if replied else None,
                  "state": item.get("reply_state") if replied else None}
        row = conn.execute(text("""INSERT INTO app_reviews(id, organization_id, app_id, ext_id, location, reviewed_at,
            rating, comment, replied, replied_at, reply_state)
          VALUES (:id, :org, :app, :ext, :loc, :at, :rating, :comment, :replied, :replied_at, :state)
          ON CONFLICT (organization_id, app_id, ext_id) DO UPDATE SET location=EXCLUDED.location,
            reviewed_at=EXCLUDED.reviewed_at, rating=EXCLUDED.rating, comment=EXCLUDED.comment,
            replied=EXCLUDED.replied, replied_at=EXCLUDED.replied_at, reply_state=EXCLUDED.reply_state,
            synced_at=now()
          RETURNING (xmax = 0) AS created"""), values | {"id": uuid4()}).first()
        counts["created" if row.created else "updated"] += 1
    audit.record(conn, org, "app_reviews.sync", actor_type="system", target_type="connected_app", target_id=app_id,
                 metadata=counts)
    return counts


def latest_drafts(conn):
    """{review id: reply} from the newest Customer Care reports of the last DRAFT_DAYS days (newest wins)."""
    out = {}
    rows = conn.execute(text("""SELECT report FROM agent_reports WHERE kind = 'customer_care'
      AND created_at >= now() - make_interval(days => :days) ORDER BY created_at DESC, id LIMIT 20"""),
                        {"days": DRAFT_DAYS}).scalars()
    for report in rows:
        for draft in (report or {}).get("review_drafts") or []:
            rid, reply = draft.get("review_id"), draft.get("reply")
            if isinstance(rid, str) and isinstance(reply, str) and rid not in out:
                out[rid] = reply[:MAX_BODY]
    return out


def reply_status(conn, review_ids):
    """{review id: {status, error, queued_at}} of the newest reply of each review."""
    if not review_ids:
        return {}
    rows = conn.execute(text("""SELECT DISTINCT ON (review_id) review_id, status, error, queued_at FROM review_replies
      WHERE review_id = ANY(:ids) ORDER BY review_id, queued_at DESC, id"""),
                        {"ids": [str(i) for i in review_ids]}).mappings().all()
    return {str(r["review_id"]): {"status": r["status"], "error": r["error"], "queued_at": r["queued_at"]} for r in rows}


def replying_app(conn, app_id):
    """The review's app when it is active and may post replies, else None."""
    return conn.execute(text("""SELECT id, name FROM connected_apps WHERE id=:id AND status='active'
      AND 'reviews.reply' = ANY(scopes)"""), {"id": app_id}).mappings().first()


def queue(conn, org, review_id, body, *, user_id, request=None):
    """The owner approves this reply for the review. Returns the reply id."""
    body = (body or "").strip()
    if not body or len(body) > MAX_BODY:
        raise ReplyError("body")
    review = conn.execute(text("SELECT id, app_id FROM app_reviews WHERE id=:id FOR UPDATE"),
                          {"id": review_id}).mappings().first()
    if review is None:
        raise ReplyError("not_found")
    app = replying_app(conn, review["app_id"])
    if app is None:
        raise ReplyError("no_app")
    if conn.scalar(text("SELECT 1 FROM review_replies WHERE review_id=:id AND status IN ('queued', 'claimed')"),
                   {"id": review_id}):
        raise ReplyError("queued")
    today = conn.scalar(text("""SELECT count(*) FROM review_replies
      WHERE queued_at >= date_trunc('day', now() AT TIME ZONE 'Asia/Ho_Chi_Minh') AT TIME ZONE 'Asia/Ho_Chi_Minh'"""))
    if today >= PER_DAY:
        raise ReplyError("limit")
    reply_id = uuid4()
    conn.execute(text("""INSERT INTO review_replies(id, organization_id, review_id, app_id, body, body_hash, queued_by)
      VALUES (:id, :org, :r, :app, :b, :h, :u)"""),
                 {"id": reply_id, "org": org, "r": review_id, "app": app["id"], "b": body,
                  "h": hashlib.sha256(body.encode()).hexdigest(), "u": user_id})
    audit.record(conn, org, "review_reply.queue", actor_id=user_id, request=request, target_type="app_review",
                 target_id=review_id, metadata={"app_id": str(app["id"]), "length": len(body)})
    return reply_id


def cancel(conn, org, review_id, *, user_id, request=None):
    """The owner takes the live reply back: queued (the app has not taken it), or claimed but not reported for
    CLAIM_STUCK (recorded as failed: it may still have been posted)."""
    done = conn.execute(text("""UPDATE review_replies SET status='cancelled', done_at=now()
      WHERE review_id=:r AND status='queued' RETURNING id"""), {"r": review_id}).first()
    outcome = "cancelled"
    if done is None:
        done = conn.execute(text("""UPDATE review_replies SET status='failed', error='taken_back', done_at=now()
          WHERE review_id=:r AND status='claimed' AND claimed_at < now() - make_interval(mins => :m) RETURNING id"""),
                            {"r": review_id, "m": int(CLAIM_STUCK.total_seconds() // 60)}).first()
        outcome = "taken_back"
    if done is None:
        raise ReplyError("not_queued")
    audit.record(conn, org, "review_reply.cancel", actor_id=user_id, request=request, target_type="app_review",
                 target_id=review_id, metadata={"outcome": outcome})
    return outcome


def take(conn, app_id, now=None):
    """Replies for the app: queued ones (now claimed) and claimed ones it has not reported for CLAIM_AGAIN.
    A queued reply of an app that lost reviews.reply is not handed out (the route checks the scope)."""
    now = now or conn.scalar(text("SELECT clock_timestamp()"))
    rows = conn.execute(text("""SELECT r.id, r.status, r.body, r.queued_at, v.ext_id, v.location
      FROM review_replies r JOIN app_reviews v ON v.id = r.review_id
      WHERE r.app_id = :app AND (r.status = 'queued' OR (r.status = 'claimed' AND r.claimed_at < :again))
      ORDER BY r.queued_at, r.id LIMIT :n FOR UPDATE OF r SKIP LOCKED"""),
                        {"app": app_id, "again": now - CLAIM_AGAIN, "n": TAKE}).mappings().all()
    out = []
    for r in rows:
        if r["status"] == "queued":
            conn.execute(text("UPDATE review_replies SET status='claimed', claimed_at=:now WHERE id=:id"),
                         {"now": now, "id": r["id"]})
        out.append({"id": str(r["id"]), "review_id": r["ext_id"], "location": r["location"], "text": r["body"],
                    "queued_at": r["queued_at"].isoformat()})
    return out


def report(conn, org, app_id, reply_id, result, error=None):
    """The app's result for a reply it took. Returns the reply status after it."""
    if result not in RESULTS:
        raise ReplyError("result")
    row = conn.execute(text("SELECT * FROM review_replies WHERE id=:id AND app_id=:app FOR UPDATE"),
                       {"id": reply_id, "app": app_id}).mappings().first()
    if row is None:
        raise ReplyError("not_found")
    if row["status"] != "claimed":
        if row["status"] == result:
            return result  # the same report again
        raise ReplyError("closed")
    conn.execute(text("UPDATE review_replies SET status=:s, error=:e, done_at=now() WHERE id=:id"),
                 {"s": result, "e": (error or "unknown") if result == "failed" else None, "id": reply_id})
    if result == "posted":
        conn.execute(text("""UPDATE app_reviews SET replied=true, replied_at=now(), reply_state='PENDING'
          WHERE id=:id"""), {"id": row["review_id"]})
    audit.record(conn, org, f"review_reply.{result}", actor_type="system", target_type="app_review",
                 target_id=row["review_id"], metadata={"app_id": str(app_id)} | ({"error": error} if error else {}))
    return result

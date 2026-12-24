"""Daily figures of the content plan and the late items (ONE-191, DATA-CONTRACT §123, L4 M2).

Founder 19/12/2026: ONE plans on its own, the marketing app does the work and reports figures every day, ONE measures
and hands out the next work.

- record(): the app that took an item sends its running totals for it (views, reactions, comments, shares, clicks);
  ONE keeps one row per item and day (content_item_stats), the last report of the day wins. Items another app took,
  or with another reference, are ignored (counted), never an error: the app learns nothing about them.
- run_late(): once an item's day has passed and it is neither posted (by the app, ONE-190) nor skipped nor handled by
  a post ONE prepared, the owner gets a Việc "Bài trễ kế hoạch" (one per item, at most LATE_PER_RUN new ones a run,
  items of the last LATE_DAYS days). The Việc closes by itself when the app reports the post or the item is skipped.
- yesterday(): the morning brief's line on the day before: items planned, posted, late, views gained, inquiries.

Internal only: nothing leaves the system, no model is called, figures only.
"""
from datetime import datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

import audit
import biz_metrics
import cases
import content_plan
import inquiries
import processes
from processes import DONE, CheckResult, Process, Step
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

STAT_KEYS = ("views", "reactions", "comments", "shares", "clicks")
MAX_FIGURE = 10**12
MAX_ITEMS = 500
LATE_DAYS = 14
LATE_PER_RUN = 10
PROCESS_KEY = "plan_late"
SUBJECT = "content_plan_item"
CHANNEL_VI = {"wordpress": "bài web", "facebook_page": "bài Facebook", "video": "video", "zalo_oa": "bài Zalo OA",
              "google_business": "bài Google"}


def _settled(conn, row):
    """The late item's Việc closes once the app reported the post, the item was skipped or removed, or ONE has a live
    post for it."""
    item = conn.execute(text("SELECT status, posted_at FROM content_plan_items WHERE id = CAST(:id AS uuid)"),
                        {"id": row["subject_ref"]}).mappings().first()
    if item is None:
        return CheckResult(DONE, "Không còn mục kế hoạch này.", "gone")
    if item["posted_at"] is not None:
        return CheckResult(DONE, "App đã báo đăng.", "posted")
    if item["status"] == "skipped":
        return CheckResult(DONE, "Mục đã bỏ qua.", "skipped")
    if content_plan.has_live_posts(conn, [UUID(row["subject_ref"])]):
        return CheckResult(DONE, "ONE đã soạn bài đăng cho mục này.", "one_post")
    return None


PLAN_LATE = processes.register(Process(
    key=PROCESS_KEY, version=1, title="Bài trễ kế hoạch nội dung", outcomes=("posted", "skipped", "gone", "one_post"),
    steps=(
        Step("post", "Đăng bài (hoặc bấm Bỏ qua ở Lịch nội dung nếu không làm nữa)", "marketing", "person",
             timedelta(days=1), (DONE,), check=_settled, check_every=timedelta(hours=1), assign_to="owner"),
    )))


class Refused(Exception):
    """'day' (not today or yesterday in the organization's time)."""


def _metrics(value):
    if not isinstance(value, dict) or not set(value) <= set(STAT_KEYS):
        return None
    out = {}
    for k, v in value.items():
        if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= MAX_FIGURE:
            return None
        out[k] = v
    return out


def record(c, org, app, day, today, items):
    """Store the app's figures of `day` (today or yesterday, organization time). Returns (saved, ignored). Items are
    {id, app_ref, metrics}; only items this app took with that reference are stored."""
    if day not in (today, today - timedelta(days=1)):
        raise Refused("day")
    wanted = {}
    ignored = 0
    for it in items[:MAX_ITEMS]:
        metrics = _metrics(it.get("metrics"))
        try:
            item_id = UUID(str(it.get("id")))
        except ValueError:
            item_id = None
        if metrics is None or item_id is None or not isinstance(it.get("app_ref"), str):
            ignored += 1
            continue
        wanted[item_id] = (it["app_ref"], metrics)
    ignored += max(0, len(items) - MAX_ITEMS)
    own = {r["id"]: r["app_ref"] for r in c.execute(text("""SELECT id, app_ref FROM content_plan_items
      WHERE id = ANY(:ids) AND app_id = :app"""), {"ids": list(wanted), "app": app["app_id"]}).mappings()} if wanted else {}
    saved = 0
    for item_id, (ref, metrics) in wanted.items():
        if own.get(item_id) != ref:
            ignored += 1
            continue
        c.execute(text("""INSERT INTO content_item_stats(id, organization_id, item_id, app_id, day, metrics)
          VALUES (gen_random_uuid(), :org, :item, :app, :day, CAST(:m AS jsonb))
          ON CONFLICT (organization_id, item_id, day) DO UPDATE SET metrics = EXCLUDED.metrics,
            app_id = EXCLUDED.app_id, updated_at = now()"""),
                  {"org": org, "item": item_id, "app": app["app_id"], "day": day, "m": _json(metrics)})
        saved += 1
    if saved:
        audit.record(c, org, "content_plan.app_stats", actor_type="system", target_type="connected_app",
                     target_id=app["app_id"], metadata={"day": day.isoformat(), "items": saved, "ignored": ignored})
    return saved, ignored


def _json(value):
    import json
    return json.dumps(value, sort_keys=True)


def _local_now(conn, now=None):
    tz = ZoneInfo(biz_metrics._timezone(conn))
    return (now or datetime.now(tz)).astimezone(tz)


def run_late(engine, org, now=None):
    """Open a "Bài trễ kế hoạch" Việc for the owner per late item (at most LATE_PER_RUN new). Returns how many."""
    with tenant_transaction(engine, TenantContext(org)) as c:
        owner = inquiries._owner(c, org)
        if owner is None:
            return 0
        today = _local_now(c, now).date()
        # Items with a live ONE post are left out in SQL, before the limit (review #401 L1: filtering after the limit
        # let enough of them hide every truly late item).
        rows = c.execute(text(f"""SELECT i.id, i.channel, i.planned_on, i.topic, i.app_id FROM content_plan_items i
          WHERE i.status = 'planned' AND i.posted_at IS NULL AND i.planned_on < :today AND i.planned_on >= :since
            AND NOT EXISTS (SELECT 1 FROM cases k WHERE k.process_key = :p AND k.subject_type = :s
                            AND k.subject_ref = i.id::text)
            AND NOT {content_plan.LIVE_POST_SQL.format(item="i.id::text")}
          ORDER BY i.planned_on, i.id LIMIT :n"""),
                         {"today": today, "since": today - timedelta(days=LATE_DAYS), "p": PROCESS_KEY, "s": SUBJECT,
                          "n": LATE_PER_RUN}).mappings().all()
        opened = 0
        for r in rows:
            who = ("App Marketing đã nhận nhưng chưa báo đăng." if r["app_id"] is not None
                   else "Chưa app nào nhận, ONE cũng chưa soạn bài cho mục này.")
            title = f"Bài trễ kế hoạch: {CHANNEL_VI.get(r['channel'], r['channel'])} {r['planned_on']:%d/%m} – {r['topic']}"
            _case, created = cases.open_case(c, org, PLAN_LATE, title=title[:200], assignee_type="user",
                                             assignee_id=owner, subject_type=SUBJECT, subject_ref=str(r["id"]),
                                             note=f"Mục kế hoạch ngày {r['planned_on']:%d/%m} chưa đăng. {who}")
            opened += created
        return opened


def yesterday(conn, day):
    """Counts for the day before `day` (organization time): items planned (not skipped), posted by an app, open late
    Việc, views gained (each item's last total of that day minus its last total before), inquiries received."""
    y = day - timedelta(days=1)
    tz = biz_metrics._timezone(conn)
    row = conn.execute(text("""SELECT
        (SELECT count(*) FROM content_plan_items WHERE planned_on = :y AND status <> 'skipped') AS planned,
        (SELECT count(*) FROM content_plan_items WHERE (posted_at AT TIME ZONE :tz)::date = :y) AS posted,
        (SELECT count(*) FROM cases WHERE process_key = :p AND status = 'open') AS late,
        (SELECT coalesce(sum(greatest(0, (s.metrics->>'views')::bigint - coalesce((SELECT (b.metrics->>'views')::bigint
            FROM content_item_stats b WHERE b.item_id = s.item_id AND b.day < :y ORDER BY b.day DESC LIMIT 1), 0))), 0)
          FROM content_item_stats s WHERE s.day = :y AND s.metrics ? 'views') AS views,
        (SELECT count(*) FROM inquiries WHERE (received_at AT TIME ZONE :tz)::date = :y) AS inquiries"""),
                       {"y": y, "tz": tz, "p": PROCESS_KEY}).mappings().one()
    return {"day": y.isoformat()} | {k: int(row[k]) for k in ("planned", "posted", "late", "views", "inquiries")}


def yesterday_line(y):
    """One line of the Zalo morning text, or None when nothing was planned, posted or late."""
    if not y or not (y.get("planned") or y.get("posted") or y.get("late")):
        return None
    line = f"Hôm qua: kế hoạch {y['planned']} bài, đã đăng {y['posted']}"
    if y.get("late"):
        line += f", {y['late']} bài trễ chưa đăng (tính đến nay)"
    if y.get("views"):
        line += ", +" + f"{y['views']:,}".replace(",", ".") + " lượt xem"
    return line + f", {y.get('inquiries', 0)} khách hỏi"

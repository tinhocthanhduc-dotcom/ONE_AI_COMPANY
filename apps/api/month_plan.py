"""ONE-183: ONE draws up next month's plan by itself (DATA-CONTRACT §118).

The loop (Founder 19/12/2026): ONE hands work to the apps, they report back, ONE analyses and hands out the next work;
at the start of each month ONE draws up the plan. From PLAN_DAY of a month (Asia/Ho_Chi_Minh, the business profile's
time zone), once per organization and month (auto_plans), for the next month:

1. Targets: with the owner's goals for that month, the CEO split runs (kpis.split, then each person's sales share,
   staff_targets.split), as the owner's "Chia chỉ tiêu" button does; targets the owner set by hand are kept. Without
   goals nothing is invented: money goals are the owner's decision; the plan asks him to set them.
2. Content: when the month has no content plan, one is made at the cadence of the last plan a person made
   (posts per week per channel, read from its audit event), with the same topics a person would get.
3. Work for the apps: none drafted any more (ONE-193, Founder 19/12/2026: "không đụng tới chiến dịch trên app"); the
   marketing app takes the approved content plan items itself (ONE-190) and reports figures each day (ONE-191).
4. One "Duyệt kế hoạch tháng" case for the owner with what was done and what is missing.

Each Monday from WEEK_HOUR (same time zone), once per organization and week (auto_plans kind "week"), ONE breaks the
month into the week's work and opens one "Việc tuần này" case for the owner:
- for each flow KPI with a target that is not reached yet: what is left, and the share of it this week should bring
  (left x days of this week still in the month / days left in the month);
- the content items planned this week, by channel;
- the work handed to each app that runs this week (sent or accepted briefs), and the drafts still waiting to be sent;
- how many open cases fall due this week.

ONE-184 (DATA-CONTRACT §119), changed by ONE-193 (§125): from Wednesday TOPUP_HOUR, at most once a week, when the
month's marketing inquiries KPI is behind (projected below target) and the month is past its TOPUP_MIN_ELAPSED-th
day, ONE adds extra content plan items ("Giao bù: …") from tomorrow to the month's end: one per TOPUP_PER_ITEM
inquiries short (at most TOPUP_MAX_ITEMS), on the posting channels the month already uses, topics that the app's
figures showed most viewed first (LEARN_DAYS). The app takes them once approved. One "Giao bù" case for the owner.

ONE-239 (ADR-0010, Founder 29/12/2026): what 1, 2 and the top-up write for the apps is a proposal (action_plans.py). The
apps see it only after the owner approved the plan; unanswered by its last day it is void: day MONTH_ANSWER_DAY of the
planned month, and for a top-up the Tuesday before the next one (never past the month). The month's department targets
are ONE's own figures and need no approval.

Internal only: nothing is sent outside, no model is called; figures and counts only in the summary.
"""
import json
import re
from datetime import date, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import action_plans
import app_schedule
import audit
import biz_metrics
import cases
import content_plan
import inquiries
import kpis
import processes
import staff_targets
from processes import DONE, Process, Step
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

PLAN_DAY = 25
WEEK_HOUR = 7
WEEK_PROCESS_KEY = "week_plan"
TOPUP_PROCESS_KEY = "topup_plan"
MONTH_ANSWER_DAY = 7  # an unanswered month plan is void after this day of the planned month
TOPUP_WEEKDAY = 2  # Wednesday: the first half of the week shows whether the month is on track
TOPUP_HOUR = 9
TOPUP_MIN_DAYS = 7
TOPUP_MIN_ELAPSED = 7  # the month's projection is too noisy before its 7th day (review #389 L1)
LEARN_DAYS = 90
CHANNEL_VI = {"wordpress": "bài web", "facebook_page": "bài Facebook", "video": "video", "zalo_oa": "bài Zalo OA",
              "google_business": "bài Google"}
PROCESS_KEY = "month_plan"
SUBJECT = action_plans.SUBJECT

MONTH_PLAN = processes.register(Process(
    key=PROCESS_KEY, version=1, title="Duyệt kế hoạch tháng", outcomes=("completed", "not_needed"),
    steps=(
        Step("review", "Chủ xem kế hoạch tháng sau, bỏ dòng không muốn rồi duyệt để giao cho app", "owner", "person",
             timedelta(days=4), (DONE,), form="plan"),
    ),
))


WEEK_PLAN = processes.register(Process(
    key=WEEK_PROCESS_KEY, version=1, title="Việc tuần này", outcomes=("completed", "not_needed"),
    steps=(
        Step("review", "Chủ xem việc tuần này: chỉ tiêu tuần, nội dung, việc giao app", "owner", "person",
             timedelta(days=2), (DONE,)),
    ),
))


TOPUP_PLAN = processes.register(Process(
    key=TOPUP_PROCESS_KEY, version=1, title="Giao bù khi chậm chỉ tiêu", outcomes=("completed", "not_needed"),
    steps=(
        Step("review", "Chủ duyệt các mục giao bù cho app, hoặc bỏ", "owner", "person", timedelta(days=2), (DONE,),
             form="plan"),
    ),
))


def next_month(today):
    return kpis.add_months(today.replace(day=1), 1)


def _owner(engine, org):
    with tenant_transaction(engine, TenantContext(org)) as c:
        return inquiries._owner(c, org), biz_metrics._timezone(c)


def _done(engine, org, kind, start):
    with tenant_transaction(engine, TenantContext(org)) as c:
        return c.scalar(text("SELECT EXISTS(SELECT 1 FROM auto_plans WHERE kind=:k AND period_start=:p)"),
                        {"k": kind, "p": start})


def last_cadence(c):
    """Posts per week per channel of the last content plan a person made (its audit event), or None."""
    made = c.execute(text("""SELECT metadata, created_at FROM audit_events WHERE action = 'content_plan.create'
      AND actor_type = 'user' ORDER BY created_at DESC, id DESC LIMIT 1""")).first()
    meta = dict(made.metadata) if made is not None and isinstance(made.metadata, dict) else {}
    # Later changes of the posts a week (content_plan.set_pace; ONE-214 wrote "one a day" as content_plan.fill).
    for changed in c.execute(text("""SELECT metadata FROM audit_events
      WHERE action IN ('content_plan.pace', 'content_plan.fill')
      AND actor_type = 'user' AND (CAST(:since AS timestamptz) IS NULL OR created_at > :since)
      ORDER BY created_at, id"""), {"since": made.created_at if made is not None else None}).scalars():
        if isinstance(changed, dict):
            meta |= {k: changed[k] for k in content_plan.PACE_KEYS.values() if k in changed}
    cadence = {}
    for key in content_plan.CADENCE:
        value = meta.get(key, 0)
        cadence[key] = value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 50 else 0
    return cadence if any(cadence[k] for k in content_plan.PACE_KEYS.values()) else None


def _targets(engine, org, owner, month, tz, plan_id):
    with tenant_transaction(engine, TenantContext(org)) as c:
        if not kpis.goals_of(c, month):
            return {"goals": "missing"}
    with biz_metrics.snapshot_transaction(engine, TenantContext(org)) as c:
        base = kpis.baseline(c, org, month)
        sellers = staff_targets.history(c, month, tz)
    with tenant_transaction(engine, TenantContext(org)) as c:
        written, kept, missing = kpis.split(c, org, month, base, actor_id=owner, auto=True)
        if not staff_targets.split_by_person(c, month):
            staff_targets.split(c, org, month, sellers, actor_id=owner, auto=True, plan_id=plan_id)
    return {"goals": "set", "targets_written": len(written), "targets_kept": len(kept),
            "targets_missing": [m["kpi"] for m in missing]}


def _content(engine, org, owner, month, keywords, products, today, plan_id=None):
    with tenant_transaction(engine, TenantContext(org)) as c:
        if plan_id is not None and (made := action_plans.counts(c, plan_id)[0]):
            return {"content": "made", "content_items": made}  # by a pass that died before it finished
        # ONE-215: a month that so far only got its daily posts (the owner pressed "one post a day" before this plan
        # ran) still gets the other channels.
        planned = set(c.execute(text(f"""SELECT DISTINCT channel FROM content_plan_items WHERE month=:m
          AND {content_plan.ALIVE}"""), {"m": month}).scalars())
        if planned - set(content_plan.DAILY_CHANNELS):
            return {"content": "exists"}
        cadence = last_cadence(c)
        if cadence is None:
            return {"content": "exists" if planned else "no_cadence"}
        cadence |= {content_plan.PACE_KEYS[ch]: 0 for ch in planned}
        if "zalo_oa" in planned:
            cadence["oa_broadcasts"] = 0
        items = content_plan.build_items(month, today, cadence["web_per_week"], cadence["facebook_per_week"], keywords,
                                         products, cadence["video_per_week"], cadence["oa_per_week"],
                                         cadence["oa_broadcasts"], cadence["google_per_week"],
                                         content_plan.recent_counts(c, month), content_plan.video_uses(c, month))
        # ONE-240: nothing where the app takes nothing from ONE or posts by itself that day. The cadence stays as it is:
        # next month starts from it again.
        own = app_schedule.ahead(c)
        items = [i for i in items if own.clash(i["channel"], i["planned_on"]) is None]
        if not items or not content_plan.insert_plan(c, org, month, items, cadence, len(keywords), len(products),
                                                     user_id=owner, auto=True, beside=planned, plan_id=plan_id):
            return {"content": "exists" if items or planned else "no_items"}
        return {"content": "made", "content_items": len(items)}


def summary_text(month, s, expires_on=None):
    """`expires_on`: the last day to answer, or None when the plan has nothing for the apps."""
    lines = [f"Kế hoạch tháng {month.month:02d}/{month.year} ONE đề xuất:"]
    if expires_on is not None:
        lines.append(f"- CHỜ ANH DUYỆT ở trang Kế hoạch chờ duyệt, hạn {expires_on:%d/%m/%Y}. Chưa duyệt thì app chưa "
                     "nhận gì; quá hạn thì kế hoạch hết hiệu lực.")
    if s.get("goals") == "missing":
        lines.append("- Chưa có mục tiêu tháng này: anh đặt ở trang Mục tiêu & KPI rồi bấm Chia chỉ tiêu.")
    else:
        lines.append(f"- Chia chỉ tiêu: {s.get('targets_written', 0)} chỉ tiêu theo công thức, "
                     f"giữ {s.get('targets_kept', 0)} chỉ tiêu anh đặt tay.")
        if s.get("targets_missing"):
            lines.append(f"- Chưa chia được {len(s['targets_missing'])} chỉ tiêu (thiếu số liệu cũ), anh đặt tay.")
    content = s.get("content")
    lines.append({"made": f"- Lịch nội dung đề xuất: {s.get('content_items', 0)} mục, cùng nhịp tháng trước.",
                  "exists": "- Lịch nội dung tháng này đã có, giữ nguyên.",
                  "no_cadence": "- Chưa lập lịch nội dung: chưa có lịch tháng trước để theo nhịp."}.get(
                      content, "- Chưa lập lịch nội dung: không còn ngày trống."))
    lines.append("- Hai app vẫn tự chạy phần của mình; kế hoạch này là phần ONE giao thêm. ONE không soạn chiến dịch "
                 "cho app.")
    return "\n".join(lines)[:1000]


def run(engine, org, now=None):
    """Make next month's plan once, from PLAN_DAY on. Returns the summary, or None when nothing was due."""
    owner, tz = _owner(engine, org)
    if owner is None:
        return None
    today = (now or datetime.now(ZoneInfo(tz))).astimezone(ZoneInfo(tz)).date()
    if today.day < PLAN_DAY:
        return None
    month = next_month(today)
    if _done(engine, org, "month", month):
        return None
    summary = {"month": month.isoformat()[:7]}
    expires_on = month.replace(day=MONTH_ANSWER_DAY)
    with tenant_transaction(engine, TenantContext(org)) as c:
        plan_id = action_plans.start(c, org, "month", month, expires_on)
    if plan_id is None:
        return None
    summary |= _targets(engine, org, owner, month, tz, plan_id)
    keywords, products, _today = content_plan.topic_sources(engine, org)
    summary |= _content(engine, org, owner, month, keywords, products, today, plan_id)
    with tenant_transaction(engine, TenantContext(org)) as c:
        nothing = action_plans.close_if_empty(c, plan_id)
        title = f"Duyệt kế hoạch tháng {month.month:02d}/{month.year}"
        case_id, _created = cases.open_case(c, org, MONTH_PLAN, title=title, assignee_type="user", assignee_id=owner,
                                            subject_type=SUBJECT, subject_ref=str(plan_id),
                                            note=summary_text(month, summary, None if nothing else expires_on))
        inserted = c.execute(text("""INSERT INTO auto_plans(id, organization_id, kind, period_start, summary, case_id)
          VALUES (:id, :org, 'month', :p, CAST(:s AS jsonb), :case) ON CONFLICT DO NOTHING RETURNING id"""),
                             {"id": plan_id, "org": org, "p": month, "s": json.dumps(summary, sort_keys=True),
                              "case": case_id}).scalar()
        if inserted is None:  # another worker made it in the meantime: drop this case with the transaction
            raise RuntimeError("month plan made twice")
        audit.record(c, org, "auto_plan.month", actor_type="system", target_type="auto_plan", target_id=plan_id,
                     metadata=summary)
    return summary


def _figure(unit, value):
    text_ = f"{value:,}".replace(",", ".")
    return f"{text_} đ" if unit == "vnd" else text_


def week_targets(view, monday):
    """[{key, title, unit, left, week}] of the month view's flow KPIs that have a target not reached yet."""
    today = date.fromisoformat(view["today"])
    month_end = kpis.last_day(today.replace(day=1))
    days_left = (month_end - today).days + 1
    week_days = (min(monday + timedelta(days=6), month_end) - today).days + 1
    out = []
    for k in view["kpis"]:
        if k["kind"] != "flow" or k["better"] != "higher" or not k["target"] or k["actual"] is None:
            continue
        left = k["target"] - k["actual"]
        if left <= 0:
            continue
        week = -(-left * max(week_days, 0) // days_left)  # rounded up
        out.append({"key": k["key"], "title": k["title"], "unit": k["unit"], "left": left, "week": week})
    return out


def week_text(monday, s):
    sunday = monday + timedelta(days=6)
    lines = [f"Việc tuần {monday:%d/%m}–{sunday:%d/%m} ONE đã chia:"]
    if s["targets"]:
        lines.append("Chỉ tiêu tuần này (để kịp tháng):")
        lines += [f"- {t['title']}: cần {_figure(t['unit'], t['week'])} (cả tháng còn thiếu "
                  f"{_figure(t['unit'], t['left'])})" for t in s["targets"][:6]]
    else:
        lines.append("- Chưa có chỉ tiêu tháng, hoặc các chỉ tiêu đã đạt.")
    if s["content"]:
        lines.append("- Nội dung lên lịch: " + ", ".join(f"{n} {CHANNEL_VI.get(ch, ch)}" for ch, n in
                                                       sorted(s["content"].items())) + ".")
    for app in s["apps"][:5]:
        lines.append(f"- {app['name']}: {app['running']} yêu cầu đang chạy, {app['ending']} hết hạn trong tuần.")
    if s["drafts"]:
        lines.append(f"- {s['drafts']} yêu cầu NHÁP chờ anh gửi cho app.")
    lines.append(f"- {s['cases_due']} Việc tới hạn trong tuần.")
    return "\n".join(lines)[:1000]


def run_week(engine, org, now=None):
    """Break the month into this week's work once a week, Monday from WEEK_HOUR. Returns the summary or None."""
    owner, tz = _owner(engine, org)
    if owner is None:
        return None
    local = (now or datetime.now(ZoneInfo(tz))).astimezone(ZoneInfo(tz))
    today = local.date()
    monday = today - timedelta(days=today.weekday())
    if today != monday or local.hour < WEEK_HOUR or _done(engine, org, "week", monday):
        return None
    sunday = monday + timedelta(days=6)
    with biz_metrics.snapshot_transaction(engine, TenantContext(org)) as c:
        view = kpis.build(c, org, today.replace(day=1), today)
    summary = {"week": monday.isoformat(), "targets": week_targets(view, monday)}
    with tenant_transaction(engine, TenantContext(org)) as c:
        summary["content"] = {r.channel: int(r.n) for r in c.execute(text("""SELECT channel, count(*) AS n
          FROM content_plan_items WHERE planned_on BETWEEN :mon AND :sun AND status = 'planned'
          GROUP BY channel"""), {"mon": monday, "sun": sunday})}
        summary["apps"] = [dict(r) for r in c.execute(text("""SELECT a.name,
            count(*) FILTER (WHERE b.status IN ('sent', 'accepted') AND b.start_on <= :sun AND b.due_on >= :mon)
              AS running,
            count(*) FILTER (WHERE b.status IN ('sent', 'accepted') AND b.due_on BETWEEN :mon AND :sun) AS ending
          FROM connected_apps a JOIN app_briefs b ON b.app_id = a.id AND b.organization_id = a.organization_id
          WHERE a.status = 'active' GROUP BY a.id, a.name
          HAVING count(*) FILTER (WHERE b.status IN ('sent', 'accepted') AND b.start_on <= :sun AND b.due_on >= :mon) > 0
          ORDER BY a.name"""), {"mon": monday, "sun": sunday}).mappings()]
        summary["drafts"] = c.scalar(text("SELECT count(*) FROM app_briefs WHERE status = 'draft'"))
        summary["cases_due"] = c.scalar(text("""SELECT count(*) FROM cases WHERE status = 'open'
          AND COALESCE(due_at, step_due_at) < :end"""), {"end": datetime.combine(sunday + timedelta(days=1),
                                                                                  datetime.min.time(), ZoneInfo(tz))})
        plan_id = uuid4()
        case_id, _created = cases.open_case(c, org, WEEK_PLAN, title=f"Việc tuần {monday:%d/%m}",
                                            assignee_type="user", assignee_id=owner, subject_type=SUBJECT,
                                            subject_ref=str(plan_id), note=week_text(monday, summary))
        inserted = c.execute(text("""INSERT INTO auto_plans(id, organization_id, kind, period_start, summary, case_id)
          VALUES (:id, :org, 'week', :p, CAST(:s AS jsonb), :case) ON CONFLICT DO NOTHING RETURNING id"""),
                             {"id": plan_id, "org": org, "p": monday, "s": json.dumps(summary, sort_keys=True,
                                                                                     ensure_ascii=False),
                              "case": case_id}).scalar()
        if inserted is None:
            raise RuntimeError("week plan made twice")
        audit.record(c, org, "auto_plan.week", actor_type="system", target_type="auto_plan", target_id=plan_id,
                     metadata={"week": summary["week"], "targets": len(summary["targets"]),
                               "content": sum(summary["content"].values()), "apps": len(summary["apps"]),
                               "drafts": summary["drafts"], "cases_due": summary["cases_due"]})
    return summary


TOPUP_PREFIX = content_plan.TOPUP_PREFIX
TOPUP_PER_ITEM = 5  # inquiries one extra post is counted on to bring, only to size the top-up
TOPUP_MAX_ITEMS = 6
TOPUP_CHANNELS = ("facebook_page", "zalo_oa", "video")  # posts the marketing app makes and that bring messages


def learned(c, since, channels):
    """Texts (product, else keyword, else topic) of plan items the app reported figures for since `since`, most viewed
    first, on the channels being topped up only (review #406 I4): what worked is topped up first (ONE-193)."""
    return [r.label for r in c.execute(text("""SELECT coalesce(i.product, i.keyword, i.topic) AS label,
        max(coalesce((s.metrics->>'views')::bigint, 0)) AS views
      FROM content_plan_items i JOIN content_item_stats s ON s.organization_id = i.organization_id AND s.item_id = i.id
      WHERE s.day >= :since AND i.channel = ANY(:channels) GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 20"""),
                                       {"since": since, "channels": list(channels)})]


def _first_match(label, texts):
    """Index of the first text that names `label` (case-insensitive), or None."""
    needle = _norm(label)
    if not needle:
        return None
    word = re.compile(r"(?<!\w)" + re.escape(needle) + r"(?!\w)")
    return next((n for n, t in enumerate(texts) if word.search(_norm(t))), None)


def _norm(value):
    return " ".join((value or "").lower().split())


def topup_items(first, today, channels, keywords, products, best, used, count, videos=(), own=None):
    """`count` extra items from tomorrow to the month's end, channels in turn; topics: those the most viewed items named
    first (`best`), then best sellers, then search terms; topics already topped up this month (named in `used`, the
    texts of those items) last. A video keeps away from the `videos` planned around it (content_plan.pick_video) and
    takes another angle. [] when no day is left. Website/Facebook items carry no product (schema), only the
    topic text and, for a search term, the keyword."""
    last = kpis.last_day(first)
    days = [today + timedelta(days=n) for n in range(1, (last - today).days + 1)]
    if own is not None:  # a day the app fills on every one of these channels is no place for another post
        days = [d for d in days if any(own.clash(ch, d) is None for ch in channels)]
        used = set(used) | own.topics
    if not days or count <= 0:
        return []
    pool = [("p", p) for p in products] + [("kw", k) for k in keywords]

    def order(entry):
        hit = _first_match(entry[1], best)
        return (_first_match(entry[1], list(used)) is not None, hit if hit is not None else len(best))

    pool.sort(key=order)
    pool = pool or [("g", None)]
    items, videos = [], list(videos)
    for n, day in enumerate(content_plan.spread(days, min(count, len(days)))):
        turns = [channels[(n + k) % len(channels)] for k in range(len(channels))]
        channel = next((ch for ch in turns if own is None or own.clash(ch, day) is None), turns[0])
        kind, label = pool[n % len(pool)]
        item = {"planned_on": day, "channel": channel, "keyword": label if kind == "kw" else None}
        if kind == "g":
            item["topic"] = content_plan.GENERIC.get(channel, "Bài giới thiệu cửa hàng và dịch vụ")
        elif channel == "video":
            turn = n % len(pool)
            item = content_plan.pick_video(pool[turn:] + pool[:turn], day, videos, in_order=True)
        elif channel == "zalo_oa":
            item |= content_plan._post_texts(channel, kind, label)
        else:
            item["topic"] = f"Giới thiệu sản phẩm: {label}" if kind == "p" else f"Bài về từ khóa: {label}"
        item["topic"] = (TOPUP_PREFIX + item["topic"])[:content_plan.TOPIC_CHARS]
        items.append(item)
    return items


def run_topup(engine, org, now=None):
    """Add extra content plan items when the marketing inquiries KPI is behind (ONE-193; ONE-184 drafted a campaign
    brief instead). Returns the summary or None."""
    owner, tz = _owner(engine, org)
    if owner is None:
        return None
    local = (now or datetime.now(ZoneInfo(tz))).astimezone(ZoneInfo(tz))
    today = local.date()
    monday = today - timedelta(days=today.weekday())
    if today.weekday() < TOPUP_WEEKDAY or (today.weekday() == TOPUP_WEEKDAY and local.hour < TOPUP_HOUR):
        return None
    if _done(engine, org, "topup", monday):
        return None
    first = today.replace(day=1)
    if today.day < TOPUP_MIN_ELAPSED:
        return None
    with biz_metrics.snapshot_transaction(engine, TenantContext(org)) as c:
        view = kpis.build(c, org, first, today)
    k = next((x for x in view["kpis"] if x["key"] == "marketing.inquiries"), None)
    if k is None or k["status"] != "behind" or k["projected"] is None:
        return None
    shortfall = k["target"] - k["projected"]
    keywords, products, _today = content_plan.topic_sources(engine, org)
    with tenant_transaction(engine, TenantContext(org)) as c:
        present = set(c.execute(text("""SELECT DISTINCT channel FROM content_plan_items WHERE month = :m
          AND status <> 'skipped'"""), {"m": first}).scalars())
        plan_id = action_plans.start(c, org, "topup", monday,
                                     min(monday + timedelta(days=7 + TOPUP_WEEKDAY - 1), kpis.last_day(first)))
        if plan_id is None:
            return None
        # ONE-214: a channel already posting every day gets no second post a day.
        daily = set(c.execute(text("""SELECT channel FROM content_plan_items WHERE month = :m AND status <> 'skipped'
          AND planned_on > :t AND channel = ANY(:ch) GROUP BY channel HAVING count(DISTINCT planned_on) >= :days"""),
                              {"m": first, "t": today, "ch": list(content_plan.DAILY_CHANNELS),
                               "days": max(1, (kpis.last_day(first) - today).days)}).scalars())
        channels = [ch for ch in TOPUP_CHANNELS if ch in present and ch not in daily] or [TOPUP_CHANNELS[0]]
        own = app_schedule.ahead(c)  # ONE-240
        channels = [ch for ch in channels if ch not in own.off]
        used = set(c.execute(text("""SELECT topic FROM content_plan_items WHERE month = :m AND topic LIKE :prefix"""),
                             {"m": first, "prefix": TOPUP_PREFIX + "%"}).scalars())
        best = learned(c, today - timedelta(days=LEARN_DAYS), channels)
        count = min(TOPUP_MAX_ITEMS, -(-shortfall // TOPUP_PER_ITEM))
        items = topup_items(first, today, channels, keywords, products, best, used, count,
                            content_plan.video_uses(c, first), own) if channels else []
        ids = content_plan.add_items(c, org, first, items, user_id=owner, source="topup", plan_id=plan_id)
        action_plans.close_if_empty(c, plan_id)
        summary = {"week": monday.isoformat(), "target": k["target"], "projected": k["projected"],
                   "actual": k["actual"], "shortfall": shortfall, "content_items": len(ids),
                   "channels": sorted({i["channel"] for i in items})}
        note = (f"Khách hỏi tháng này dự phóng {k['projected']}/{k['target']} (thiếu {shortfall}). "
                + (f"ONE đề xuất thêm {len(ids)} mục nội dung từ {items[0]['planned_on']:%d/%m} đến "
                   f"{items[-1]['planned_on']:%d/%m} (" + ", ".join(
                       f"{sum(1 for i in items if i['channel'] == ch)} {CHANNEL_VI.get(ch, ch)}"
                       for ch in summary["channels"]) + "), chủ đề xem nhiều trước. CHỜ ANH DUYỆT ở trang Kế hoạch "
                   "chờ duyệt; chưa duyệt thì app Marketing chưa nhận, quá hạn thì bỏ."
                   if ids else "Không còn chỗ thêm bài: tháng hết ngày trống, hoặc app đã tự xếp kín hay tắt nhận bài ONE."))
        case_id, _created = cases.open_case(c, org, TOPUP_PLAN, title=f"Giao bù: khách hỏi chậm (tuần {monday:%d/%m})",
                                            assignee_type="user", assignee_id=owner, subject_type=SUBJECT,
                                            subject_ref=str(plan_id), note=note[:1000])
        inserted = c.execute(text("""INSERT INTO auto_plans(id, organization_id, kind, period_start, summary, case_id)
          VALUES (:id, :org, 'topup', :p, CAST(:s AS jsonb), :case) ON CONFLICT DO NOTHING RETURNING id"""),
                             {"id": plan_id, "org": org, "p": monday, "s": json.dumps(summary, sort_keys=True),
                              "case": case_id}).scalar()
        if inserted is None:
            raise RuntimeError("top-up made twice")
        audit.record(c, org, "auto_plan.topup", actor_type="system", target_type="auto_plan", target_id=plan_id,
                     metadata=summary)
    return summary


def organizations(engine):
    with engine.connect() as conn:
        return conn.execute(text("SELECT organization_id FROM auto_plan_organizations()")).scalars().all()

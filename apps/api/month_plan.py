"""ONE-183: ONE draws up next month's plan by itself (DATA-CONTRACT §118).

The loop (Founder 19/12/2026): ONE hands work to the apps, they report back, ONE analyses and hands out the next work;
at the start of each month ONE draws up the plan. From PLAN_DAY of a month (Asia/Ho_Chi_Minh, the business profile's
time zone), once per organization and month (auto_plans), for the next month:

1. Targets: with the owner's goals for that month, the CEO split runs (kpis.split, then each person's sales share,
   staff_targets.split), as the owner's "Chia chỉ tiêu" button does; targets the owner set by hand are kept. Without
   goals nothing is invented: money goals are the owner's decision; the plan asks him to set them.
2. Content: when the month has no content plan, one is made at the cadence of the last plan a person made
   (posts per week per channel, read from its audit event), with the same topics a person would get.
3. Work for the apps: for each active app that may read briefs and has no brief starting in that month, up to
   app_briefs.SUGGESTIONS draft briefs from the suggestions (best sellers, search terms), the marketing inquiries
   target shared among them. Drafts only: the owner reads and sends them (a brief with a budget is the owner's).
4. One "Duyệt kế hoạch tháng" case for the owner with what was done and what is missing.

Each Monday from WEEK_HOUR (same time zone), once per organization and week (auto_plans kind "week"), ONE breaks the
month into the week's work and opens one "Việc tuần này" case for the owner:
- for each flow KPI with a target that is not reached yet: what is left, and the share of it this week should bring
  (left x days of this week still in the month / days left in the month);
- the content items planned this week, by channel;
- the work handed to each app that runs this week (sent or accepted briefs), and the drafts still waiting to be sent;
- how many open cases fall due this week.

ONE-184 (DATA-CONTRACT §119), from Wednesday TOPUP_HOUR, at most once a week: when the month's marketing inquiries KPI
is behind (projected below target) and the month is past its TOPUP_MIN_ELAPSED-th day, ONE drafts one extra brief
for the active apps that may read briefs ("giao bù"): the shortfall (target - projected) shared evenly over them, from today to the end of the month (at least TOPUP_MIN_DAYS), topic = the
first suggestion not already briefed this month, ranked by what ONE-181's verdicts taught: topics of briefs that met
their goal first, topics of briefs that missed it in the last LEARN_DAYS last. A draft only; one "Giao bù" case.

Internal only: nothing is sent outside, no model is called; figures and counts only in the summary.
"""
import json
from datetime import date, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import app_briefs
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
TOPUP_WEEKDAY = 2  # Wednesday: the first half of the week shows whether the month is on track
TOPUP_HOUR = 9
TOPUP_MIN_DAYS = 7
TOPUP_MIN_ELAPSED = 7  # the month's projection is too noisy before its 7th day (review #389 L1)
LEARN_DAYS = 90
CHANNEL_VI = {"wordpress": "bài web", "facebook_page": "bài Facebook", "video": "video", "zalo_oa": "bài Zalo OA"}
PROCESS_KEY = "month_plan"
SUBJECT = "auto_plan"

MONTH_PLAN = processes.register(Process(
    key=PROCESS_KEY, version=1, title="Duyệt kế hoạch tháng", outcomes=("completed", "not_needed"),
    steps=(
        Step("review", "Chủ xem kế hoạch tháng sau, gửi yêu cầu cho app, sửa chỉ tiêu nếu cần", "owner", "person",
             timedelta(days=4), (DONE,)),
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
        Step("review", "Chủ xem yêu cầu giao bù, gửi cho app hoặc bỏ", "owner", "person", timedelta(days=2), (DONE,)),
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
    meta = c.scalar(text("""SELECT metadata FROM audit_events WHERE action = 'content_plan.create'
      AND actor_type = 'user' ORDER BY created_at DESC, id DESC LIMIT 1"""))
    if not isinstance(meta, dict):
        return None
    cadence = {}
    for key in content_plan.CADENCE:
        value = meta.get(key, 0)
        cadence[key] = value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 50 else 0
    plan_keys = ("web_per_week", "facebook_per_week", "video_per_week", "oa_per_week")
    return cadence if any(cadence[k] for k in plan_keys) else None


def _targets(engine, org, owner, month, tz):
    with tenant_transaction(engine, TenantContext(org)) as c:
        if not kpis.goals_of(c, month):
            return {"goals": "missing"}
    with biz_metrics.snapshot_transaction(engine, TenantContext(org)) as c:
        base = kpis.baseline(c, org, month)
        sellers = staff_targets.history(c, month, tz)
    with tenant_transaction(engine, TenantContext(org)) as c:
        written, kept, missing = kpis.split(c, org, month, base, actor_id=owner, auto=True)
        staff_targets.split(c, org, month, sellers, actor_id=owner, auto=True)
    return {"goals": "set", "targets_written": len(written), "targets_kept": len(kept),
            "targets_missing": [m["kpi"] for m in missing]}


def _content(engine, org, owner, month, keywords, products, today):
    with tenant_transaction(engine, TenantContext(org)) as c:
        if c.scalar(text("SELECT EXISTS(SELECT 1 FROM content_plan_items WHERE month=:m)"), {"m": month}):
            return {"content": "exists"}
        cadence = last_cadence(c)
        if cadence is None:
            return {"content": "no_cadence"}
        items = content_plan.build_items(month, today, cadence["web_per_week"], cadence["facebook_per_week"], keywords,
                                         products, cadence["video_per_week"], cadence["oa_per_week"],
                                         cadence["oa_broadcasts"])
        if not items or not content_plan.insert_plan(c, org, month, items, cadence, len(keywords), len(products),
                                                     user_id=owner, auto=True):
            return {"content": "exists" if items else "no_items"}
        return {"content": "made", "content_items": len(items)}


def _briefs(engine, org, owner, month, keywords, products, today):
    made = []
    with tenant_transaction(engine, TenantContext(org)) as c:
        target = kpis.targets_of(c, month).get("marketing.inquiries")
        suggestions = app_briefs.suggestions(keywords, products, month, today, target["target"] if target else 0)
        apps = c.execute(text("""SELECT a.id FROM connected_apps a WHERE a.status = 'active'
          AND 'briefs.read' = ANY(a.scopes) AND NOT EXISTS (SELECT 1 FROM app_briefs b WHERE b.app_id = a.id
            AND b.start_on >= :m AND b.start_on < :next AND b.status <> 'cancelled')
          ORDER BY a.created_at, a.id"""), {"m": month, "next": kpis.add_months(month, 1)}).scalars().all()
        for app_id in apps:
            for s in suggestions:
                data = s | {"start_on": date.fromisoformat(s["start_on"]), "due_on": date.fromisoformat(s["due_on"])}
                made.append(app_briefs.create(c, org, app_id, data, user_id=owner)["id"])
    return {"brief_drafts": len(made), "apps": len(apps) if suggestions else 0}


def summary_text(month, s):
    lines = [f"Kế hoạch tháng {month.month:02d}/{month.year} ONE đã lập:"]
    if s.get("goals") == "missing":
        lines.append("- Chưa có mục tiêu tháng này: anh đặt ở trang Mục tiêu & KPI rồi bấm Chia chỉ tiêu.")
    else:
        lines.append(f"- Đã chia chỉ tiêu: {s.get('targets_written', 0)} chỉ tiêu theo công thức, "
                     f"giữ {s.get('targets_kept', 0)} chỉ tiêu anh đặt tay.")
        if s.get("targets_missing"):
            lines.append(f"- Chưa chia được {len(s['targets_missing'])} chỉ tiêu (thiếu số liệu cũ), anh đặt tay.")
    content = s.get("content")
    lines.append({"made": f"- Đã lập lịch nội dung: {s.get('content_items', 0)} mục, cùng nhịp tháng trước.",
                  "exists": "- Lịch nội dung tháng này đã có, giữ nguyên.",
                  "no_cadence": "- Chưa lập lịch nội dung: chưa có lịch tháng trước để theo nhịp."}.get(
                      content, "- Chưa lập lịch nội dung: không còn ngày trống."))
    if s.get("brief_drafts"):
        lines.append(f"- Đã soạn {s['brief_drafts']} yêu cầu chiến dịch NHÁP cho app: anh xem và bấm Gửi ở trang "
                     "Giao việc cho app.")
    else:
        lines.append("- Không soạn thêm yêu cầu cho app (app đã có yêu cầu tháng này, hoặc chưa có gợi ý).")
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
    summary |= _targets(engine, org, owner, month, tz)
    keywords, products, _today = content_plan.topic_sources(engine, org)
    summary |= _content(engine, org, owner, month, keywords, products, today)
    summary |= _briefs(engine, org, owner, month, keywords, products, today)
    with tenant_transaction(engine, TenantContext(org)) as c:
        plan_id = uuid4()
        title = f"Duyệt kế hoạch tháng {month.month:02d}/{month.year}"
        case_id, _created = cases.open_case(c, org, MONTH_PLAN, title=title, assignee_type="user", assignee_id=owner,
                                            subject_type=SUBJECT, subject_ref=str(plan_id),
                                            note=summary_text(month, summary))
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


TOPUP_PREFIX = "giao bù: "


def _norm(value):
    return " ".join((value or "").lower().split()).removeprefix(TOPUP_PREFIX)


def rank(suggestions, past):
    """Suggestions reordered by past verdicts: topics (products, else title) of briefs that met first, missed last;
    suggestions already briefed this month (same title) are dropped. `past`: [{title, products, outcome, this_month}]."""
    used = {_norm(p["title"]) for p in past if p["this_month"]}
    score = {}
    for p in past:
        if p["outcome"] is None:
            continue
        value = {"met": 2, "partly": 1, "missed": -1}.get(p["outcome"], 0)
        for key in {_norm(p["products"]), _norm(p["title"])} - {""}:
            score[key] = max(score.get(key, value), value)

    def weight(s):
        return score.get(_norm(s["products"]), score.get(_norm(s["title"]), 0))

    fresh = [s for s in suggestions if _norm(s["title"]) not in used]
    return sorted(fresh, key=lambda s: -weight(s))


def split_goal(total, n):
    """`total` shared over `n` apps as evenly as possible, the first apps taking the remainder."""
    base, extra = divmod(max(total, 0), n)
    return [base + (1 if i < extra else 0) for i in range(n)]


def run_topup(engine, org, now=None):
    """Draft one extra brief per app when the marketing inquiries KPI is behind. Returns the summary or None."""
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
    month_end = kpis.last_day(first)
    due = max(month_end, today + timedelta(days=TOPUP_MIN_DAYS - 1))
    keywords, products, _today = content_plan.topic_sources(engine, org)
    with tenant_transaction(engine, TenantContext(org)) as c:
        past = [dict(r) | {"this_month": r["start_on"] >= first} for r in c.execute(text("""SELECT title, products,
            outcome, start_on FROM app_briefs WHERE status <> 'cancelled'
            AND (start_on >= :first OR (outcome IS NOT NULL AND outcome_at >= now() - make_interval(days => :d)))"""),
            {"first": first, "d": LEARN_DAYS}).mappings()]
        options = rank(app_briefs.suggestions(keywords, products, first, today, shortfall), past)
        apps = c.execute(text("""SELECT id FROM connected_apps WHERE status = 'active' AND 'briefs.read' = ANY(scopes)
          ORDER BY created_at, id""")).scalars().all()
        made = []
        pick = None
        if options and apps:
            pick = options[0] | {"title": f"Giao bù: {options[0]['title']}"[:app_briefs.MAX_TITLE],
                                 "start_on": today, "due_on": due}
            for app_id, goal in zip(apps, split_goal(min(shortfall, app_briefs.MAX_GOAL * len(apps)), len(apps)),
                                    strict=True):
                if goal > 0:  # the shortfall is shared, not given whole to every app (review #389 L2)
                    made.append(app_briefs.create(c, org, app_id, pick | {"goal_inquiries": goal}, user_id=owner)["id"])
        summary = {"week": monday.isoformat(), "target": k["target"], "projected": k["projected"],
                   "actual": k["actual"], "shortfall": shortfall, "brief_drafts": len(made)}
        plan_id = uuid4()
        note = (f"Khách hỏi tháng này dự phóng {k['projected']}/{k['target']} (thiếu {shortfall}). "
                + (f"ONE đã soạn {len(made)} yêu cầu NHÁP \"{pick['title']}\" (tổng mục tiêu "
                   f"{min(shortfall, app_briefs.MAX_GOAL * len(apps))} khách hỏi, chia đều cho các app, đến "
                   f"{due:%d/%m}): anh xem và bấm Gửi ở trang Giao việc cho app."
                   if made else "Chưa có chủ đề gợi ý mới hoặc chưa có app nhận việc: anh tự giao thêm."))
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

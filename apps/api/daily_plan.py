"""ONE-192: the day plan (DATA-CONTRACT §124).

Founder 19/12/2026: besides the month plan, at the end of each day ONE sums up what the apps reported, plans the next
day, the CEO splits the work among the departments, and ONE follows the results and adjusts every day. The owner
chose that the CEO's Việc are created without waiting for him (internal work only; he edits them afterwards). Anything
sent outside or that spends money still waits for his approval, as before. Since ONE-193 the day plan writes no
campaign brief for an app at all (the app takes the content plan).

Every evening from EVENING_HOUR (business time zone), once per organization and day (auto_plans kind "day", period =
tomorrow):
1. Closes earlier day plans whose Việc are all finished (accepted when one was done, else cancelled), and earlier day
   plans that never got a Việc (cancelled), so they do not pile up in the owner's review list.
2. Counts today's facts by code: Việc done/late/opened today, the content plan's day (plan_daily: planned, posted by
   the app, late, views, inquiries), KPIs behind with what tomorrow needs to stay on track, tomorrow's content items and
   Việc due, overdue Việc by department, and how the plan of today went (its open Việc are carried over by name).
3. Writes them as the `result` of an owner request "Kế hoạch ngày DD/MM" due tomorrow, made in the owner's name, and
   asks the CEO agent to propose the split (request_plan.py, ONE-189). No CEO agent or no budget: the request stays
   without Việc and the summary says why.
Every worker pass, `apply` turns the CEO's latest proposal of an open day plan that has no Việc yet into Việc (owner_requests._add_items),
due tomorrow at the request deadline hour. Later rounds stay with the owner. The fake model's sample proposal is never
applied (local runs without a model would otherwise create a sample Việc every day).
The morning brief reads `status` for today's and yesterday's plan.
"""
import json
import logging
from datetime import datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import audit
import biz_metrics
import kpis
import month_plan
import owner_requests
import plan_daily
import processes
import request_plan
import support
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

LOGGER = logging.getLogger("one.daily_plan")
EVENING_HOUR = 20
KIND = "day"
MAX_CARRY = 10
MAX_RESULT = 2000
CLOSE_NOTE = "ONE tự đóng kế hoạch ngày: mọi Việc đã kết thúc."
EMPTY_NOTE = "ONE tự đóng kế hoạch ngày: không có Việc nào được chia."
CEO_VI = {"asked": "CEO đang chia việc", "no_ceo": "chưa có agent CEO hoạt động: anh tự chia ở trang Giao việc",
          "budget": "agent CEO hết hạn mức chi phí: anh tự chia ở trang Giao việc",
          "planning": "CEO đang chia việc", "too_many": "đã hỏi CEO quá nhiều lần"}
_SAMPLE_RATIONALE = json.loads(request_plan.synthetic_plan())["rationale"]


def title_of(day):
    return f"Kế hoạch ngày {day:%d/%m}"


def _plan(c, day):
    """(auto plan row, request id) of the day plan for `day`, or (None, None)."""
    row = c.execute(text("SELECT id, summary FROM auto_plans WHERE kind = :k AND period_start = :d"),
                    {"k": KIND, "d": day}).mappings().first()
    if row is None:
        return None, None
    try:
        return row, UUID(str(row["summary"].get("request_id")))
    except (TypeError, ValueError, AttributeError):
        return row, None


def tomorrow_needs(view, tomorrow):
    """[{title, unit, left, day}] for the flow KPIs still short of the month's target: what tomorrow must bring to stay
    on track (left spread evenly over the days left from tomorrow, rounded up). [] when tomorrow is a new month."""
    today = datetime.fromisoformat(view["today"]).date()
    if tomorrow.month != today.month:
        return []
    days_left = (kpis.last_day(today.replace(day=1)) - tomorrow).days + 1
    out = []
    for k in view["kpis"]:
        if k["kind"] != "flow" or k["better"] != "higher" or not k["target"] or k["actual"] is None:
            continue
        left = k["target"] - k["actual"]
        if left > 0:
            out.append({"key": k["key"], "title": k["title"], "unit": k["unit"], "left": left,
                        "day": -(-left // days_left)})
    return out


def _by_department(c, where, params):
    return {r.department: int(r.n) for r in c.execute(text(f"""SELECT department, count(*) AS n FROM cases
      WHERE status = 'open' AND {where} GROUP BY department ORDER BY department"""), params)}


def facts(c, org, today, tomorrow, tz):
    """Today's results and tomorrow's work, counted by code (read-only, call inside a snapshot)."""
    start = datetime.combine(today, datetime.min.time(), ZoneInfo(tz))
    t_start, t_end = start + timedelta(days=1), start + timedelta(days=2)
    row = c.execute(text("""SELECT count(*) FILTER (WHERE kind = 'closed') AS closed,
        count(*) FILTER (WHERE kind = 'closed' AND due_at IS NOT NULL AND created_at > due_at) AS closed_late,
        count(*) FILTER (WHERE kind = 'created') AS opened
      FROM case_events WHERE created_at >= :s AND created_at < :e"""), {"s": start, "e": t_start}).mappings().one()
    view = kpis.build(c, org, today.replace(day=1), today)
    out = {"today": today.isoformat(), "tomorrow": tomorrow.isoformat(),
           "cases": {k: int(v) for k, v in row.items()},
           "content": plan_daily.yesterday(c, tomorrow),  # the content plan's day that ends now
           "needs": tomorrow_needs(view, tomorrow),
           "content_tomorrow": {r.channel: int(r.n) for r in c.execute(text("""SELECT channel, count(*) AS n
             FROM content_plan_items WHERE planned_on = :t AND status = 'planned' GROUP BY channel"""), {"t": tomorrow})},
           "due_tomorrow": _by_department(c, "step_due_at >= :s AND step_due_at < :e", {"s": t_start, "e": t_end}),
           "overdue": _by_department(c, "step_due_at < now()", {}),
           "unassigned": int(c.scalar(text("SELECT count(*) FROM cases WHERE status = 'open' AND assignee_type IS NULL")))}
    _row, request_id = _plan(c, today)
    out["plan_today"] = status_of(c, request_id) if request_id else None
    # Open Việc of every open day plan up to today, not only today's (review #403 I2): older ones are carried too.
    out["carry"] = [r.title for r in c.execute(text("""SELECT k.title FROM auto_plans p
        JOIN request_items i ON i.organization_id = p.organization_id
          AND i.request_id = CAST(p.summary->>'request_id' AS uuid)
        JOIN owner_requests r ON r.organization_id = i.organization_id AND r.id = i.request_id
        JOIN cases k ON k.organization_id = i.organization_id AND k.id = i.case_id
      WHERE p.kind = :k AND p.period_start <= :today AND r.status = 'open' AND k.status = 'open'
      ORDER BY k.step_due_at NULLS LAST, k.id LIMIT :n"""), {"k": KIND, "today": today, "n": MAX_CARRY})]
    return out


def _depts(counts):
    return ", ".join(f"{processes.DEPARTMENT_NAMES.get(d, d)} {n}" for d, n in sorted(counts.items(), key=lambda x: (-x[1], x[0])))


def result_text(f):
    """What the CEO reads (and the owner sees on the request): figures and internal Việc titles only."""
    tomorrow = datetime.fromisoformat(f["tomorrow"]).date()
    lines = [(f"Lập kế hoạch làm việc cho ngày {tomorrow:%d/%m} từ kết quả hôm nay. Chia việc cho các phòng ban, "
              "ưu tiên chỉ tiêu đang chậm và Việc còn dở; không lặp Việc đang mở.")]
    c = f["cases"]
    lines.append(f"Hôm nay: xong {c['closed']} Việc ({c['closed_late']} trễ hạn), mở mới {c['opened']}.")
    plan = f.get("plan_today")
    if plan:
        lines.append(f"Kế hoạch hôm nay: {plan['done']}/{plan['total']} Việc xong, {plan['open']} còn mở, "
                     f"{plan['overdue']} quá hạn.")
    ct = f["content"]
    lines.append(f"Nội dung hôm nay: kế hoạch {ct['planned']} bài, app đã đăng {ct['posted']}, {ct['late']} bài trễ "
                 f"đang mở Việc, +{ct['views']} lượt xem, {ct['inquiries']} khách hỏi.")
    if f["needs"]:
        lines.append("Chỉ tiêu tháng đang thiếu (ngày mai cần để kịp tháng):")
        lines += [f"- {n['title']}: còn thiếu {month_plan._figure(n['unit'], n['left'])}, ngày mai cần "
                  f"{month_plan._figure(n['unit'], n['day'])}" for n in f["needs"][:6]]
    if f["content_tomorrow"]:
        lines.append("Nội dung ngày mai: " + ", ".join(f"{n} {month_plan.CHANNEL_VI.get(ch, ch)}"
                                                       for ch, n in sorted(f["content_tomorrow"].items())) + ".")
    if f["due_tomorrow"]:
        lines.append("Việc tới hạn ngày mai theo phòng: " + _depts(f["due_tomorrow"]) + ".")
    if f["overdue"]:
        lines.append("Việc quá hạn theo phòng: " + _depts(f["overdue"]) + ".")
    if f["unassigned"]:
        lines.append(f"{f['unassigned']} Việc chưa có người phụ trách.")
    if f["carry"]:
        lines.append("Việc của kế hoạch hôm nay còn mở (làm tiếp, không tạo trùng):")
        lines += [f"- {t[:120]}" for t in f["carry"]]
    return "\n".join(lines)[:MAX_RESULT]


def status_of(c, request_id):
    """{request_id, status, total, open, done, overdue} of a day plan's request."""
    r = c.execute(text("SELECT status FROM owner_requests WHERE id = :id"), {"id": request_id}).first()
    if r is None:
        return None
    n = owner_requests._counts(c, request_id).get(request_id, {"total": 0, "open": 0, "done": 0, "overdue": 0})
    return {"request_id": str(request_id), "status": r.status} | n


def status(conn, day):
    """The morning brief's view: today's plan (made last evening) and yesterday's plan, or None each."""
    out = {}
    for key, d in (("today", day), ("yesterday", day - timedelta(days=1))):
        row, request_id = _plan(conn, d)
        s = status_of(conn, request_id) if request_id else None
        if s is not None:
            s["ceo"] = row["summary"].get("ceo")
        out[key] = s
    return out


def status_lines(s):
    """Lines of the Zalo morning text ([] when there is no day plan)."""
    lines = []
    if s and s.get("today"):
        t = s["today"]
        if t["total"]:
            lines.append(f"Kế hoạch hôm nay: {t['total']} Việc CEO đã chia")
        else:
            lines.append("Kế hoạch hôm nay: " + CEO_VI.get(t.get("ceo"), "chưa chia Việc"))
    if s and s.get("yesterday") and s["yesterday"]["total"]:
        y = s["yesterday"]
        line = f"Kế hoạch hôm qua: {y['done']}/{y['total']} Việc xong"
        if y["open"]:
            line += f", {y['open']} còn mở"
        if y["overdue"]:
            line += f" ({y['overdue']} quá hạn)"
        lines.append(line)
    return lines


def _close_finished(c, org, today):
    """Close earlier day plans (period up to today) that are finished or never got a Việc. Returns how many."""
    rows = c.execute(text("""SELECT r.id FROM auto_plans p JOIN owner_requests r
        ON r.organization_id = p.organization_id AND r.id = CAST(p.summary->>'request_id' AS uuid)
      WHERE p.kind = :k AND p.period_start <= :today AND r.status = 'open' ORDER BY p.period_start
      FOR UPDATE OF r"""), {"k": KIND, "today": today}).scalars().all()
    closed = 0
    for request_id in rows:
        n = owner_requests._counts(c, request_id).get(request_id, {"total": 0, "open": 0, "done": 0})
        if n["open"]:
            continue
        verdict, note = ("accepted", CLOSE_NOTE) if n["done"] else ("cancelled", CLOSE_NOTE if n["total"] else EMPTY_NOTE)
        c.execute(text("""UPDATE owner_requests SET status = :s, decision_note = :note, decided_at = now(),
            updated_at = now(), version = version + 1 WHERE id = :id AND status = 'open'"""),
                  {"s": verdict, "note": note, "id": request_id})
        audit.record(c, org, f"request.{'accept' if verdict == 'accepted' else 'cancel'}", actor_type="system",
                     target_type="owner_request", target_id=request_id, metadata={"source": "day_plan",
                                                                                  "items": n["total"]})
        closed += 1
    return closed


def close_finished(engine, org, now=None):
    """ONE-243: while the day plan is switched off, plans of days that are over still close when finished or empty.
    Today's plan is left alone (review #502): the owner may still split it by hand. Returns how many."""
    with tenant_transaction(engine, TenantContext(org)) as c:
        tz = biz_metrics._timezone(c)
        today = (now or datetime.now(ZoneInfo(tz))).astimezone(ZoneInfo(tz)).date()
        return _close_finished(c, org, today - timedelta(days=1))


def run_evening(engine, org, now=None):
    """Plan tomorrow once a day from EVENING_HOUR. Returns the summary or None."""
    owner, tz = month_plan._owner(engine, org)
    if owner is None:
        return None
    local = (now or datetime.now(ZoneInfo(tz))).astimezone(ZoneInfo(tz))
    today = local.date()
    tomorrow = today + timedelta(days=1)
    if local.hour < EVENING_HOUR or month_plan._done(engine, org, KIND, tomorrow):
        return None
    with biz_metrics.snapshot_transaction(engine, TenantContext(org)) as c:
        f = facts(c, org, today, tomorrow, tz)
    result, _hits = support.mask(result_text(f))
    with tenant_transaction(engine, TenantContext(org)) as c:
        closed = _close_finished(c, org, today)
        request_id = request_plan.new_request_id()
        c.execute(text("""INSERT INTO owner_requests(id, organization_id, title, result, due_on, created_by)
          VALUES (:id, :org, :title, :result, :due, :by)"""),
                  {"id": request_id, "org": org, "title": title_of(tomorrow), "result": result[:MAX_RESULT],
                   "due": tomorrow, "by": owner})
        audit.record(c, org, "request.create", actor_type="system", target_type="owner_request", target_id=request_id,
                     metadata={"source": "day_plan", "items": 0, "due_on": tomorrow.isoformat(), "ceo_plan": True})
        try:
            task_id, ceo = owner_requests._start_plan(c, org, request_id, owner), "asked"
        except HTTPException as error:
            task_id, ceo = None, str(error.detail)
        summary = {"day": tomorrow.isoformat(), "request_id": str(request_id), "ceo": ceo, "task_id": task_id,
                   "closed": closed, "needs": len(f["needs"]), "carry": len(f["carry"]),
                   "content_tomorrow": sum(f["content_tomorrow"].values()), "cases": f["cases"],
                   "content": {k: f["content"][k] for k in ("planned", "posted", "late", "views", "inquiries")}}
        plan_id = uuid4()
        inserted = c.execute(text("""INSERT INTO auto_plans(id, organization_id, kind, period_start, summary)
          VALUES (:id, :org, :k, :p, CAST(:s AS jsonb)) ON CONFLICT DO NOTHING RETURNING id"""),
                             {"id": plan_id, "org": org, "k": KIND, "p": tomorrow,
                              "s": json.dumps(summary, sort_keys=True, ensure_ascii=False)}).scalar()
        if inserted is None:
            raise RuntimeError("day plan made twice")
        audit.record(c, org, "auto_plan.day", actor_type="system", target_type="auto_plan", target_id=plan_id,
                     metadata={"day": summary["day"], "ceo": ceo, "closed": closed, "needs": summary["needs"],
                               "carry": summary["carry"]})
    return summary


def _items(proposal):
    items = []
    for i in proposal.get("items") or []:
        try:
            # ONE-193: the day plan never drafts a campaign brief for an app (the app takes the content plan instead)
            items.append(owner_requests.Item(department=i["department"], title=str(i["title"])[:200],
                                             ai=i.get("ai") is True, why=str(i.get("why") or "")[:300]))
        except (ValidationError, KeyError, TypeError):
            continue
    return items[:owner_requests.MAX_ITEMS]


def apply(engine, org, now=None):
    """Create the Việc of the CEO's latest proposal (none taken yet) for each open day plan from today on. Returns how many Việc."""
    with tenant_transaction(engine, TenantContext(org)) as c:
        tz = biz_metrics._timezone(c)
        today = (now or datetime.now(ZoneInfo(tz))).astimezone(ZoneInfo(tz)).date()
        waiting = c.execute(text("""SELECT r.id FROM auto_plans p JOIN owner_requests r
            ON r.organization_id = p.organization_id AND r.id = CAST(p.summary->>'request_id' AS uuid)
          WHERE p.kind = :k AND p.period_start >= :today AND r.status = 'open'
            AND NOT EXISTS (SELECT 1 FROM request_items i WHERE i.organization_id = r.organization_id
              AND i.request_id = r.id)
          ORDER BY p.period_start"""), {"k": KIND, "today": today}).scalars().all()
    made = 0
    for request_id in waiting:
        try:
            with tenant_transaction(engine, TenantContext(org)) as c:
                row = owner_requests._load(c, request_id, lock=True)
                if row["status"] != "open" or c.scalar(text("SELECT EXISTS (SELECT 1 FROM request_items WHERE "
                                                             "request_id = :id)"), {"id": request_id}):
                    continue
                proposal = request_plan.latest(c, request_id)
                if not proposal or proposal["used"] or proposal["rationale"] in (None, _SAMPLE_RATIONALE):
                    continue
                items = _items(proposal)
                if not items:
                    continue
                ids, _hits, briefs = owner_requests._add_items(c, org, request_id, row["rounds"], items,
                                                               owner_requests._due_at(row["due_on"], tz),
                                                               row["created_by"], row["title"])
                audit.record(c, org, "request.items", actor_type="system", target_type="owner_request",
                             target_id=request_id, metadata={"items": len(ids), "briefs": len(briefs),
                                                             "source": "day_plan"})
                made += len(ids)
        except HTTPException as error:  # e.g. a department nobody can take: the owner splits it by hand
            LOGGER.warning("day plan %s not applied: %s", request_id, error.detail)
            with tenant_transaction(engine, TenantContext(org)) as c:  # the owner sees why (review #403 I3), once
                if c.scalar(text("""SELECT EXISTS (SELECT 1 FROM audit_events WHERE action = 'auto_plan.day_not_applied'
                    AND target_id = :r)"""), {"r": request_id}):
                    continue
                audit.record(c, org, "auto_plan.day_not_applied", actor_type="system", target_type="owner_request",
                             target_id=request_id, metadata={"reason": str(error.detail)[:60]})
    return made

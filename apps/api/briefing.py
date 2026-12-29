"""The CEO's morning brief and end-of-day wrap-up (ONE-082, ADR-0007 C04 PR1; OPERATING-MODEL 3.1 steps 6 and 11).

Everything here is computed by code from one snapshot: the month's goals and KPIs (`kpis.build`), the cases
("Việc") and approvals. Next actions are fixed sentences chosen by rule, most urgent first. No model is called and
nothing is sent outside; the owner reads the brief on the web. A stored brief (`daily_briefs`) is never changed.

Morning (07:45 Vietnam time): three headline figures against the month's goals, KPIs behind target, cases waiting
for the owner (escalation 3), cases already raised to the CEO (escalation 2), other overdue cases, cases without
an assignee, cases still due later today per person or department, approvals waiting.
Evening (17:30): cases finished today and how many late, returned (declined), opened today, overdue still open,
and the list to carry over to tomorrow.
"""
import json
import logging
from datetime import date, datetime, time
from uuid import uuid4
from zoneinfo import ZoneInfo

import action_plans
import app_notes
import biz_metrics
import cases_api
import daily_plan
import effect_week
import kpis
import ledger
import one_billing
import plan_daily
import system_health
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

LOGGER = logging.getLogger("one.briefing")
TZ = "Asia/Ho_Chi_Minh"
KINDS = {"morning": time(7, 45), "evening": time(17, 30)}
MAX_LIST = 20
MAX_ACTIONS = 5
_DAY = f"""(CAST(:day AS date)::timestamp AT TIME ZONE '{TZ}')"""
_NEXT = f"""((CAST(:day AS date) + 1)::timestamp AT TIME ZONE '{TZ}')"""
_AFTER = f"""((CAST(:day AS date) + 2)::timestamp AT TIME ZONE '{TZ}')"""
ACTIONS = {
    "exceptions": "Có {n} Việc chờ anh/chị xử lý (quá hạn 3 lần): mở trang Việc, mục Chờ chủ.",
    "escalated": "Có {n} Việc đã báo CEO (quá hạn 2 lần): giao người khác hoặc dời hạn có lý do.",
    "unassigned": "Có {n} Việc chưa có người phụ trách: giao ở trang Việc (có thể chọn tự giao theo phòng).",
    "revenue_behind": "Doanh thu dự phóng thấp hơn mục tiêu tháng: giao Sales xem khách cũ đến hạn mua lại.",
    "debt_behind": "Công nợ quá hạn vượt mức anh/chị đặt: giao Finance/Sales soạn tin nhắc nợ để duyệt.",
    "no_goals": "Tháng này chưa có mục tiêu: đặt ở trang Mục tiêu & KPI để CEO chia chỉ tiêu cho các phòng.",
    "approvals": "Có {n} việc chờ duyệt: xem trang Chờ duyệt.",
    "plans": "Có {n} kế hoạch ONE chờ anh/chị duyệt mới giao cho app: trang Kế hoạch chờ duyệt.",
    "restock": "Có {n} đề xuất nhập hàng chờ anh/chị chốt số lượng: trang Duyệt buổi sáng.",
    "brief_drafts": "Có {n} yêu cầu nháp cho app chờ anh gửi: trang Giao việc cho app.",
    "overdue": "Có {n} Việc quá hạn: nhắc người phụ trách hoặc dời hạn.",
    # ONE-091: only in the ONE organization
    "one_leads_late": "Có {n} lead mới của ONE quá 24 giờ chưa trả lời: mở trang Lead ONE.",
    "one_overdue": "Có {n} hóa đơn khách ONE quá hạn chưa thu đủ: nhắc khách (Việc «Thu tiền khách ONE» tự mở sau 3 ngày quá hạn).",
    "one_drafts": "Có {n} hóa đơn nháp của ONE chưa phát hành: xem Sổ cái ONE.",
}


class BriefError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def now_vn():
    return datetime.now(ZoneInfo(TZ))


def _cases(conn, where, params, limit=MAX_LIST):
    rows = conn.execute(text(f"""SELECT {cases_api.CASE_COLUMNS} FROM cases c WHERE {where}
      ORDER BY c.escalation DESC, c.step_due_at NULLS LAST, c.updated_at DESC, c.id LIMIT :limit"""),
      params | {"limit": limit}).mappings().all()
    return [{"id": str(r["id"]), "title": r["title"], "department": r["department"],
             "assignee": r["assignee_label"], "assignee_type": r["assignee_type"], "step_due_at": r["step_due_at"],
             "escalation": r["escalation"], "overdue": bool(r["overdue"])} for r in rows]


def _count(conn, where, params=None):
    return int(conn.scalar(text(f"SELECT count(*) FROM cases c WHERE {where}"), params or {}))


def _headline(month_view):
    by_key = {k["key"]: k for k in month_view["kpis"]}
    pick = ("sales.revenue", "finance.receivables_overdue", "ceo.cases_overdue")
    return [{k: by_key[key][k] for k in ("key", "title", "unit", "actual", "projected", "target", "status")}
            for key in pick if key in by_key]


def _actions(facts):
    order = ["exceptions", "escalated", "plans", "one_leads_late", "one_overdue", "one_drafts", "unassigned", "revenue_behind",
             "debt_behind", "no_goals", "approvals", "restock", "brief_drafts", "overdue"]
    out = []
    for key in order:
        n = facts.get(key)
        if n:
            out.append({"key": key, "text": ACTIONS[key].format(n=n)})
    return out[:MAX_ACTIONS]


def morning(conn, org, day):
    month_view = kpis.build(conn, org, day.replace(day=1), day)
    p = {"day": day}
    exceptions = _cases(conn, "c.status = 'open' AND c.escalation >= 3", p)
    escalated = _cases(conn, "c.status = 'open' AND c.escalation = 2", p)
    overdue = _cases(conn, "c.status = 'open' AND c.step_due_at < now() AND c.escalation < 2", p)
    unassigned = _cases(conn, "c.status = 'open' AND c.assignee_type IS NULL", p)
    today = conn.execute(text(f"""SELECT c.department, c.assignee_type,
        CASE c.assignee_type WHEN 'user' THEN (SELECT d.display_name FROM org_member_directory() d WHERE d.user_id = c.assignee_id)
          WHEN 'agent' THEN (SELECT a.role_key FROM agents a WHERE a.id = c.assignee_id) END AS who, count(*) AS n
      FROM cases c WHERE c.status = 'open' AND c.step_due_at >= now() AND c.step_due_at < {_NEXT}
      GROUP BY 1, 2, 3 ORDER BY n DESC, 1, 3 NULLS LAST LIMIT 50"""), p).mappings().all()
    approvals = int(conn.scalar(text("SELECT count(*) FROM approvals WHERE status = 'pending'")))
    work = apps_today(conn, day)
    behind = [{k: x[k] for k in ("key", "title", "unit", "actual", "projected", "target")}
              for x in month_view["kpis"] if x["status"] == "behind"]
    counts = {"exceptions": _count(conn, "c.status = 'open' AND c.escalation >= 3"),
              "escalated": _count(conn, "c.status = 'open' AND c.escalation = 2"),
              "overdue": _count(conn, "c.status = 'open' AND c.step_due_at < now()"),
              "unassigned": _count(conn, "c.status = 'open' AND c.assignee_type IS NULL"),
              "open": _count(conn, "c.status = 'open'"), "approvals": approvals}
    behind_keys = {b["key"] for b in behind}
    facts = counts | {"revenue_behind": "sales.revenue" in behind_keys,
                      "debt_behind": "finance.receivables_overdue" in behind_keys,
                      "no_goals": all(g["target_minor"] is None for g in month_view["goals"]),
                      "brief_drafts": work["brief_drafts"], "plans": action_plans.waiting(conn),
                      "restock": _count(conn, "c.status = 'open' AND c.process_key = 'restock' AND c.step_key = 'decide'")}
    # ONE-091 (plan O6): the ONE organization also sees its own business (subscriptions, invoices, leads).
    one = one_billing.brief_facts(conn, day) if org is not None and org == ledger.house_org_id() else None
    if one is not None:
        facts |= {"one_leads_late": one["leads_new_late"], "one_overdue": one["overdue"], "one_drafts": one["drafts"]}
    return {
        "one": one,
        "headline": _headline(month_view), "month": month_view["month"],
        "days_elapsed": month_view["days_elapsed"], "days_in_month": month_view["days_in_month"],
        "behind": behind, "counts": counts,
        "exceptions": exceptions, "escalated": escalated, "overdue": overdue, "unassigned": unassigned,
        "today": [{"department": r["department"], "assignee_type": r["assignee_type"], "who": r["who"], "cases": int(r["n"])}
                  for r in today],
        "next_actions": _actions(facts),
        "work_today": work,
        "yesterday": plan_daily.yesterday(conn, day),  # ONE-191
        "day_plan": daily_plan.status(conn, day),  # ONE-192: today's plan and how yesterday's went
        "app_notes": app_notes.latest(conn, day),  # ONE-206: the apps' weekly analysis notes, in their words
        "effect_week": effect_week.for_brief(conn, day),  # ONE-224: Mondays, what ONE brought in last week
        "health": system_health.summary(conn),  # ONE-217: what is broken in ONE itself this morning
    }


def apps_today(conn, day):
    """ONE-184: today's work by the plan: content items planned today by channel, and per app the briefs that start,
    run and end today; drafts still waiting for the owner. Counts only."""
    content = {r.channel: int(r.n) for r in conn.execute(text("""SELECT channel, count(*) AS n FROM content_plan_items
      WHERE planned_on = :day AND status = 'planned' GROUP BY channel ORDER BY channel"""), {"day": day})}
    apps = [{"name": r["name"], "starting": int(r["starting"]), "running": int(r["running"]), "ending": int(r["ending"])}
            for r in conn.execute(text("""SELECT a.name,
        count(*) FILTER (WHERE b.start_on = :day) AS starting,
        count(*) FILTER (WHERE b.start_on <= :day AND b.due_on >= :day) AS running,
        count(*) FILTER (WHERE b.due_on = :day) AS ending
      FROM connected_apps a JOIN app_briefs b ON b.organization_id = a.organization_id AND b.app_id = a.id
      WHERE a.status = 'active' AND b.status IN ('sent', 'accepted') AND b.outcome IS NULL
        AND b.start_on <= :day AND b.due_on >= :day
      GROUP BY a.id, a.name ORDER BY a.name LIMIT 10"""), {"day": day}).mappings()]
    drafts = int(conn.scalar(text("SELECT count(*) FROM app_briefs WHERE status = 'draft'")))
    return {"content": content, "apps": apps, "brief_drafts": drafts}


CHANNEL_VI = {"wordpress": "bài web", "facebook_page": "bài Facebook", "video": "video", "zalo_oa": "bài Zalo OA",
              "google_business": "bài Google"}


def work_lines(work):
    """Lines of today's work for the Zalo text (ONE-184); [] when nothing is planned today."""
    lines = []
    if work.get("content"):
        lines.append("Nội dung hôm nay: " + ", ".join(f"{n} {CHANNEL_VI.get(ch, ch)}"
                                                      for ch, n in sorted(work["content"].items())))
    for app in (work.get("apps") or [])[:3]:
        parts = [f"{app['running']} chiến dịch đang chạy"]
        if app.get("starting"):
            parts.append(f"{app['starting']} bắt đầu")
        if app.get("ending"):
            parts.append(f"{app['ending']} hết hạn hôm nay")
        lines.append(f"{app['name']}: " + ", ".join(parts))
    return ["Việc hôm nay:"] + [f"- {x}" for x in lines] if lines else []


def evening(conn, org, day):
    p = {"day": day}
    row = conn.execute(text(f"""SELECT
        count(*) FILTER (WHERE kind = 'closed') AS closed,
        count(*) FILTER (WHERE kind = 'closed' AND due_at IS NOT NULL AND created_at > due_at) AS closed_late,
        count(*) FILTER (WHERE kind = 'step') AS steps,
        count(*) FILTER (WHERE kind = 'step' AND due_at IS NOT NULL AND created_at > due_at) AS steps_late,
        count(*) FILTER (WHERE kind = 'decline') AS declined,
        count(*) FILTER (WHERE kind = 'created') AS opened,
        count(*) FILTER (WHERE kind = 'cancelled') AS cancelled
      FROM case_events WHERE created_at >= {_DAY} AND created_at < {_NEXT}"""), p).mappings().one()
    carry = _cases(conn, f"c.status = 'open' AND (c.step_due_at < {_AFTER} OR c.escalation > 0)", p)
    counts = {k: int(v) for k, v in row.items()} | {
        "overdue": _count(conn, "c.status = 'open' AND c.step_due_at < now()"),
        "open": _count(conn, "c.status = 'open'"),
        "unassigned": _count(conn, "c.status = 'open' AND c.assignee_type IS NULL"),
        "exceptions": _count(conn, "c.status = 'open' AND c.escalation >= 3")}
    return {"counts": counts, "carry_over": carry,
            "next_actions": _actions({k: counts[k] for k in ("exceptions", "unassigned", "overdue")})}


def build(conn, org, kind, day):
    """The brief of `kind` for `day` (a Vietnam date) from the connection's snapshot (read-only)."""
    if kind not in KINDS:
        raise BriefError("kind")
    body = morning(conn, org, day) if kind == "morning" else evening(conn, org, day)
    return {"kind": kind, "day": day.isoformat(), "timezone": TZ, "generated_at": now_vn().isoformat(), **body}


def _json(document):
    return json.dumps(document, ensure_ascii=False, sort_keys=True, default=str)


def store(engine, org, kind, now=None):
    """Compute and store today's brief of `kind` if it is not there yet. Returns True when a row was written."""
    now = now or now_vn()
    day = now.astimezone(ZoneInfo(TZ)).date()
    with biz_metrics.snapshot_transaction(engine, TenantContext(org)) as conn:
        if conn.scalar(text("SELECT EXISTS(SELECT 1 FROM daily_briefs WHERE day = :d AND kind = :k)"),
                       {"d": day, "k": kind}):
            return False
        document = build(conn, org, kind, day)
    with tenant_transaction(engine, TenantContext(org)) as conn:
        written = conn.execute(text("""INSERT INTO daily_briefs(id, organization_id, day, kind, document)
          VALUES (:id, :org, :d, :k, CAST(:doc AS jsonb)) ON CONFLICT (organization_id, day, kind) DO NOTHING
          RETURNING id"""), {"id": uuid4(), "org": org, "d": day, "k": kind, "doc": _json(document)}).first()
    return written is not None


def due_organizations(engine, kind):
    with engine.connect() as conn:
        return conn.execute(text("SELECT organization_id FROM brief_due_organizations(:k)"), {"k": kind}).scalars().all()


def run_due(engine, now=None):
    """Worker pass: write every due brief. One organization's failure does not stop the others."""
    written = []
    for kind in KINDS:
        for org in due_organizations(engine, kind):
            try:
                if store(engine, org, kind, now):
                    written.append((org, kind))
            except Exception:  # noqa: BLE001
                LOGGER.error("brief failed for organization %s kind %s", org, kind)
    return written


def latest(conn, kind, day=None):
    params = {"k": kind}
    where = "kind = :k"
    if day is not None:
        where += " AND day = :d"
        params["d"] = day
    row = conn.execute(text(f"""SELECT day, kind, document, created_at FROM daily_briefs WHERE {where}
      ORDER BY day DESC LIMIT 1"""), params).mappings().first()
    return dict(row) if row else None


def days(conn, limit=14):
    return [r.day.isoformat() for r in conn.execute(text("""SELECT DISTINCT day FROM daily_briefs
      ORDER BY day DESC LIMIT :n"""), {"n": limit})]


# ---- ONE-158: the morning brief as one short Zalo message for the owner (the sales app sends it) ------------------

STATUS_VI = {"on_track": "đúng hướng", "behind": "CHẬM", "no_target": "chưa có chỉ tiêu", "no_data": "chưa có số"}
WEEKDAYS = ("T2", "T3", "T4", "T5", "T6", "T7", "CN")
ZALO_CASES = 3
ZALO_MAX = 1800


def _figure(unit, value):
    if not isinstance(value, int) or isinstance(value, bool):
        return "—"
    text_ = f"{value:,}".replace(",", ".")
    return f"{text_} đ" if unit == "vnd" else text_


def zalo_text(document):
    """Plain text of a stored morning brief for the owner's Zalo (Founder 14/12/2026: keep one morning report, ONE's).

    Figures come from the stored document only (computed by code); no model, no link, no phone number of anyone.
    Case titles are the company's own (internal), at most ZALO_CASES of them; the whole text stays under ZALO_MAX."""
    day = date.fromisoformat(document["day"])
    lines = [f"☀️ Bản tin sáng ONE {WEEKDAYS[day.weekday()]} {day.strftime('%d/%m')}"]
    lines += system_health.zalo_lines(document.get("health"))
    lines += (document.get("effect_week") or {}).get("lines") or []
    for h in document.get("headline") or []:
        target = f" / chỉ tiêu {_figure(h.get('unit'), h.get('target'))}" if h.get("target") is not None else ""
        projected = f", dự phóng {_figure(h.get('unit'), h.get('projected'))}" if h.get("projected") is not None else ""
        lines.append(f"• {h.get('title')}: {_figure(h.get('unit'), h.get('actual'))}{target}{projected}"
                     f" ({STATUS_VI.get(h.get('status'), '—')})")
    n = document.get("counts") or {}
    lines.append(f"Việc: {n.get('open', 0)} đang mở · {n.get('overdue', 0)} quá hạn · {n.get('exceptions', 0)} chờ anh"
                 f" · {n.get('unassigned', 0)} chưa giao · {n.get('approvals', 0)} chờ duyệt")
    behind = [b for b in document.get("behind") or [] if b.get("key") not in {h.get("key") for h in document.get("headline") or []}]
    if behind:
        lines.append("KPI chậm: " + "; ".join(f"{b.get('title')} {_figure(b.get('unit'), b.get('actual'))}"
                                               f"/{_figure(b.get('unit'), b.get('target'))}" for b in behind[:4]))
    lines += work_lines(document.get("work_today") or {})
    y = plan_daily.yesterday_line(document.get("yesterday"))
    if y:
        lines.append(y)
    lines += daily_plan.status_lines(document.get("day_plan"))
    lines += app_notes.lines(document.get("app_notes"))
    actions = document.get("next_actions") or []
    if actions:
        lines.append("Nên làm hôm nay:")
        lines += [f"{i}. {a.get('text')}" for i, a in enumerate(actions, 1)]
    waiting = (document.get("exceptions") or []) + (document.get("escalated") or [])
    if waiting:
        lines.append("Chờ anh quyết:")
        lines += [f"- {c.get('title')}" for c in waiting[:ZALO_CASES]]
        if len(waiting) > ZALO_CASES:
            lines.append(f"+{len(waiting) - ZALO_CASES} Việc nữa")
    lines.append("Chi tiết: ONE › Bản tin sáng.")
    out = "\n".join(lines)
    return out if len(out) <= ZALO_MAX else out[:ZALO_MAX - 1] + "…"


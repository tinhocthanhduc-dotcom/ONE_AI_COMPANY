"""Google Ads plans: ONE drafts, the owner approves the spend, a person runs it by hand (ONE-102, DATA-CONTRACT §82).

Lộ trình việc 5, bản 1 (Founder chọn 11/12/2026): ONE never calls Google Ads and never spends. It drafts a search
campaign from the shop's own data (best-selling products of the last 90 days, the business profile's region and
industry), the admin edits it, the owner alone approves or rejects the spend cap (daily budget × days), then the
owner (or whoever they choose) creates it in Google Ads and marks it running. Spend is typed in weekly from Google
Ads. The report compares monthly spend with new customers whose inquiry source is "google_ads" (§79 counted_new).

The case "Duyệt chi quảng cáo" (level C, the owner) opens with each submitted plan and moves to "Tạo chiến dịch
trên Google Ads" after approval; it closes when the plan runs, is rejected or stopped.
"""
import json
import re
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

import audit
import biz_metrics
import business_profile
import cases
import inquiries
import one_leads
import processes
from processes import DONE, CheckResult, Process, Step
from sqlalchemy import text

PROCESS_KEY = "ad_plan"
SUBJECT = "ad_plan"
OUTCOMES = ("running", "rejected", "stopped")
VN = ZoneInfo("Asia/Ho_Chi_Minh")
DEFAULT_DAILY_MINOR = 100_000
DEFAULT_DAYS = 30
MAX_KEYWORDS = 30
HEADLINE_MAX = 30  # Google responsive search ad limits
DESCRIPTION_MAX = 90
KEYWORD_MAX = 80
MAX_LIST = 200
REPORT_MONTHS = 6


class Invalid(ValueError):
    pass


def follow_plan(conn, row):
    p = conn.execute(text("SELECT status FROM ad_plans WHERE id = CAST(:id AS uuid)"),
                     {"id": row["subject_ref"]}).mappings().first()
    if p is None:
        return CheckResult(DONE, "Không còn kế hoạch này.", "stopped")
    if p["status"] == "rejected":
        return CheckResult(DONE, "Chủ không duyệt.", "rejected")
    if p["status"] == "stopped":
        return CheckResult(DONE, "Đã dừng.", "stopped")
    if p["status"] == "running":
        return CheckResult(DONE, "Chiến dịch đã chạy.", "running")
    if p["status"] == "approved" and row["step_key"] == "approve":
        return CheckResult("launch", "Chủ đã duyệt chi, tạo chiến dịch trên Google Ads.")
    return None


AD_PLAN = processes.register(Process(
    key=PROCESS_KEY, version=1, title="Quảng cáo Google", outcomes=OUTCOMES,
    steps=(
        Step("approve", "Chủ duyệt chi quảng cáo (ngân sách tối đa)", "owner", "C", timedelta(days=2),
             ("launch", DONE), check=follow_plan, check_every=timedelta(minutes=5), assign_to="owner", form="ad_plan"),
        Step("launch", "Tạo chiến dịch trên Google Ads theo kế hoạch đã duyệt, rồi đánh dấu Đang chạy", "owner",
             "person", timedelta(days=2), (DONE,), check=follow_plan, check_every=timedelta(minutes=5),
             assign_to="owner", form="ad_plan"),
    ),
))


def _text(value, limit):
    out = one_leads.mask(value, limit)[0] if isinstance(value, str) else ""
    return re.sub(r"\s+", " ", out).strip()[:limit]


def clean_list(values, limit, low, high, code):
    if not isinstance(values, list):
        raise Invalid(code)
    out, seen = [], set()
    for v in values:
        if not isinstance(v, str) or len(v.strip()) > limit:
            raise Invalid(code)  # Google refuses longer texts: say so rather than cut them
        t = _text(v, limit)
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    if not low <= len(out) <= high:
        raise Invalid(code)
    return out


def clean_url(value):
    value = (value or "").strip() if isinstance(value, str) else ""
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise Invalid("landing_url") from None
    if (len(value) > 300 or parts.scheme != "https" or not parts.hostname or "." not in parts.hostname
            or parts.username or parts.password or port is not None or any(ch.isspace() for ch in value)):
        raise Invalid("landing_url")
    return value


def clean_plan(data):
    name = _text(data.get("name"), 100)
    if not name:
        raise Invalid("name")
    daily, days = data.get("daily_budget_minor"), data.get("days")
    if not isinstance(daily, int) or isinstance(daily, bool) or not 10_000 <= daily <= 100_000_000:
        raise Invalid("daily_budget_minor")
    if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= 90:
        raise Invalid("days")
    return {"name": name, "area": _text(data.get("area"), 100),
            "keywords": clean_list(data.get("keywords"), KEYWORD_MAX, 1, MAX_KEYWORDS, "keywords"),
            "headlines": clean_list(data.get("headlines"), HEADLINE_MAX, 3, 15, "headlines"),
            "descriptions": clean_list(data.get("descriptions"), DESCRIPTION_MAX, 2, 4, "descriptions"),
            "landing_url": clean_url(data.get("landing_url")), "daily_budget_minor": daily, "days": days}


def short_area(area):
    """The district part of an address-like region ("Phường Bến Nghé, Quận 1, TP. HCM" -> "Quận 1"), for keywords."""
    parts = [p.strip() for p in (area or "").split(",") if p.strip()]
    for p in parts:
        if re.match(r"(?i)^(quận|huyện|thị xã|thành phố|tp\.?)\s", p):
            return p[:40]
    return (parts[0] if parts else "")[:40]


def _fit(values, limit, high):
    """Suggestion texts that fit Google's limits: too long ones are dropped, duplicates removed (never an error)."""
    out, seen = [], set()
    for v in values:
        t = _text(v, 1000)
        if t and len(t) <= limit and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out[:high]


def suggest(conn, today=None):
    """A draft from the shop's data: top products of the last 90 days (by revenue), region and industry of the
    business profile. Nothing is saved; nothing is sent to a model."""
    today = today or datetime.now(VN).date()
    params = {"start": today - timedelta(days=90), "stop": today + timedelta(days=1), "tz": "Asia/Ho_Chi_Minh",
              "cancelled": list(biz_metrics.CANCELLED)}
    try:
        top, _more = biz_metrics._top_products(conn, params)
    except Exception:  # noqa: BLE001 - no sales data yet: a draft from the profile only
        top = []
    profile = business_profile.current(conn)
    doc = profile["document"] if profile and isinstance(profile["document"], dict) else {}
    area = _text(doc.get("region"), 100)
    industry = _text(doc.get("industry"), 80)
    shop = _text(doc.get("name"), 60)
    products = [_text(p["label"], 60) for p in top if p.get("label")][:8]
    near = short_area(area)
    keywords = []
    for p in products:
        keywords.append(p)
        if near:
            keywords.append(f"{p} {near}")
    if industry:
        keywords += [industry, f"{industry} {near}".strip()] if near else [industry]
    keywords = _fit(keywords, KEYWORD_MAX, MAX_KEYWORDS) or ["cửa hàng gần đây"]
    headlines = [shop or "Cửa hàng uy tín", f"{industry} {near}".strip() if industry else "Giao hàng nhanh",
                 industry, "Gọi ngay, báo giá trong 5 phút", "Giao nhanh trong ngày", "Hàng chính hãng, giá tốt"]
    headlines += products[:4]
    first = f"{shop or 'Chúng tôi'} {('chuyên ' + industry) if industry else ''} tại {near or 'khu vực của bạn'}."
    descriptions = [first + " Báo giá nhanh, giao tận nơi.", "Báo giá nhanh, giao tận nơi. Hàng chính hãng, bảo hành rõ ràng.",
                    "Gọi hoặc nhắn Zalo để được tư vấn và báo giá trong 5 phút giờ làm việc."]
    return {"name": f"Tìm kiếm {area or 'khu vực'} {today:%m/%Y}"[:100], "area": area, "keywords": keywords,
            "headlines": _fit(headlines, HEADLINE_MAX, 15), "descriptions": _fit(descriptions, DESCRIPTION_MAX, 4),
            "daily_budget_minor": DEFAULT_DAILY_MINOR, "days": DEFAULT_DAYS, "landing_url": "",
            "based_on": {"products": len(products), "profile": bool(doc)}}


def create(conn, org, user, data):
    """Save a draft plan and open the owner's approval case. Returns (plan id, case id)."""
    v = clean_plan(data)
    plan_id = uuid4()
    conn.execute(text("""INSERT INTO ad_plans(id, organization_id, name, keywords, area, daily_budget_minor, days,
        headlines, descriptions, landing_url, created_by) VALUES (:id, :org, :name, CAST(:kw AS jsonb), :area, :daily,
        :days, CAST(:hl AS jsonb), CAST(:ds AS jsonb), :url, :user)"""),
                 {"id": plan_id, "org": org, "name": v["name"], "kw": _json(v["keywords"]), "area": v["area"],
                  "daily": v["daily_budget_minor"], "days": v["days"], "hl": _json(v["headlines"]),
                  "ds": _json(v["descriptions"]), "url": v["landing_url"], "user": user})
    cap = v["daily_budget_minor"] * v["days"]
    case_id, _created = cases.open_case(conn, org, AD_PLAN, title=f"Duyệt chi quảng cáo: {v['name']}"[:200],
                                        subject_type=SUBJECT, subject_ref=str(plan_id), created_by=user,
                                        assignee_type="user", assignee_id=inquiries._owner(conn, org))
    audit.record(conn, org, "ad_plan.create", actor_id=user, target_type="ad_plan", target_id=plan_id,
                 metadata={"cap_minor": cap, "days": v["days"], "keywords": len(v["keywords"])})
    return plan_id, case_id


def _json(values):
    return json.dumps(values, ensure_ascii=False)


def _lock(conn, plan_id):
    p = conn.execute(text("SELECT * FROM ad_plans WHERE id=:id FOR UPDATE"), {"id": plan_id}).mappings().first()
    if p is None:
        raise Invalid("not_found")
    return p


def _sync_case(conn, org, plan_id):
    row = conn.execute(text("""SELECT * FROM cases WHERE process_key=:p AND subject_type=:s AND subject_ref=:r
      AND status='open' FOR UPDATE"""), {"p": PROCESS_KEY, "s": SUBJECT, "r": str(plan_id)}).mappings().first()
    if row is None:
        return
    result = follow_plan(conn, row)
    if result is not None:
        cases.advance(conn, org, row, result.to_step, actor_type="system", note=result.note,
                      outcome_code=result.outcome_code)


def decide(conn, org, plan_id, owner, decision, note=""):
    """The owner's approval or rejection of a draft (the caller checked the owner role)."""
    if decision not in ("approve", "reject"):
        raise Invalid("decision")
    p = _lock(conn, plan_id)
    if p["status"] != "draft":
        raise Invalid("final")
    note = _text(note, 300)
    if decision == "reject" and not note:
        raise Invalid("note")
    cap = p["daily_budget_minor"] * p["days"] if decision == "approve" else None
    conn.execute(text("""UPDATE ad_plans SET status=:s, decided_by=:u, decided_at=clock_timestamp(), decision_note=:n,
        approved_cap_minor=:cap, updated_by=:u, updated_at=now(), version=version+1 WHERE id=:id"""),
                 {"s": "approved" if decision == "approve" else "rejected", "u": owner, "n": note, "cap": cap,
                  "id": plan_id})
    _sync_case(conn, org, plan_id)
    audit.record(conn, org, "ad_plan.decide", actor_id=owner, target_type="ad_plan", target_id=plan_id,
                 metadata={"decision": decision, "cap_minor": cap})
    return cap


def set_status(conn, org, plan_id, user, status, on=None):
    """approved -> running (started in Google Ads), approved/running -> stopped."""
    on = on or datetime.now(VN).date()
    p = _lock(conn, plan_id)
    if status == "running" and p["status"] != "approved":
        raise Invalid("not_approved" if p["status"] == "draft" else "final")
    if status == "stopped" and p["status"] not in ("approved", "running"):
        raise Invalid("final")
    if status not in ("running", "stopped"):
        raise Invalid("status")
    conn.execute(text("""UPDATE ad_plans SET status=CAST(:s AS text), started_on=COALESCE(started_on,
        CASE WHEN CAST(:s AS text)='running' THEN CAST(:on AS date) END),
        stopped_on=CASE WHEN CAST(:s AS text)='stopped' THEN CAST(:on AS date) END, updated_by=:u,
        updated_at=now(), version=version+1 WHERE id=:id"""), {"s": status, "on": on, "u": user, "id": plan_id})
    _sync_case(conn, org, plan_id)
    audit.record(conn, org, "ad_plan.status", actor_id=user, target_type="ad_plan", target_id=plan_id,
                 metadata={"status": status})


def record_spend(conn, org, plan_id, user, week_start, spend_minor, clicks=0, impressions=0):
    """Spend of one week (Monday) from Google Ads; a second entry for the same week corrects the first."""
    p = _lock(conn, plan_id)
    if p["status"] not in ("running", "stopped"):
        raise Invalid("not_running")
    if not isinstance(week_start, date) or week_start.isoweekday() != 1:
        raise Invalid("week_start")
    if week_start > datetime.now(VN).date() or (p["started_on"] and week_start < p["started_on"] - timedelta(days=6)):
        raise Invalid("week_start")
    conn.execute(text("""INSERT INTO ad_spend(id, organization_id, plan_id, week_start, spend_minor, clicks,
        impressions, created_by) VALUES (:id, :org, :p, :w, :s, :c, :i, :u)
      ON CONFLICT (organization_id, plan_id, week_start) DO UPDATE SET spend_minor=EXCLUDED.spend_minor,
        clicks=EXCLUDED.clicks, impressions=EXCLUDED.impressions, updated_by=EXCLUDED.created_by, updated_at=now(),
        version=ad_spend.version+1"""),
                 {"id": uuid4(), "org": org, "p": plan_id, "w": week_start, "s": spend_minor, "c": clicks,
                  "i": impressions, "u": user})
    total = conn.scalar(text("SELECT coalesce(sum(spend_minor), 0) FROM ad_spend WHERE plan_id=:p"), {"p": plan_id})
    audit.record(conn, org, "ad_spend.record", actor_id=user, target_type="ad_plan", target_id=plan_id,
                 metadata={"week_start": week_start.isoformat(), "spend_minor": spend_minor})
    return {"spent_minor": int(total), "cap_minor": int(p["approved_cap_minor"] or 0),
            "over_cap": int(total) > int(p["approved_cap_minor"] or 0)}


def report(conn, today=None):
    """Last REPORT_MONTHS months: ad spend (by week start), clicks, new customers from google_ads inquiries whose
    first order is in the month, cost per new customer."""
    today = today or datetime.now(VN).date()
    first = date(today.year, today.month, 1)
    months = []
    for i in range(REPORT_MONTHS):
        y, m = divmod(first.year * 12 + first.month - 1 - i, 12)
        months.append(date(y, m + 1, 1))
    start = months[-1]
    spend = {r["m"]: r for r in conn.execute(text("""SELECT date_trunc('month', week_start)::date AS m,
        sum(spend_minor) AS spend, sum(clicks) AS clicks FROM ad_spend WHERE week_start >= :s GROUP BY 1"""),
        {"s": start}).mappings()}
    new = dict(conn.execute(text("""SELECT date_trunc('month', first_order_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date,
        count(*) FROM inquiries WHERE counted_new AND source = 'google_ads'
        AND (first_order_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date >= :s GROUP BY 1"""), {"s": start}).all())
    out = []
    for m in months:
        s = spend.get(m)
        cost, count = int(s["spend"]) if s else 0, int(new.get(m, 0))
        out.append({"month": m.strftime("%Y-%m"), "spend_minor": cost, "clicks": int(s["clicks"]) if s else 0,
                    "new_customers": count, "cost_per_new_customer_minor": cost // count if count else None})
    return out

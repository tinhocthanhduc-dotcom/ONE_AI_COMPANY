"""ONE's own lead funnel (ONE-057 PR1, ADR-0006 D9 wave 5, ADR-0004 D1).

Rules shared by the public contact form and the staff API. The contact address is level R (admin+
only, never sent to a model, never in audit metadata); the need text is masked like support messages.
Prices and plans are not decided here: the funnel only records who asked and where they stand.
Nothing here sends anything.
"""
import hashlib
import os
import re
from datetime import timedelta

import consents
import model_input
from sqlalchemy import text

STAGES = ("new", "contacted", "qualified", "proposal", "won", "lost")
OPEN_STAGES = ("new", "contacted", "qualified", "proposal")
SOURCES = ("website_form", "referral", "event", "inbound_call", "outbound_research", "other")
MAX_LIST = 500
FUNNEL_DAYS = 90
# Public form: at most this many website leads a day (the per-IP limit is in the API).
FORM_DAILY_CAP = 200
# A single address may send at most this many form leads a day (ONE-064, review #146 M2).
FORM_PER_IP_DAY = 3
EVIDENCE = "Khách đánh dấu đồng ý nhận tin trên form liên hệ của ONE lúc {at} (lead {lead}, phiên bản form {version})."
ERASED = "[đã xóa]"
BRAND = "Office AI ONE"
CONTACT_EMAIL = re.compile(r"^[^@\s<>\"']+@[^@\s<>\"']+\.[^@\s<>\"']+$")
# ONE-064 (Law 91/2025 notice). Every placeholder comes from the owner's configuration, never from a visitor.
NOTICE = (
    "Thông báo xử lý dữ liệu cá nhân. Bên xử lý: {brand}. Dữ liệu thu thập: tên doanh nghiệp, tên người liên hệ, "
    "email hoặc số điện thoại, ngành nghề và nội dung anh/chị nhập. Mục đích: liên hệ lại và tư vấn theo yêu cầu "
    "này; chỉ gửi tin giới thiệu sản phẩm khi anh/chị đánh dấu ô đồng ý bên dưới. Dữ liệu không bán hay chia sẻ "
    "cho bên khác và không đưa vào AI. Thời gian lưu: tối đa {months} tháng kể từ lần liên hệ cuối, trừ khi pháp "
    "luật yêu cầu lưu lâu hơn. Anh/chị có quyền xem, sửa, yêu cầu xóa dữ liệu và rút đồng ý bất cứ lúc nào bằng "
    "cách gửi email tới {contact}."
)
CONSENT_TEXT = "Tôi đồng ý nhận tin giới thiệu sản phẩm của {brand} qua địa chỉ trên (có thể hủy bất cứ lúc nào)."


def form_texts():
    """(version, notice, consent text) from ONE_PRIVACY_CONTACT and ONE_LEAD_RETENTION_MONTHS, or None when either
    is missing or invalid: the public form stays closed until the owner has stated both."""
    contact = os.environ.get("ONE_PRIVACY_CONTACT", "").strip()
    months = os.environ.get("ONE_LEAD_RETENTION_MONTHS", "").strip()
    if not CONTACT_EMAIL.match(contact) or len(contact) > 254 or not months.isdigit() or not 1 <= int(months) <= 120:
        return None
    notice = NOTICE.format(brand=BRAND, months=int(months), contact=contact)
    consent = CONSENT_TEXT.format(brand=BRAND)
    digest = hashlib.sha256(f"{notice}\n{consent}".encode()).hexdigest()[:12]
    return f"v1-{digest}", notice, consent


def save_form_version(conn, org, version, notice, consent):
    """Keep the exact words once per version (insert-only table)."""
    conn.execute(text("""INSERT INTO one_form_versions(organization_id, version, notice, consent_text)
      VALUES (:org, :v, :n, :c) ON CONFLICT DO NOTHING"""), {"org": org, "v": version, "n": notice, "c": consent})


class Invalid(ValueError):
    pass


def clean(value, limit):
    """Single-line text: control characters become spaces, runs of spaces collapse, cut to the limit."""
    if not isinstance(value, str):
        return ""
    cleaned = model_input.CONTROL.sub(" ", model_input.INVISIBLE.sub("", value))
    return " ".join(cleaned.split())[:limit]


def mask(value, limit):
    """Free text with e-mail addresses, phone numbers and other level-R values masked."""
    if not isinstance(value, str):
        return "", 0
    cleaned, hits = model_input._clean_text(value[: limit * 2])
    return " ".join(cleaned.split())[:limit], hits


def contact(value):
    """(channel, normalized address) from what a person typed: an e-mail address or a VN mobile number."""
    if not isinstance(value, str) or not value.strip():
        raise Invalid("contact")
    channel = "email" if "@" in value else "phone"
    try:
        return channel, consents.normalize(channel, value)
    except consents.Invalid:
        raise Invalid("contact") from None


def funnel(conn):
    """Counts by stage, the last FUNNEL_DAYS days' conversion and follow-ups due (code-computed)."""
    stages = dict.fromkeys(STAGES, 0)
    for stage, n in conn.execute(text("SELECT stage, count(*) FROM one_leads GROUP BY stage")).all():
        stages[stage] = int(n)
    row = conn.execute(text("""SELECT count(*) AS received,
        count(*) FILTER (WHERE stage = 'won') AS won, count(*) FILTER (WHERE stage = 'lost') AS lost,
        count(*) FILTER (WHERE source = 'website_form') AS from_form,
        count(*) FILTER (WHERE stage IN ('new', 'contacted', 'qualified', 'proposal')
          AND next_action_on <= (now() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date) AS follow_ups_due,
        count(*) FILTER (WHERE stage = 'new' AND received_at < now() - interval '24 hours') AS new_over_24h
      FROM one_leads WHERE received_at >= now() - make_interval(days => :days)"""), {"days": FUNNEL_DAYS}).mappings().one()
    out = {k: int(v) for k, v in row.items()}
    closed = out["won"] + out["lost"]
    out["win_rate_percent"] = round(out["won"] * 100 / closed) if closed else None
    out["days"] = FUNNEL_DAYS
    return {"stages": stages, "recent": out}


def form_cap_reached(conn):
    # Serialize concurrent form posts so the count and the insert cannot race past the cap (review #146 L3).
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtext('one_leads_form_cap'))"))
    return conn.scalar(text("""SELECT count(*) FROM one_leads WHERE source = 'website_form'
      AND received_at >= now() - interval '24 hours'""")) >= FORM_DAILY_CAP


def consent_evidence(received_at, lead_id, version):
    vn = received_at + timedelta(hours=7)
    return EVIDENCE.format(at=vn.strftime("%d/%m/%Y %H:%M") + " (giờ VN)", lead=str(lead_id)[:8], version=version)

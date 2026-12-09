"""ONE's own lead funnel (ONE-057 PR1, ADR-0006 D9 wave 5, ADR-0004 D1).

Rules shared by the public contact form and the staff API. The contact address is level R (admin+
only, never sent to a model, never in audit metadata); the need text is masked like support messages.
Prices and plans are not decided here: the funnel only records who asked and where they stand.
Nothing here sends anything.
"""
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
EVIDENCE = "Khách đánh dấu đồng ý nhận tin trên form liên hệ của ONE lúc {at} (lead {lead})."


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
    return conn.scalar(text("""SELECT count(*) FROM one_leads WHERE source = 'website_form'
      AND received_at >= now() - interval '24 hours'""")) >= FORM_DAILY_CAP


def consent_evidence(received_at, lead_id):
    vn = received_at + timedelta(hours=7)
    return EVIDENCE.format(at=vn.strftime("%d/%m/%Y %H:%M") + " (giờ VN)", lead=str(lead_id)[:8])

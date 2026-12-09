"""Support inbox and answer templates (ONE-054, ADR-0006 D7).

- A ticket is a customer's question or complaint recorded by staff from any channel. E-mail addresses,
  phone numbers and other level-R values in the message are masked before it is stored (model_input
  patterns), so neither the database nor a model ever holds them. The customer's name or nickname
  (customer_label) is level R: shown to admin+ only, never sent to a model.
- Due time from priority: high 4 hours, normal 24 hours, low 72 hours after the message was received.
- Templates are answers the owner approved in advance; the Customer Care agent may only quote them.
Nothing here sends anything.
"""
from datetime import timedelta

import model_input
from sqlalchemy import text

CHANNELS = ("zalo", "facebook", "email", "phone", "in_person", "website", "other")
CATEGORIES = ("price", "order", "technical", "complaint", "warranty", "other")
PRIORITIES = ("high", "normal", "low")
DUE = {"high": timedelta(hours=4), "normal": timedelta(hours=24), "low": timedelta(hours=72)}
MAX_MESSAGE = 2000
MAX_REPLY = 2000
MAX_LABEL = 100
MAX_LIST = 200
MAX_TEMPLATES = 50
METRIC_DAYS = 30


def mask(value):
    """(text with level-R values masked, number masked). Control characters become spaces."""
    cleaned, hits = model_input._clean_text(value if isinstance(value, str) else "")
    return cleaned.strip(), hits


def default_priority(category):
    return "high" if category == "complaint" else "normal"


def due_at(received_at, priority):
    return received_at + DUE[priority]


def metrics(conn):
    """Counts and first-response time of the current tenant's inbox (code-computed)."""
    row = conn.execute(text("""SELECT
        count(*) FILTER (WHERE status = 'open') AS open,
        count(*) FILTER (WHERE status = 'open' AND due_at < now()) AS overdue,
        count(*) FILTER (WHERE status = 'open' AND category = 'complaint') AS open_complaints,
        count(*) FILTER (WHERE status = 'open' AND category = 'complaint' AND due_at < now()) AS overdue_complaints,
        count(*) FILTER (WHERE received_at >= now() - make_interval(days => :days)) AS received_recent,
        count(*) FILTER (WHERE answered_at IS NOT NULL AND received_at >= now() - make_interval(days => :days)) AS answered_recent,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM answered_at - received_at) / 60)
          FILTER (WHERE answered_at IS NOT NULL AND received_at >= now() - make_interval(days => :days)) AS median_minutes
      FROM support_tickets"""), {"days": METRIC_DAYS}).mappings().one()
    out = {k: int(row[k]) for k in ("open", "overdue", "open_complaints", "overdue_complaints", "received_recent",
                                     "answered_recent")}
    out["median_first_response_minutes"] = None if row["median_minutes"] is None else round(row["median_minutes"])
    out["days"] = METRIC_DAYS
    return out


def active_templates(conn, limit=MAX_TEMPLATES):
    return [dict(r) for r in conn.execute(text("""SELECT id, topic, question, answer FROM support_templates
      WHERE status = 'active' ORDER BY topic, approved_at, id LIMIT :limit"""), {"limit": limit}).mappings()]

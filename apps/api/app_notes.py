"""ONE-206 (ADR-0009 chỗ 6): a department app's weekly analysis note, shown in ONE's morning brief.

The owner looks at one board, ONE. The marketing app's analyst writes 3-5 sentences on last week (counts and percents
only, no money); the app sends the note here instead of being a second board. ONE stores the text masked (e-mail
addresses, phone numbers and other level-R values), never runs it through a model, and shows it as the app's words.
"""
from datetime import date, timedelta
from uuid import uuid4

import audit
import one_leads
from sqlalchemy import text

KINDS = ("week",)
MAX_CHARS = 1200
MIN_CHARS = 20
# A note older than two weeks is not news. The brief shows notes ONE received in the last SHOW_DAYS days (Vietnam
# dates): the app sends last week's note on a Monday, so filtering on `period` would hide it from Wednesday on.
MAX_AGE_DAYS = 14
SHOW_DAYS = 8
ZALO_CHARS = 300


class Refused(Exception):
    pass


def record(c, org, app, kind, period: date, body: str, today: date):
    """Store (or replace) the app's note of `period` (a Monday, not in the future, at most two weeks old)."""
    if kind not in KINDS:
        raise Refused("kind")
    if period.isoweekday() != 1 or period > today or period < today - timedelta(days=MAX_AGE_DAYS):
        raise Refused("period")
    masked, hits = one_leads.mask(body, MAX_CHARS)
    if len(masked) < MIN_CHARS:
        raise Refused("text")
    row = c.execute(text("""INSERT INTO app_notes(id, organization_id, app_id, kind, period, text)
      VALUES (:id, :org, :app, :kind, :period, :text)
      ON CONFLICT (organization_id, app_id, kind, period) DO UPDATE SET text = EXCLUDED.text, received_at = now()
      RETURNING id, (xmax = 0) AS created"""),
                    {"id": uuid4(), "org": org, "app": app["app_id"], "kind": kind, "period": period,
                     "text": masked}).mappings().one()
    audit.record(c, org, "app.note", actor_type="system", target_type="connected_app", target_id=app["app_id"],
                 metadata={"note_id": str(row["id"]), "kind": kind, "period": period.isoformat(),
                           "created": bool(row["created"]), "masked_values": hits})
    return {"id": str(row["id"]), "period": period.isoformat(), "created": bool(row["created"])}


def latest(c, day: date):
    """The week note of the newest week of each active app, if ONE received it in the last SHOW_DAYS days."""
    rows = c.execute(text("""SELECT DISTINCT ON (n.app_id) a.name, n.period, n.text
      FROM app_notes n JOIN connected_apps a ON a.organization_id = n.organization_id AND a.id = n.app_id
      WHERE n.kind = 'week' AND a.status = 'active'
        AND (n.received_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date BETWEEN :since AND :day
      ORDER BY n.app_id, n.period DESC"""), {"since": day - timedelta(days=SHOW_DAYS), "day": day}).mappings().all()
    return sorted(({"app": r["name"], "period": r["period"].isoformat(), "text": r["text"]} for r in rows),
                  key=lambda n: n["app"])


def lines(notes):
    """Lines for the Zalo text of the morning brief."""
    out = []
    for n in notes or []:
        body = n.get("text") or ""
        out.append(f"Nhận xét tuần ({n.get('app')}): " + (body if len(body) <= ZALO_CHARS else body[:ZALO_CHARS - 1] + "…"))
    return out

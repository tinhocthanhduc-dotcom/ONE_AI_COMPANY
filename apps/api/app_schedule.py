"""ONE-240 (ADR-0010 luật 5): what the marketing app planned by itself, so ONE proposes only what is missing (§162).

The app sends its own posts of the coming days at each sync, and the channels on which it takes no work from ONE
(POST /ext/v1/schedule, scope content.read). Each call replaces the app's schedule. ONE uses it when it draws up a plan
(month_plan) and shows it on the lines that wait for the owner (action_plans); a schedule not renewed for FRESH says
nothing any more. Topics are strangers' text: compared and never sent to a model.
"""
import json
from datetime import date, timedelta

from sqlalchemy import text

CHANNELS = ("wordpress", "facebook_page", "zalo_oa", "google_business", "video")
OFF = (*CHANNELS, "campaign")
MAX_ITEMS = 300
MAX_TOPIC = 200
MAX_DAYS = 31
FRESH = timedelta(days=2)


class Invalid(ValueError):
    """Refused input; the message is a short field name."""


def record(c, org, app_id, start, days, items, off):
    """Replace the schedule of the app. `items`: [{day (date), channel, topic}], each inside the days sent."""
    end = start + timedelta(days=days)
    if any(not start <= i["day"] < end for i in items):
        raise Invalid("day")
    rows = [{"day": i["day"].isoformat(), "channel": i["channel"], "topic": " ".join(i["topic"].split())} for i in items]
    c.execute(text("""INSERT INTO app_schedules(organization_id, app_id, from_on, days, items, off_channels)
      VALUES (:org, :app, :f, :d, CAST(:i AS jsonb), :off) ON CONFLICT (organization_id, app_id) DO UPDATE SET
        from_on = EXCLUDED.from_on, days = EXCLUDED.days, items = EXCLUDED.items, off_channels = EXCLUDED.off_channels,
        received_at = now()"""),
              {"org": org, "app": app_id, "f": start, "d": days, "i": json.dumps(rows, ensure_ascii=False),
               "off": sorted(set(off))})
    return len(rows)


class Ahead:
    """What the apps do by themselves: `busy` {(channel, day)}, `topics` (texts) and `off` (channels closed to ONE)."""

    def __init__(self, busy=(), topics=(), off=()):
        self.busy, self.topics, self.off = set(busy), set(topics), set(off)

    def clash(self, channel, day):
        """'off' | 'busy' | None for a post ONE would give for this day."""
        return "off" if channel in self.off else "busy" if (channel, day) in self.busy else None


def ahead(c):
    out = Ahead()
    for r in c.execute(text("""SELECT s.items, s.off_channels FROM app_schedules s
      JOIN connected_apps a ON a.id = s.app_id AND a.status = 'active' AND 'content.read' = ANY(a.scopes)
      WHERE s.received_at > now() - make_interval(hours => :h)"""), {"h": int(FRESH.total_seconds() // 3600)}):
        out.off |= set(r.off_channels)
        for i in r.items:
            out.busy.add((i["channel"], date.fromisoformat(i["day"])))
            out.topics.add(i["topic"])
    return out

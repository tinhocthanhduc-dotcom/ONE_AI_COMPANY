"""ONE-121: work ONE hands to a department app, and the results the app reports back (DATA-CONTRACT §93).

The loop (Founder 12/12/2026): the owner sets the month's goals, the CEO split gives each department its targets,
ONE hands the work to the department's app (a brief), the app does it, and the app's figures come back to ONE where
they count towards the department's KPIs.

- Briefs: admin+ drafts one (topic, products, goals, budget, dates) for an app that may read briefs, then sends or
  cancels it. The app reads its sent briefs and records which of its own records took each one (accepted). Nothing
  here runs in the app: the app makes a draft and a person approves it there.
- Suggestions: drafts pre-filled from the same figures the content plan uses (best sellers, Search Console terms)
  with the marketing inquiries target split between them. Read only; nothing is saved until a person creates it.
- Results: the app sends, per record and month, a small object of whole numbers (`posts`, `posts_<channel>`,
  `inquiries`, `orders`, `revenue_minor`, ...). Each report replaces the app's rows for the months it covers.
  Titles are masked; no customer data is accepted (numbers only).
"""
import json
import math
import re
from datetime import date, timedelta
from uuid import UUID, uuid4

import audit
import connected_apps
import support
from sqlalchemy import text

KIND = "campaign"
MAX_TITLE = 160
MAX_PRODUCTS = 500
MAX_NOTE = 1000
MAX_GOAL = 100_000
MAX_BUDGET = 10**12
MAX_DAYS = 366
MAX_RESULTS = 500
MAX_MONTHS = 3
MAX_METRICS = 20
MAX_VALUE = 10**15
READ_BACK_MONTHS = 24
SUGGESTIONS = 3
APP_LIST_DAYS = 30  # the app keeps seeing a brief this many days after its due day (or its cancel)
MAX_PRODUCT_NAMES = 2000
METRIC_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
RESULT_KIND_RE = re.compile(r"[a-z][a-z0-9_]{0,29}")
MONTH_RE = re.compile(r"(\d{4})-(0[1-9]|1[0-2])")
BRIEF_COLUMNS = """b.id, b.app_id, b.kind, b.title, b.products, b.note, b.goal_inquiries, b.goal_orders, b.budget_minor,
  b.start_on, b.due_on, b.status, b.app_ref, b.sent_at, b.accepted_at, b.cancelled_at, b.created_at, b.app_state,
  b.app_state_at, b.outcome, b.outcome_at, b.outcome_metrics"""
# ONE-181: where the app's own record stands, as the app reports it (POST /ext/v1/briefs/{id}/state).
APP_STATES = ("planning", "running", "paused", "ended", "reviewed")
APP_DONE_STATES = ("ended", "reviewed")
Invalid = connected_apps.Invalid


def _line(value, limit):
    """Masked single-line text (support.mask hides phone numbers and e-mail addresses), cut to `limit`."""
    masked, _ = support.mask(value if isinstance(value, str) else "")
    return " ".join(masked.split())[:limit].strip()


def _whole(value, high, field):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= high:
        raise Invalid(field)
    return value


def parse_month(value):
    match = MONTH_RE.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise Invalid("month")
    return date(int(match.group(1)), int(match.group(2)), 1)


def add_months(first, n):
    index = first.year * 12 + first.month - 1 + n
    return date(index // 12, index % 12 + 1, 1)


def _brief(row, totals=None):
    out = {k: (str(v) if k in ("id", "app_id") else v) for k, v in dict(row).items()}
    if totals is not None:
        out["results"] = totals
    return out


# ---- briefs (admin+) ---------------------------------------------------------------------------------------------

def create(conn, org, app_id, data, *, user_id):
    """Insert a draft brief for an active app that may read briefs. Returns the brief."""
    app = conn.execute(text("SELECT id, scopes FROM connected_apps WHERE id=:id AND status='active'"),
                       {"id": app_id}).mappings().first()
    if app is None or "briefs.read" not in app["scopes"]:
        raise Invalid("app")
    title = _line(data.get("title"), MAX_TITLE)
    if not title:
        raise Invalid("title")
    start, due = data.get("start_on"), data.get("due_on")
    if not isinstance(start, date) or not isinstance(due, date) or not start <= due or (due - start).days > MAX_DAYS:
        raise Invalid("dates")
    values = {"id": uuid4(), "org": org, "app": app_id, "title": title,
              "products": _line(data.get("products"), MAX_PRODUCTS), "note": _line(data.get("note"), MAX_NOTE),
              "gi": _whole(data.get("goal_inquiries", 0), MAX_GOAL, "goal_inquiries"),
              "go": _whole(data.get("goal_orders", 0), MAX_GOAL, "goal_orders"),
              "budget": _whole(data.get("budget_minor", 0), MAX_BUDGET, "budget_minor"),
              "start": start, "due": due, "by": user_id}
    conn.execute(text("""INSERT INTO app_briefs(id, organization_id, app_id, kind, title, products, note, goal_inquiries,
        goal_orders, budget_minor, start_on, due_on, created_by) VALUES (:id, :org, :app, 'campaign', :title, :products,
        :note, :gi, :go, :budget, :start, :due, :by)"""), values)
    audit.record(conn, org, "app_brief.create", actor_id=user_id, target_type="app_brief", target_id=values["id"],
                 metadata={"app_id": str(app_id), "goal_inquiries": values["gi"], "goal_orders": values["go"],
                           "budget_minor": values["budget"], "days": (due - start).days + 1})
    return get(conn, values["id"])


def get(conn, brief_id):
    row = conn.execute(text(f"SELECT {BRIEF_COLUMNS} FROM app_briefs b WHERE b.id=:id"),
                       {"id": brief_id}).mappings().first()
    return _brief(row, _totals(conn, [row["id"]]).get(row["id"], {})) if row else None


def send(conn, org, brief_id, *, user_id):
    """draft -> sent. The app sees it on its next read. None when no draft has this id."""
    done = conn.execute(text("""UPDATE app_briefs b SET status='sent', sent_at=now(), updated_at=now(),
        version=version+1 WHERE id=:id AND status='draft'
        AND EXISTS (SELECT 1 FROM connected_apps a WHERE a.id = b.app_id AND a.status = 'active'
                    AND 'briefs.read' = ANY(a.scopes)) RETURNING id"""), {"id": brief_id}).scalar()
    if done is None:
        return None
    audit.record(conn, org, "app_brief.send", actor_id=user_id, target_type="app_brief", target_id=brief_id)
    return get(conn, brief_id)


def cancel(conn, org, brief_id, *, user_id):
    """Any state but cancelled -> cancelled (final). The app stops seeing it; what it already made stays in the app.
    A brief ONE already gave its verdict (ONE-181) is over and cannot be cancelled any more."""
    before = conn.scalar(text("""UPDATE app_briefs n SET status='cancelled', cancelled_at=now(), updated_at=now(),
        version=n.version+1 FROM app_briefs o WHERE n.id=:id AND o.id=n.id AND n.status <> 'cancelled'
        AND n.outcome IS NULL RETURNING o.status"""), {"id": brief_id})
    if before is None:
        return None
    audit.record(conn, org, "app_brief.cancel", actor_id=user_id, target_type="app_brief", target_id=brief_id,
                 metadata={"from": before})
    return get(conn, brief_id)


def _totals(conn, ids):
    """{brief id: {metric: sum over every month}} from the results the app tied to each brief."""
    if not ids:
        return {}
    out = {}
    for row in conn.execute(text("""SELECT r.brief_id, m.key, sum((m.value)::bigint) AS total
      FROM app_results r CROSS JOIN LATERAL jsonb_each_text(r.metrics) m
      WHERE r.brief_id = ANY(:ids) GROUP BY r.brief_id, m.key"""), {"ids": list(ids)}).mappings():
        out.setdefault(row["brief_id"], {})[row["key"]] = int(row["total"])
    return out


def product_names(conn):
    """Names of the organisation's products (live sources), for the product hint on the brief form (ONE-134)."""
    return list(conn.scalars(text("""SELECT DISTINCT left(btrim(p.name), 200) AS name FROM biz_products p
      WHERE p.source_id IN (SELECT ds.id FROM data_sources ds WHERE ds.deleted_at IS NULL) AND btrim(p.name) <> ''
      ORDER BY 1 LIMIT :n"""), {"n": MAX_PRODUCT_NAMES}))


def list_briefs(conn, month):
    """Briefs whose dates touch `month` (or still in draft), newest first, with their results so far."""
    rows = conn.execute(text(f"""SELECT {BRIEF_COLUMNS}, a.name AS app_name FROM app_briefs b
      JOIN connected_apps a ON a.organization_id = b.organization_id AND a.id = b.app_id
      WHERE (b.start_on < :next AND b.due_on >= :m) OR b.status = 'draft'
      ORDER BY b.created_at DESC, b.id LIMIT 200"""), {"m": month, "next": add_months(month, 1)}).mappings().all()
    totals = _totals(conn, [r["id"] for r in rows])
    return [_brief(r, totals.get(r["id"], {})) for r in rows]


def results_of(conn, month):
    """The apps' result rows for `month` (every record, tied to a brief or not)."""
    rows = conn.execute(text("""SELECT r.ext_id, r.kind, r.title, r.brief_id, r.metrics, r.synced_at, a.name AS app_name
      FROM app_results r JOIN connected_apps a ON a.organization_id = r.organization_id AND a.id = r.app_id
      WHERE r.month = :m ORDER BY a.name, r.title, r.ext_id LIMIT 500"""), {"m": month}).mappings().all()
    return [{**dict(r), "brief_id": str(r["brief_id"]) if r["brief_id"] else None} for r in rows]


def month_totals(conn, month):
    """{metric: sum} over every app's results for `month`, or None when no app reported that month."""
    rows = conn.execute(text("""SELECT m.key, sum((m.value)::bigint) AS total FROM app_results r
      CROSS JOIN LATERAL jsonb_each_text(r.metrics) m WHERE r.month = :m GROUP BY m.key"""), {"m": month}).all()
    any_row = conn.scalar(text("SELECT EXISTS(SELECT 1 FROM app_results WHERE month = :m)"), {"m": month})
    return {k: int(v) for k, v in rows} if any_row else None


def suggestions(keywords, products, first, today, inquiries_target):
    """Draft briefs for `first`'s month from best sellers (then search terms), the inquiries target split evenly."""
    last = add_months(first, 1) - timedelta(days=1)
    start = max(first, today)
    if start > last:
        return []
    topics = [("p", p) for p in products[:SUGGESTIONS]]
    topics += [("k", k) for k in keywords[:SUGGESTIONS - len(topics)]]
    if not topics:
        return []
    goal = math.ceil(inquiries_target / len(topics)) if inquiries_target else 0
    out = []
    for kind, label in topics:
        out.append({"title": (f"Đẩy bán: {label}" if kind == "p" else f"Chiến dịch theo từ khóa: {label}")[:MAX_TITLE],
                    "products": label[:MAX_PRODUCTS] if kind == "p" else "",
                    "note": "" if kind == "p" else f"Khách đang tìm: {label}"[:MAX_NOTE],
                    "goal_inquiries": min(goal, MAX_GOAL), "goal_orders": 0, "budget_minor": 0,
                    "start_on": start.isoformat(), "due_on": last.isoformat()})
    return out


# ---- the app's side (key with briefs.read / results.write) -------------------------------------------------------

def for_app(conn, app):
    """Sent and accepted briefs of this app, until APP_LIST_DAYS after their due day (a sent brief ONE already judged
    "not_taken" is over and leaves the list, review #382 L1), and (ONE-134) the ones cancelled
    after they were sent, for APP_LIST_DAYS after the cancel, so the app can stop what it made for them."""
    rows = conn.execute(text(f"""SELECT {BRIEF_COLUMNS} FROM app_briefs b
      WHERE b.app_id = :app AND ((b.status IN ('sent', 'accepted') AND b.due_on >= current_date - :days
          AND NOT (b.status = 'sent' AND b.outcome IS NOT NULL))
        OR (b.status = 'cancelled' AND b.sent_at IS NOT NULL AND b.cancelled_at >= now() - make_interval(days => :days)))
      ORDER BY b.sent_at, b.id LIMIT 200"""), {"app": app["app_id"], "days": APP_LIST_DAYS}).mappings().all()
    connected_apps.touch(conn, app["app_id"])
    keep = ("id", "kind", "title", "products", "note", "goal_inquiries", "goal_orders", "budget_minor", "start_on",
            "due_on", "status", "app_ref")
    return [{k: v for k, v in _brief(r).items() if k in keep} for r in rows]


def accept(conn, org, app, brief_id, app_ref):
    """The app records which of its records took the brief. Repeating it with the same reference is a no-op.
    Returns the new status, or raises Invalid: 'not_found' (not this app's sent brief), 'conflict'."""
    if not isinstance(app_ref, str) or not connected_apps.EXT_ID_RE.fullmatch(app_ref):
        raise Invalid("app_ref")
    row = conn.execute(text("""SELECT status, app_ref, outcome FROM app_briefs WHERE id=:id AND app_id=:app
      FOR UPDATE"""), {"id": brief_id, "app": app["app_id"]}).mappings().first()
    if row is None or row["status"] == "draft":
        raise Invalid("not_found")
    if row["status"] == "accepted" and row["app_ref"] == app_ref:
        return "accepted"
    if row["status"] != "sent" or row["outcome"] is not None:  # review #382 L1: ONE already judged it not taken
        raise Invalid("conflict")
    conn.execute(text("""UPDATE app_briefs SET status='accepted', app_ref=:ref, accepted_at=now(), updated_at=now(),
        version=version+1 WHERE id=:id"""), {"ref": app_ref, "id": brief_id})
    connected_apps.touch(conn, app["app_id"])
    audit.record(conn, org, "app_brief.accept", actor_type="system", target_type="app_brief", target_id=brief_id,
                 metadata={"app_id": str(app["app_id"])})
    return "accepted"


def set_app_state(conn, org, app, brief_id, state):
    """ONE-181: the app says where its record for an accepted brief stands. Repeating the same state is a no-op.
    Returns the state, or raises Invalid: 'state', 'not_found' (not this app's brief), 'conflict' (not accepted)."""
    if state not in APP_STATES:
        raise Invalid("state")
    row = conn.execute(text("SELECT status, app_state FROM app_briefs WHERE id=:id AND app_id=:app FOR UPDATE"),
                       {"id": brief_id, "app": app["app_id"]}).mappings().first()
    if row is None or row["status"] == "draft":
        raise Invalid("not_found")
    if row["status"] != "accepted":
        raise Invalid("conflict")
    if row["app_state"] == state:
        return state
    conn.execute(text("""UPDATE app_briefs SET app_state=:s, app_state_at=now(), updated_at=now(), version=version+1
        WHERE id=:id"""), {"s": state, "id": brief_id})
    connected_apps.touch(conn, app["app_id"])
    audit.record(conn, org, "app_brief.state", actor_type="system", target_type="app_brief", target_id=brief_id,
                 metadata={"app_id": str(app["app_id"]), "from": row["app_state"], "to": state})
    return state


def _metrics(raw):
    if not isinstance(raw, dict) or len(raw) > MAX_METRICS:
        raise Invalid("metrics")
    out = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not METRIC_RE.fullmatch(key):
            raise Invalid("metrics")
        out[key] = _whole(value, MAX_VALUE, "metrics")
    return out


def sync_results(conn, org, app, months, raw_items, today):
    """Replace the app's result rows for `months` with `raw_items`. Returns counts {months, items, briefs}."""
    if not isinstance(months, list) or not 1 <= len(months) <= MAX_MONTHS:
        raise Invalid("months")
    firsts = sorted({parse_month(m) for m in months})
    current = today.replace(day=1)
    if firsts[0] < add_months(current, -READ_BACK_MONTHS) or firsts[-1] > add_months(current, 1):
        raise Invalid("months")
    if not isinstance(raw_items, list) or len(raw_items) > MAX_RESULTS:
        raise Invalid("items")
    own = conn.execute(text("SELECT id, app_ref FROM app_briefs WHERE app_id=:app"), {"app": app["app_id"]}).all()
    briefs = {r.id for r in own}
    by_ref = {r.app_ref: r.id for r in own if r.app_ref}
    items, seen = [], set()
    for raw in raw_items:
        if not isinstance(raw, dict):
            raise Invalid("item")
        ext_id, kind = raw.get("id"), raw.get("kind")
        if not isinstance(ext_id, str) or not connected_apps.EXT_ID_RE.fullmatch(ext_id):
            raise Invalid("id")
        if not isinstance(kind, str) or not RESULT_KIND_RE.fullmatch(kind):
            raise Invalid("kind")
        month = parse_month(raw.get("month"))
        if month not in firsts:
            raise Invalid("month")
        if (ext_id, month) in seen:
            raise Invalid("duplicate")
        seen.add((ext_id, month))
        title = _line(raw.get("title"), MAX_TITLE)
        if not title:
            raise Invalid("title")
        brief = raw.get("brief_id")
        try:
            brief = UUID(brief) if isinstance(brief, str) else None
        except ValueError:
            brief = None
        # A brief of another app (or an unknown id) is not tied: it would only add to someone else's figures.
        # Without a brief id, the record the app named when it accepted a brief is that brief's.
        items.append({"ext": ext_id, "kind": kind, "title": title, "month": month,
                      "brief": brief if brief in briefs else by_ref.get(ext_id), "metrics": _metrics(raw.get("metrics"))})
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"app_results:{app['app_id']}"})
    conn.execute(text("DELETE FROM app_results WHERE app_id=:app AND month = ANY(:months)"),
                 {"app": app["app_id"], "months": firsts})
    for item in items:
        conn.execute(text("""INSERT INTO app_results(id, organization_id, app_id, ext_id, kind, title, month, brief_id,
            metrics) VALUES (:id, :org, :app, :ext, :kind, :title, :month, :brief, CAST(:metrics AS jsonb))"""),
                     {"id": uuid4(), "org": org, "app": app["app_id"], "ext": item["ext"], "kind": item["kind"],
                      "title": item["title"], "month": item["month"], "brief": item["brief"],
                      "metrics": json.dumps(item["metrics"], sort_keys=True)})
    connected_apps.touch(conn, app["app_id"])
    counts = {"months": [m.isoformat()[:7] for m in firsts], "items": len(items),
              "briefs": len({i["brief"] for i in items if i["brief"]})}
    audit.record(conn, org, "app_results.sync", actor_type="system", target_type="connected_app",
                 target_id=app["app_id"], metadata=counts)
    return counts


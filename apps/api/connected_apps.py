"""ONE-114: department apps connected to ONE, and the work they report (DATA-CONTRACT §87, Founder 11/12/2026).

ONE is the brain: goals, Việc (cases), KPI and money live here. A department app (e.g. the marketing app) does the work
and tells ONE what is waiting for a person. It never reads ONE's database; it calls ONE with its own key.

- An owner connects an app (name, department, web address, scopes). ONE generates the key, shows it once and keeps
  only its SHA-256. Revoking is final.
- `sync`: the app sends the full list of its waiting items (id, kind, title, path in the app, due time, owner needed).
  A new item opens a Việc ("app_task" process) assigned to the owner when it needs the owner, otherwise to the least
  loaded staff of the department. An item the app no longer lists was handled in the app: its Việc closes. The work
  itself (approve a post, answer a comment) is always done in the app, so a person cannot close the Việc in ONE; an
  admin may still cancel it (ONE then ignores the item until the app drops it).
- Titles are masked (support.mask) and only the item's id, kind and path are kept: never customer text.
"""
import hashlib
import re
import secrets
from datetime import timedelta
from uuid import uuid4

import audit
import cases
import processes
import support
from processes import DONE, Process, Step
from sqlalchemy import text

PROCESS_KEY = "app_task"
SCOPES = ("inquiries.read", "tasks.write", "results.write", "briefs.read", "inquiries.write", "messages.send",
          "content.read", "reports.read", "reviews.write", "reviews.reply", "sends.log", "channels.public",
          "targets.read", "answers.read")
# ONE-203 (ADR-0009 D2.3): outbound channels of ONE that an app holding "channels.public" sends instead (web site,
# Facebook posts and Messenger, bulk e-mail). Single e-mails (SMTP, ONE-042) and Zalo stay as they are.
PUBLIC_CHANNELS = frozenset({"wordpress", "facebook_page", "brevo"})
MAX_ITEMS = 300
MAX_TITLE = 160
DEFAULT_DUE = timedelta(hours=24)
MIN_DUE = timedelta(minutes=5)
MAX_DUE = timedelta(days=60)
KEY_PREFIX = "one_app_"
KEY_RE = re.compile(r"one_app_[A-Za-z0-9_-]{43}")
EXT_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}")
KIND_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,29}")
PATH_RE = re.compile(r"/(?:[^/\s\\][^\s\\]{0,298})?")
BASE_URL_RE = re.compile(r"https?://[A-Za-z0-9.-]+(?::[0-9]{1,5})?")
# ONE-207 (ADR-0009 chỗ 7): one-click actions an app may allow on a waiting item; the owner presses them on ONE.
ACTIONS = ("approve",)

APP_TASK = processes.register(Process(
    key=PROCESS_KEY, version=1, title="Việc từ app phòng ban",
    outcomes=("handled_in_app",),
    steps=(
        # The deadline comes from the app (or 24 hours); it moves only when the app reports the item handled.
        # ONE-196 (A2): an overdue app item does not escalate to the owner; only the app closes it (Founder 19/12).
        Step("do", "Làm trong app phòng ban", None, "person", None, (DONE,), form="app", escalate=False),
    ),
))


class Invalid(ValueError):
    """Refused input; the message is a short, safe field name."""


def new_key():
    """(key shown once, its SHA-256 hex, the last 4 characters as a hint)."""
    key = KEY_PREFIX + secrets.token_urlsafe(32)
    return key, key_hash(key), key[-4:]


def key_hash(key):
    return hashlib.sha256(key.encode()).hexdigest()


def base_url(value):
    url = (value or "").strip().rstrip("/")
    if not BASE_URL_RE.fullmatch(url) or len(url) > 200:
        raise Invalid("base_url")
    return url


def connect(conn, org, *, name, department, url, scopes, user_id):
    """Insert an active app; returns (app id, key). The key is never stored."""
    name, _ = support.mask(name)
    name = " ".join(name.split())[:80]
    if not name:
        raise Invalid("name")
    if department not in processes.DEPARTMENTS:
        raise Invalid("department")
    scopes = sorted(set(scopes))
    if not scopes or not set(scopes) <= set(SCOPES):
        raise Invalid("scopes")
    key, digest, hint = new_key()
    app_id = uuid4()
    conn.execute(text("""INSERT INTO connected_apps(id, organization_id, name, department, base_url, key_hash, key_hint,
        scopes, created_by) VALUES (:id, :org, :name, :department, :url, :hash, :hint, :scopes, :user)"""),
                 {"id": app_id, "org": org, "name": name, "department": department, "url": base_url(url),
                  "hash": digest, "hint": hint, "scopes": scopes, "user": user_id})
    audit.record(conn, org, "connected_app.create", actor_id=user_id, target_type="connected_app", target_id=app_id,
                 metadata={"department": department, "scopes": scopes})
    return app_id, key


def revoke(conn, org, app_id, *, user_id):
    """Revoke an active app's key (final) and cancel the Việc of its open items. False when nothing to revoke."""
    done = conn.execute(text("""UPDATE connected_apps SET status='revoked', revoked_by=:user, revoked_at=now(),
        updated_at=now(), version=version+1 WHERE id=:id AND status='active' RETURNING id"""),
                        {"id": app_id, "user": user_id}).scalar()
    if done is None:
        return False
    cancelled = 0
    for row in conn.execute(text("""SELECT t.id, t.case_id, c.status AS case_status FROM app_tasks t
      JOIN cases c ON c.organization_id = t.organization_id AND c.id = t.case_id
      WHERE t.app_id=:app AND t.status='open' ORDER BY t.id"""), {"app": app_id}).mappings().all():
        if row["case_status"] == "open":
            cases.cancel(conn, org, cases.lock(conn, row["case_id"]), actor_id=user_id, note="Đã ngắt app phòng ban")
            cancelled += 1
        conn.execute(text("UPDATE app_tasks SET status='closed', closed_at=now(), version=version+1 WHERE id=:id"),
                     {"id": row["id"]})
    import app_outbox  # ONE-153: its messages are taken back (queued) or recorded failed (claimed); late import (cycle)
    app_outbox.close_orphans(conn)
    audit.record(conn, org, "connected_app.revoke", actor_id=user_id, target_type="connected_app", target_id=app_id,
                 metadata={"cancelled_cases": cancelled})
    return True


def holds_channel(conn, channel):
    """ONE-203: True when an active app of the current organization holds `channel` (scope channels.public), so ONE
    must not create or send an outbound action on it. Tenant transaction (RLS)."""
    if channel not in PUBLIC_CHANNELS:
        return False
    return bool(conn.scalar(text("""SELECT EXISTS (SELECT 1 FROM connected_apps
      WHERE status = 'active' AND 'channels.public' = ANY(scopes))""")))


def set_scopes(conn, org, app_id, scopes, *, user_id):
    """ONE-121: change an active app's scopes (the key stays the same). False when no active app has this id."""
    scopes = sorted(set(scopes))
    if not scopes or not set(scopes) <= set(SCOPES):
        raise Invalid("scopes")
    before = conn.scalar(text("SELECT scopes FROM connected_apps WHERE id=:id AND status='active' FOR UPDATE"),
                         {"id": app_id})
    if before is None:
        return False
    conn.execute(text("UPDATE connected_apps SET scopes=:s, updated_at=now(), version=version+1 WHERE id=:id"),
                 {"s": scopes, "id": app_id})
    audit.record(conn, org, "connected_app.scopes", actor_id=user_id, target_type="connected_app", target_id=app_id,
                 metadata={"before": sorted(before), "after": scopes})
    return True


def set_customer_source(conn, org, app_id, source_id, *, user_id):
    """ONE-153: tie an active app to the data source its customer codes come from (None unties). False when no active
    app has this id; Invalid when the source is not an active source of this organization."""
    if source_id is not None and conn.scalar(text("SELECT 1 FROM data_sources WHERE id=:id AND status='active'"),
                                             {"id": source_id}) is None:
        raise Invalid("source")
    before = conn.execute(text("SELECT customer_source_id FROM connected_apps WHERE id=:id AND status='active' FOR UPDATE"),
                          {"id": app_id}).first()
    if before is None:
        return False
    conn.execute(text("""UPDATE connected_apps SET customer_source_id=:s, updated_at=now(), version=version+1
      WHERE id=:id"""), {"s": source_id, "id": app_id})
    audit.record(conn, org, "connected_app.customer_source", actor_id=user_id, target_type="connected_app",
                 target_id=app_id, metadata={"before": str(before[0]) if before[0] else None,
                                             "after": str(source_id) if source_id else None})
    return True


def lookup(conn, header):
    """The active app for an "Authorization: Bearer <key>" header, or None. Constant work per request: one hash and
    one indexed lookup; the stored value is a hash, so timing does not reveal the key."""
    scheme, _, given = (header or "").partition(" ")
    given = given.strip()
    if scheme.lower() != "bearer" or not KEY_RE.fullmatch(given):
        return None
    row = conn.execute(text("SELECT * FROM connected_app_lookup(:h)"), {"h": key_hash(given)}).mappings().first()
    return dict(row) if row else None


def touch(conn, app_id):
    conn.execute(text("""UPDATE connected_apps SET last_used_at=now(), updated_at=now(), version=version+1
      WHERE id=:id AND status='active' AND (last_used_at IS NULL OR last_used_at < now() - interval '5 minutes')"""),
                 {"id": app_id})


def _item(raw, now):
    if not isinstance(raw, dict):
        raise Invalid("item")
    ext_id, kind, path = raw.get("id"), raw.get("kind"), raw.get("path")
    if not isinstance(ext_id, str) or not EXT_ID_RE.fullmatch(ext_id):
        raise Invalid("id")
    if not isinstance(kind, str) or not KIND_RE.fullmatch(kind):
        raise Invalid("kind")
    if not isinstance(path, str) or not PATH_RE.fullmatch(path) or any(ord(ch) < 32 or ord(ch) == 127 for ch in path):
        raise Invalid("path")
    title, _ = support.mask(raw.get("title") if isinstance(raw.get("title"), str) else "")
    title = " ".join(title.split())[:MAX_TITLE]
    if not title:
        raise Invalid("title")
    due = raw.get("due_at")
    if due is not None and (due.tzinfo is None):
        raise Invalid("due_at")
    due = min(max(due, now + MIN_DUE), now + MAX_DUE) if due is not None else now + DEFAULT_DUE
    department = raw.get("department")
    if department is not None and department not in processes.DEPARTMENTS:
        raise Invalid("department")
    actions = raw.get("actions") or []
    if not isinstance(actions, list) or any(a not in ACTIONS for a in actions):
        raise Invalid("actions")
    return {"id": ext_id, "kind": kind, "path": path, "title": title, "due": due, "department": department,
            "owner": raw.get("owner_needed") is True, "actions": sorted(set(actions))}


def _owner(conn, org):
    return conn.scalar(text("""SELECT user_id FROM memberships WHERE organization_id=:org AND role='owner'
      AND status='active' AND deleted_at IS NULL ORDER BY created_at, user_id LIMIT 1"""), {"org": org})


def sync(conn, org, app, raw_items, now=None, complete=True):
    """Apply an app's full list of waiting items. Returns counts {opened, kept, closed, open}. With complete=False
    (the app had more items than one request holds) nothing is closed: a missing item may only have been cut off."""
    now = now or conn.scalar(text("SELECT clock_timestamp()"))
    if not isinstance(raw_items, list) or len(raw_items) > MAX_ITEMS:
        raise Invalid("items")
    items = [_item(r, now) for r in raw_items]
    if len({i["id"] for i in items}) != len(items):
        raise Invalid("duplicate")
    # One sync at a time per app: a second one waits, so the same item never opens two Việc.
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"app_tasks:{app['app_id']}"})
    rows = {r["ext_id"]: r for r in conn.execute(text("""SELECT t.*, c.status AS case_status FROM app_tasks t
      JOIN cases c ON c.organization_id = t.organization_id AND c.id = t.case_id
      WHERE t.app_id=:app AND t.status='open'"""), {"app": app["app_id"]}).mappings()}
    opened = kept = closed = 0
    for item in items:
        row = rows.pop(item["id"], None)
        if row is not None:
            conn.execute(text("""UPDATE app_tasks SET kind=:kind, path=:path, owner_needed=:owner, last_seen_at=:now,
                actions=:actions, version=version+1 WHERE id=:id"""),
                         {"kind": item["kind"], "path": item["path"], "owner": item["owner"], "now": now, "id": row["id"],
                          "actions": item["actions"]})
            # ONE-196: items escalated before this change come back from "waiting for the owner".
            healed = conn.execute(text("""UPDATE cases SET escalation=0, version=version+1
              WHERE id=:id AND status='open' AND escalation > 0 RETURNING step_key"""), {"id": row["case_id"]}).first()
            if healed is not None:
                cases.event(conn, org, row["case_id"], "note", from_step=healed.step_key,
                            note="Việc của app không báo lên chủ khi quá hạn; app tự đóng khi xử lý xong")
            kept += 1
            continue
        department = item["department"] or app["department"]
        who = _owner(conn, org) if item["owner"] else cases.suggest_assignee(conn, org, department)
        if who is not None and not cases._active_member(conn, org, who):
            who = None
        case_id, _ = cases.open_case(
            conn, org, APP_TASK, title=f"{app['name']}: {item['title']}"[:200], department=department,
            assignee_type="user" if who else None, assignee_id=who, subject_type="app_task",
            subject_ref=f"{app['app_id']}:{item['id']}", due_at=item["due"], now=now,
            note=f"Loại {item['kind']}" + (", cần chủ quyết" if item["owner"] else ""))
        conn.execute(text("""INSERT INTO app_tasks(id, organization_id, app_id, ext_id, kind, path, case_id, owner_needed,
            actions) VALUES (:id, :org, :app, :ext, :kind, :path, :case, :owner, :actions)"""),
                     {"id": uuid4(), "org": org, "app": app["app_id"], "ext": item["id"], "kind": item["kind"],
                      "path": item["path"], "case": case_id, "owner": item["owner"], "actions": item["actions"]})
        opened += 1
    for row in (rows.values() if complete else ()):  # no longer listed: handled in the app
        if row["case_status"] == "open":
            case = cases.lock(conn, row["case_id"])
            cases.advance(conn, org, case, DONE, actor_type="system", note="App phòng ban đã ghi nhận xử lý xong",
                          outcome_code="handled_in_app", now=now)
        conn.execute(text("UPDATE app_tasks SET status='closed', closed_at=:now, version=version+1 WHERE id=:id"),
                     {"now": now, "id": row["id"]})
        # ONE-207: once the item is gone, a decision the app took (its result lost) is counted done: the item left the
        # waiting list; one the app never took is moot.
        conn.execute(text("""UPDATE app_task_decisions SET status='done', finished_at=:now
          WHERE task_id=:id AND status='taken'"""), {"now": now, "id": row["id"]})
        conn.execute(text("""UPDATE app_task_decisions SET status='failed', error='item_gone', finished_at=:now
          WHERE task_id=:id AND status='pending'"""), {"now": now, "id": row["id"]})
        closed += 1
    touch(conn, app["app_id"])
    counts = {"opened": opened, "kept": kept, "closed": closed, "open": opened + kept + (0 if complete else len(rows))}
    audit.record(conn, org, "app_tasks.sync", actor_type="system", target_type="connected_app",
                 target_id=app["app_id"], metadata=counts)
    return counts

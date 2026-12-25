"""ONE-149 (ADR-0007 C12; GOVERNANCE v0.5 "Gửi theo quy tắc tự quyền (A+)"; ADR-0005 D9; DATA-CONTRACT §101).

Rules the owner approves before; then AI-written messages inside a rule need no approval of their own. This first
version runs rules as a **dry run**: it records which pending messages a rule would have sent (`autonomy_sends`), and
the owner still sends every message himself. Nothing here sends anything outside ONE. Real channels (Zalo ZNS) come
with their own reviewed change.

- Only kind "collect_remind": debt reminders written by "AI làm thay" from code templates (no model text), for debts
  of customers that already bought (a receivable exists), at most 5,000,000 đ each.
- A rule is proposed by the finance agent as an `autonomy.rule` approval carrying the hash of the whole rule, and only
  the owner decides it (main.decide_approval). Approved: active for at most 30 days.
- A rule stops by itself (paused) when a template it names changed, or when a message beyond its daily limit comes;
  it expires after its days. "Dừng tất cả" pauses every active rule. A stopped rule never comes back: approve a new one.
"""
import hashlib
import inspect
import json
import logging
from uuid import uuid4

import agent_staff
import approvals
import audit
import biz_metrics
import draft_facts
from sqlalchemy import text

LOGGER = logging.getLogger("one.autonomy")

ACTION_TYPE = "autonomy.rule"
APPROVAL_TTL_HOURS = 24
MAX_AMOUNT_MINOR = 5_000_000
MAX_DAILY = 200
MAX_DAYS = 30
FIRST_HOUR, LAST_HOUR = 8, 20
CHANNELS = ("dry_run",)
PER_PASS = 200
KINDS = {
    "collect_remind": {"role": "finance", "process": "collect",
                       "templates": ("collect.remind1", "collect.remind2", "collect.remind3", "collect.call_msg"),
                       "title": "Nhắc nợ khách cũ"},
}


class RuleError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _render_for(key):
    for template_key, render in agent_staff.TEMPLATES.values():
        if template_key == key:
            return render
    return None


def _code_parts(fn, seen):
    """Source of fn, its closure values and every agent_staff helper it reaches (review #316 L3: _vnd, _business…)."""
    if fn in seen:
        return []
    seen.add(fn)
    parts = [inspect.getsource(fn)]
    for cell in fn.__closure__ or ():
        value = cell.cell_contents
        parts += _code_parts(value, seen) if inspect.isfunction(value) else [repr(value)]
    codes = [fn.__code__]
    while codes:
        code = codes.pop()
        codes += [c for c in code.co_consts if inspect.iscode(c)]
        for name in code.co_names:
            value = fn.__globals__.get(name)
            if inspect.isfunction(value) and value.__module__ == agent_staff.__name__:
                parts += _code_parts(value, seen)
    return parts


def template_hash(key):
    """Hash of the code that writes the template: any change to its wording, or to a helper it uses, changes it."""
    render = _render_for(key)
    if render is None:
        return None
    return hashlib.sha256(json.dumps([key, _code_parts(render, set())], ensure_ascii=False).encode()).hexdigest()


def current_hashes(kind):
    return {key: template_hash(key) for key in KINDS[kind]["templates"]}


def _payload(kind, hashes, channel, daily_limit, max_amount_minor, send_from_hour, send_to_hour, valid_days):
    return {"kind": kind, "templates": hashes, "channel": channel, "daily_limit": daily_limit,
            "max_amount_minor": max_amount_minor, "send_from_hour": send_from_hour, "send_to_hour": send_to_hour,
            "valid_days": valid_days}


def _rule_payload(rule):
    return _payload(rule["kind"], rule["template_hashes"], rule["channel"], rule["daily_limit"],
                    rule["max_amount_minor"], rule["send_from_hour"], rule["send_to_hour"], rule["valid_days"])


def check_spec(kind, channel, daily_limit, max_amount_minor, send_from_hour, send_to_hour, valid_days):
    if kind not in KINDS:
        raise RuleError("kind")
    if channel not in CHANNELS:
        raise RuleError("channel")
    if not 1 <= daily_limit <= MAX_DAILY:
        raise RuleError("daily_limit")
    if not 1 <= max_amount_minor <= MAX_AMOUNT_MINOR:
        raise RuleError("max_amount")
    if not (FIRST_HOUR <= send_from_hour < send_to_hour <= LAST_HOUR):
        raise RuleError("hours")
    if not 1 <= valid_days <= MAX_DAYS:
        raise RuleError("valid_days")


def propose(conn, org, *, user_id, kind, channel="dry_run", daily_limit, max_amount_minor, send_from_hour=FIRST_HOUR,
            send_to_hour=LAST_HOUR, valid_days=MAX_DAYS, request=None):
    """The department's agent proposes the rule; the owner decides it on Chờ duyệt. Returns the rule."""
    check_spec(kind, channel, daily_limit, max_amount_minor, send_from_hour, send_to_hour, valid_days)
    hashes = current_hashes(kind)
    if not all(hashes.values()):
        raise RuleError("template")
    agents, _active = agent_staff._agents(conn)
    agent = agents.get(KINDS[kind]["role"])
    if agent is None:
        raise RuleError("no_agent")
    _one_running(conn, kind)
    payload = _payload(kind, hashes, channel, daily_limit, max_amount_minor, send_from_hour, send_to_hour, valid_days)
    rule_id, task_id = uuid4(), uuid4()
    key = f"autonomy:{rule_id}"
    conn.execute(text("""INSERT INTO tasks(id,organization_id,title,input,state,assignee_type,agent_id,created_by,
        idempotency_key,request_hash,max_retries)
      VALUES (:id,:org,:title,CAST(:input AS jsonb),'draft','agent',:agent,:user,:key,:hash,0)"""),
      {"id": task_id, "org": org, "title": f"Quy tắc tự quyền: {KINDS[kind]['title']}",
       "input": json.dumps({"kind": "autonomy_rule", "rule_id": str(rule_id)}), "agent": agent, "user": user_id,
       "key": key, "hash": hashlib.sha256(key.encode()).hexdigest()})
    approval = approvals.create_approval(conn, org, task_id, ACTION_TYPE, payload, requested_by_type="agent",
                                         requested_by=agent, ttl_hours=APPROVAL_TTL_HOURS)
    if approval is None:
        raise RuleError("no_policy")
    rule = conn.execute(text("""INSERT INTO autonomy_rules(id, organization_id, kind, template_hashes, channel,
        daily_limit, max_amount_minor, send_from_hour, send_to_hour, valid_days, rule_hash, task_id, approval_id,
        created_by)
      VALUES (:id, :org, :kind, CAST(:hashes AS jsonb), :channel, :limit, :cap, :from_h, :to_h, :days, :hash, :task,
        :approval, :user) RETURNING *"""),
      {"id": rule_id, "org": org, "kind": kind, "hashes": json.dumps(hashes), "channel": channel,
       "limit": daily_limit, "cap": max_amount_minor, "from_h": send_from_hour, "to_h": send_to_hour,
       "days": valid_days, "hash": approval["action_hash"], "task": task_id, "approval": approval["id"],
       "user": user_id}).mappings().one()
    audit.record(conn, org, "autonomy.propose", actor_id=user_id, request=request, target_type="approval",
                 target_id=approval["id"], metadata={"kind": kind, "channel": channel, "daily_limit": daily_limit,
                                                     "max_amount_minor": max_amount_minor, "valid_days": valid_days})
    return rule


def check_decision(conn, approval):
    """Before the owner approves: the rule is pending, matches the approved hash and its templates did not change."""
    rule = conn.execute(text("SELECT * FROM autonomy_rules WHERE approval_id=:a FOR UPDATE"),
                        {"a": approval["id"]}).mappings().first()
    if rule is None or rule["status"] != "pending":
        raise RuleError("rule")
    payload = _rule_payload(rule)
    if (approvals.action_hash(ACTION_TYPE, payload) != approval["action_hash"]
            or rule["rule_hash"] != approval["action_hash"] or approval["action_payload"] != payload):
        raise RuleError("hash")
    if rule["template_hashes"] != current_hashes(rule["kind"]):
        raise RuleError("template")
    _one_running(conn, rule["kind"])
    return rule


def _one_running(conn, kind):
    """Review #316 I3: one running rule per kind, so daily limits never add up (also a unique index)."""
    if conn.scalar(text("SELECT 1 FROM autonomy_rules WHERE kind=:k AND status='active' LIMIT 1"), {"k": kind}):
        raise RuleError("running")


def on_decision(conn, org, approval, decision, *, user_id):
    rule = conn.execute(text("SELECT * FROM autonomy_rules WHERE approval_id=:a FOR UPDATE"),
                        {"a": approval["id"]}).mappings().first()
    if rule is None or rule["status"] != "pending":
        raise RuleError("rule")
    if decision == "approved":
        conn.execute(text("""UPDATE autonomy_rules SET status='active', approved_by=:u, approved_at=now(),
            valid_until = now() + make_interval(days => valid_days) WHERE id=:id"""), {"u": user_id, "id": rule["id"]})
    else:
        conn.execute(text("""UPDATE autonomy_rules SET status='rejected', stopped_reason='rejected', stopped_at=now()
          WHERE id=:id"""), {"id": rule["id"]})
    audit.record(conn, org, f"autonomy.{'activate' if decision == 'approved' else 'reject'}", actor_id=user_id,
                 target_type="autonomy_rule", target_id=rule["id"], metadata={"kind": rule["kind"]})


def _stop(conn, org, rule_id, status, reason, *, actor_type="system", actor_id=None, request=None):
    done = conn.execute(text("""UPDATE autonomy_rules SET status=:s, stopped_reason=:r, stopped_at=now()
      WHERE id=:id AND status='active'"""), {"s": status, "r": reason, "id": rule_id}).rowcount
    if done:
        audit.record(conn, org, f"autonomy.{status}", actor_type=actor_type, actor_id=actor_id, request=request,
                     target_type="autonomy_rule", target_id=rule_id, metadata={"reason": reason})
    return done


def pause(conn, org, rule_id, *, user_id, request=None):
    rule = conn.execute(text("SELECT id, status FROM autonomy_rules WHERE id=:id FOR UPDATE"),
                        {"id": rule_id}).mappings().first()
    if rule is None:
        raise RuleError("not_found")
    if rule["status"] != "active":
        raise RuleError("not_active")
    _stop(conn, org, rule_id, "paused", "owner", actor_type="user", actor_id=user_id, request=request)


def stop_all(conn, org, *, user_id, request=None):
    """"Dừng tất cả tự quyền": every active rule pauses now; everything goes back to the owner's per-message approval."""
    ids = conn.execute(text("SELECT id FROM autonomy_rules WHERE status='active' FOR UPDATE")).scalars().all()
    for rule_id in ids:
        _stop(conn, org, rule_id, "paused", "stop_all", actor_type="user", actor_id=user_id, request=request)
    audit.record(conn, org, "autonomy.stop_all", actor_id=user_id, request=request, metadata={"paused": len(ids)})
    return len(ids)


def _day_start(conn):
    tz = biz_metrics._timezone(conn)
    return conn.execute(text("""SELECT (now() AT TIME ZONE :tz)::date::timestamp AT TIME ZONE :tz AS start,
        extract(hour FROM now() AT TIME ZONE :tz)::int AS hour"""), {"tz": tz}).mappings().one()


def _now_hour(conn):
    return _day_start(conn)["hour"]


def _unchanged(conn, draft):
    """Review #316 M1 (GOVERNANCE A+ điều 1): only text the approved template writes now, word for word."""
    found = agent_staff.TEMPLATES.get((draft["process_key"], draft["step_key"]))
    if found is None or found[0] != draft["template_key"]:
        return False
    try:
        with conn.begin_nested():
            body = found[1](conn, draft)
    except Exception:  # noqa: BLE001 - a failed render means the rule does not take this message
        LOGGER.error("autonomy render failed template=%s", draft["template_key"])
        return False
    return bool(body) and body[:agent_staff.MAX_BODY] == draft["body"]


def run(conn, org):
    """One pass (tenant transaction): expire rules, stop rules whose templates changed, take pending drafts in rules."""
    counts = {"expired": 0, "paused": 0, "taken": 0}
    for rule_id in conn.execute(text("""SELECT id FROM autonomy_rules WHERE status='active' AND valid_until <= now()
        FOR UPDATE""")).scalars().all():
        counts["expired"] += _stop(conn, org, rule_id, "expired", "expired")
    rules = conn.execute(text("""SELECT * FROM autonomy_rules WHERE status='active' ORDER BY approved_at, id
      FOR UPDATE""")).mappings().all()
    if not rules:
        return counts
    day = _day_start(conn)
    hour = _now_hour(conn)
    for rule in rules:
        if rule["template_hashes"] != current_hashes(rule["kind"]):
            counts["paused"] += _stop(conn, org, rule["id"], "paused", "template_changed")
            continue
        if not rule["send_from_hour"] <= hour < rule["send_to_hour"]:
            continue
        used = conn.scalar(text("SELECT count(*) FROM autonomy_sends WHERE rule_id=:r AND created_at >= :d"),
                           {"r": rule["id"], "d": day["start"]})
        process = KINDS[rule["kind"]]["process"]
        drafts = conn.execute(text("""SELECT d.id AS draft_id, d.body, d.template_key, c.*
          FROM case_drafts d JOIN cases c ON c.id = d.case_id
          WHERE d.status='pending' AND d.edited_at IS NULL AND d.original_body IS NULL
            AND NOT EXISTS (SELECT 1 FROM app_outbox o WHERE o.draft_id = d.id AND o.status IN ('queued', 'claimed'))
            AND c.status='open' AND c.step_key = d.step_key
            AND c.step_started_at = d.step_started_at AND c.assignee_type = 'agent' AND c.process_key = :p
            AND d.template_key = ANY(:keys)
            AND NOT EXISTS (SELECT 1 FROM autonomy_sends s WHERE s.draft_id = d.id)
          ORDER BY d.created_at, d.id LIMIT :n"""),
          {"p": process, "keys": list(rule["template_hashes"]), "n": PER_PASS}).mappings().all()
        for draft in drafts:
            debt = agent_staff._receivable(conn, draft)
            if debt is None or int(debt["open"]) > rule["max_amount_minor"]:
                continue  # stays with the owner, per message
            if not _unchanged(conn, draft):
                continue  # edited, or no longer what the approved template writes today: the owner sends it
            if draft_facts.check(conn, draft, draft["body"]) is not None:
                continue  # ONE-218: the source stopped or is a day old; the customer may have paid
            if used >= rule["daily_limit"]:
                counts["paused"] += _stop(conn, org, rule["id"], "paused", "limit")
                break
            conn.execute(text("""INSERT INTO autonomy_sends(id, organization_id, rule_id, draft_id, case_id,
                template_key, content_hash, mode, amount_minor)
              VALUES (:id, :org, :r, :d, :c, :k, :h, :m, :a)"""),
              {"id": uuid4(), "org": org, "r": rule["id"], "d": draft["draft_id"], "c": draft["id"],
               "k": draft["template_key"], "h": hashlib.sha256(draft["body"].encode()).hexdigest(),
               "m": rule["channel"], "a": int(debt["open"])})
            audit.record(conn, org, "autonomy.send", actor_type="system", target_type="case", target_id=draft["id"],
                         metadata={"rule": str(rule["id"]), "template": draft["template_key"], "mode": rule["channel"]})
            used += 1
            counts["taken"] += 1
    return counts


def overview(conn, limit=50):
    day = _day_start(conn)
    rules = conn.execute(text("""SELECT r.id, r.kind, r.channel, r.daily_limit, r.max_amount_minor, r.send_from_hour,
        r.send_to_hour, r.valid_days, r.status, r.approval_id, r.approved_at, r.valid_until, r.stopped_reason,
        r.stopped_at, r.created_at,
        (SELECT count(*) FROM autonomy_sends s WHERE s.rule_id = r.id AND s.created_at >= :d) AS today
      FROM autonomy_rules r ORDER BY r.created_at DESC, r.id LIMIT :n"""),
      {"d": day["start"], "n": limit}).mappings().all()
    sends = conn.execute(text("""SELECT s.id, s.rule_id, s.case_id, s.template_key, s.mode, s.amount_minor,
        s.created_at, c.title AS case_title, d.body, d.status AS draft_status
      FROM autonomy_sends s JOIN cases c ON c.id = s.case_id LEFT JOIN case_drafts d ON d.id = s.draft_id
      WHERE s.created_at >= :d ORDER BY s.created_at DESC, s.id LIMIT 200"""), {"d": day["start"]}).mappings().all()

    def iso(v):
        return v.isoformat() if v is not None else None
    return {
        "rules": [{"id": str(r["id"]), "kind": r["kind"], "title": KINDS.get(r["kind"], {}).get("title", r["kind"]),
                   "channel": r["channel"], "daily_limit": r["daily_limit"],
                   "max_amount_minor": int(r["max_amount_minor"]), "send_from_hour": r["send_from_hour"],
                   "send_to_hour": r["send_to_hour"], "valid_days": r["valid_days"], "status": r["status"],
                   "approval_id": str(r["approval_id"]), "approved_at": iso(r["approved_at"]),
                   "valid_until": iso(r["valid_until"]), "stopped_reason": r["stopped_reason"],
                   "stopped_at": iso(r["stopped_at"]), "created_at": iso(r["created_at"]), "today": int(r["today"])}
                  for r in rules],
        "today": [{"id": str(s["id"]), "rule_id": str(s["rule_id"]), "case_id": str(s["case_id"]),
                   "case_title": s["case_title"], "template": s["template_key"], "mode": s["mode"],
                   "amount_minor": int(s["amount_minor"]), "created_at": iso(s["created_at"]),
                   "body": s["body"], "draft_status": s["draft_status"]} for s in sends],
        "limits": {"max_amount_minor": MAX_AMOUNT_MINOR, "max_daily": MAX_DAILY, "max_days": MAX_DAYS,
                   "first_hour": FIRST_HOUR, "last_hour": LAST_HOUR},
        "kinds": [{"kind": k, "title": v["title"]} for k, v in KINDS.items()],
        "channels": list(CHANNELS),
    }


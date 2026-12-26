"""ONE-149 (ADR-0007 C12; GOVERNANCE v0.5 "Gửi theo quy tắc tự quyền (A+)"; ADR-0005 D9; DATA-CONTRACT §101).

Rules the owner approves before; then AI-written messages inside a rule need no approval of their own. Two channels:

- `dry_run`: records which pending messages a rule would have sent (`autonomy_sends`); the owner still sends every
  message himself.
- `app_zalo` (ONE-225, DATA-CONTRACT §149): queues the message for the connected sales app (app_outbox, rule_id), which
  sends it by Zalo to a customer who linked his chat. `autonomy_sends` is the technical approval the rule gives: rule,
  draft, text hash; the database accepts no rule message without it. ONE checks everything again when the app takes it.

- Only kind "collect_remind": debt reminders written by "AI làm thay" from code templates (no model text), for debts
  of customers that already bought (a receivable exists), at most 5,000,000 đ each.
- A rule is proposed by the finance agent as an `autonomy.rule` approval carrying the hash of the whole rule, and only
  the owner decides it (main.decide_approval). Approved: active for at most 30 days.
- A rule stops by itself (paused) when a template it names changed, or when a message beyond its daily limit comes;
  it expires after its days. A sending rule also stops when a customer complains or asks for no more messages, when
  FAILED_MAX messages fail in a day, or when an Auditor report raises a flag; messages the app has not taken yet then go
  back to the owner. "Dừng tất cả" pauses every active rule. A stopped rule never comes back: approve a new one.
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
import cases
import draft_facts
from sqlalchemy import text

LOGGER = logging.getLogger("one.autonomy")

ACTION_TYPE = "autonomy.rule"
APPROVAL_TTL_HOURS = 24
MAX_AMOUNT_MINOR = 5_000_000
MAX_DAILY = 200
MAX_DAYS = 30
FIRST_HOUR, LAST_HOUR = 8, 20
CHANNELS = ("dry_run", "app_zalo")
PER_PASS = 200
# Channel app_zalo: failed messages of a rule within 24 hours that stop it; how recent the app's last word on customers'
# answers must be; and never two messages to one customer closer than this, whatever number of debts he has.
FAILED_MAX = 3
REACTIONS_FRESH_MINUTES = 60
CUSTOMER_GAP_HOURS = agent_staff.MIN_GAP_HOURS
BACK = {"day": "Tin tự quyền chờ qua ngày chưa gửi: tin quay về chủ",
        "stop": "Quy tắc tự quyền đã dừng trước khi tin này gửi: tin quay về chủ"}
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


def live_hashes(conn, kind):
    """current_hashes plus the owner's approved wording (ONE-229): approving or removing one changes the message, so
    the rule stops and has to be approved again. A template without any keeps the hash of its code."""
    import wording  # imported late (cycle)
    hashes = current_hashes(kind)
    for key in hashes:
        changes = [[w["from_text"], w["to_text"]] for w in wording.active(conn, key)]
        if changes and hashes[key]:
            hashes[key] = hashlib.sha256(json.dumps([hashes[key], changes], ensure_ascii=False).encode()).hexdigest()
    return hashes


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


def app_problem(conn):
    """Why the sales app cannot send for a rule now: no_app, many_apps, no_source, app_old (it does not report what
    customers answer, so a complaint would go unseen); None when it can."""
    import app_outbox  # imported late (cycle)
    try:
        app = app_outbox.sending_app(conn)
    except app_outbox.OutboxError as e:
        return e.code
    if app is None:
        return "no_app"
    if app["customer_source_id"] is None:
        return "no_source"
    fresh = conn.scalar(text("""SELECT reactions_at > now() - make_interval(mins => :m) FROM connected_apps
      WHERE id=:id"""), {"id": app["id"], "m": REACTIONS_FRESH_MINUTES})
    return None if fresh else "app_old"


def _check_channel(conn, channel):
    problem = app_problem(conn) if channel == "app_zalo" else None
    if problem:
        raise RuleError(problem)


def propose(conn, org, *, user_id, kind, channel="dry_run", daily_limit, max_amount_minor, send_from_hour=FIRST_HOUR,
            send_to_hour=LAST_HOUR, valid_days=MAX_DAYS, request=None):
    """The department's agent proposes the rule; the owner decides it on Chờ duyệt. Returns the rule."""
    check_spec(kind, channel, daily_limit, max_amount_minor, send_from_hour, send_to_hour, valid_days)
    hashes = live_hashes(conn, kind)
    if not all(hashes.values()):
        raise RuleError("template")
    agents, _active = agent_staff._agents(conn)
    agent = agents.get(KINDS[kind]["role"])
    if agent is None:
        raise RuleError("no_agent")
    _one_running(conn, kind)
    _check_channel(conn, channel)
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
    if rule["template_hashes"] != live_hashes(conn, rule["kind"]):
        raise RuleError("template")
    _one_running(conn, rule["kind"])
    _check_channel(conn, rule["channel"])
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
        _take_back(conn, org, rule_id, "stop")
    return done


def _take_back(conn, org, rule_id, why, before=None):
    """Messages of the rule the app has not taken go back to the owner (before: only those queued earlier)."""
    for case_id in conn.execute(text("""UPDATE app_outbox SET status='cancelled', done_at=now()
        WHERE rule_id=:r AND status='queued' AND (CAST(:before AS timestamptz) IS NULL OR queued_at < CAST(:before AS timestamptz))
        RETURNING case_id"""), {"r": rule_id, "before": before}).scalars().all():
        cases.event(conn, org, case_id, "note", actor_type="system", note=BACK[why])


def _breaker(conn, rule):
    """GOVERNANCE A+ điều 6: why a sending rule must stop now, or None. Anything since the owner approved it counts."""
    since = {"at": rule["approved_at"]}
    kind = conn.scalar(text("""SELECT kind FROM outbox_reactions WHERE created_at >= :at ORDER BY created_at, id LIMIT 1"""),
                       since)
    if kind:
        return kind
    if conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM support_tickets WHERE category='complaint'
        AND created_at >= :at)"""), since):
        return "complaint"
    failed = conn.scalar(text("""SELECT count(*) FROM app_outbox WHERE rule_id=:r AND status='failed'
      AND done_at > now() - interval '24 hours'"""), {"r": rule["id"]})
    if failed >= FAILED_MAX:
        return "failed"
    if conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM agent_reports WHERE kind='audit' AND created_at >= :at
        AND jsonb_typeof(report->'flags') = 'object' AND report->'flags' <> '{}'::jsonb)"""), since):
        return "auditor"
    return None


def _still_running(conn, org, rule):
    """Stops the rule when it must stop. True while it runs."""
    reason = "template_changed" if rule["template_hashes"] != live_hashes(conn, rule["kind"]) else None
    if reason is None and rule["channel"] != "dry_run":
        reason = _breaker(conn, rule)
    if reason:
        _stop(conn, org, rule["id"], "paused", reason)
    return reason is None


def _active(conn):
    """The running rules, locked: stopping one waits for this pass, and this pass sees a stop that came first. Rules past
    their days expire here."""
    for r in conn.execute(text("""SELECT id, organization_id FROM autonomy_rules WHERE status='active'
        AND valid_until <= now() ORDER BY id FOR UPDATE""")).all():
        _stop(conn, r.organization_id, r.id, "expired", "expired")
    return conn.execute(text("""SELECT * FROM autonomy_rules WHERE status='active' ORDER BY approved_at, id
      FOR UPDATE""")).mappings().all()


def gate(conn):
    """ONE-225, each time the app asks for messages or reports customers' answers: ids of the rules whose messages may go
    to the app now. Trips the breakers, and takes back messages that waited past the day they were counted in."""
    out = []
    for rule in _active(conn):
        if rule["channel"] == "dry_run" or not _still_running(conn, rule["organization_id"], rule):
            continue
        _take_back(conn, rule["organization_id"], rule["id"], "day", before=_day_start(conn)["start"])
        if rule["send_from_hour"] <= _now_hour(conn) < rule["send_to_hour"] and app_problem(conn) is None:
            out.append(rule["id"])
    return out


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
    import wording  # imported late (cycle)
    try:
        with conn.begin_nested():
            body, _facts = wording.write(conn, found[0], found[1], draft)
    except Exception:  # noqa: BLE001 - a failed render means the rule does not take this message
        LOGGER.error("autonomy render failed template=%s", draft["template_key"])
        return False
    return bool(body) and body == draft["body"]


def still_template(conn, message):
    """A queued rule message is still what the approved template writes from today's figures (condition 1, checked again
    right before the app gets it)."""
    draft = conn.execute(text("""SELECT d.body, d.template_key, c.* FROM case_drafts d JOIN cases c ON c.id = d.case_id
      WHERE d.id = (SELECT draft_id FROM app_outbox WHERE id=:id)"""), {"id": message["id"]}).mappings().first()
    return draft is not None and draft["body"] == message["body"] and _unchanged(conn, draft)


def _customer(conn, app, draft):
    """The customer's code in the app, or None when a rule may not write to him now: not a customer of the app's data,
    answered a message of ONE with a complaint or "no more", or got (or is getting) one within CUSTOMER_GAP_HOURS."""
    import app_outbox  # imported late (cycle)
    code = app_outbox._customer_code(conn, draft, app["customer_source_id"])
    if not code:
        return None
    busy = conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM app_outbox o
      WHERE (o.case_id = :case OR (o.customer_code = :code AND o.source_id = :src))
        AND (o.status IN ('queued', 'claimed')
          OR (o.status IN ('sent', 'failed') AND o.done_at > now() - make_interval(hours => :h))
          OR EXISTS (SELECT 1 FROM outbox_reactions x WHERE x.outbox_id = o.id)))"""),
                       {"case": draft["id"], "code": code[:200], "src": app["customer_source_id"], "h": CUSTOMER_GAP_HOURS})
    return None if busy else code[:200]


def _queue(conn, org, rule, app, draft, code):
    conn.execute(text("""INSERT INTO app_outbox(id, organization_id, draft_id, case_id, app_id, customer_code, source_id,
        template_key, body, body_hash, queued_by, rule_id)
      VALUES (:id, :org, :d, :c, :app, :code, :src, :k, :b, :h, :u, :r)"""),
                 {"id": uuid4(), "org": org, "d": draft["draft_id"], "c": draft["id"], "app": app["id"], "code": code,
                  "src": app["customer_source_id"], "k": draft["template_key"], "b": draft["body"],
                  "h": hashlib.sha256(draft["body"].encode()).hexdigest(), "u": rule["approved_by"], "r": rule["id"]})
    cases.event(conn, org, draft["id"], "note", actor_type="system", from_step=draft["step_key"],
                note=f"Quy tắc tự quyền chuyển tin sang app gửi Zalo ({app['name'][:60]})")


def run(conn, org):
    """One pass (tenant transaction): expire rules, stop rules that must stop, take pending drafts in rules."""
    import app_outbox  # imported late (cycle)
    import send_switches
    before = conn.scalar(text("SELECT count(*) FROM autonomy_rules WHERE status='active'"))
    counts = {"expired": 0, "paused": 0, "taken": 0}
    if not before:
        return counts
    rules = _active(conn)
    counts["expired"] = before - len(rules)
    day = _day_start(conn)
    hour = _now_hour(conn)
    for rule in rules:
        if not _still_running(conn, org, rule):
            counts["paused"] += 1
            continue
        if not rule["send_from_hour"] <= hour < rule["send_to_hour"]:
            continue
        app, room = None, PER_PASS
        if rule["channel"] == "app_zalo":
            if app_problem(conn) or not send_switches.effective(conn)["debt_reminder"]:
                continue  # the app cannot send, or the owner paused debt reminders on "Tin gửi đi": they stay with him
            app = app_outbox.sending_app(conn)
            room = app_outbox.PER_DAY - conn.scalar(text("SELECT count(*) FROM app_outbox WHERE queued_at >= :d"),
                                                    {"d": day["start"]})
        used = conn.scalar(text("SELECT count(*) FROM autonomy_sends WHERE rule_id=:r AND created_at >= :d"),
                           {"r": rule["id"], "d": day["start"]})
        process = KINDS[rule["kind"]]["process"]
        # Debts over the cap are left out here, so they never fill the pass (review #316 I1).
        drafts = conn.execute(text("""SELECT d.id AS draft_id, d.body, d.template_key, c.*
          FROM case_drafts d JOIN cases c ON c.id = d.case_id
          JOIN biz_receivables v ON c.subject_type = 'receivable' AND v.id::text = c.subject_ref
          WHERE d.status='pending' AND d.edited_at IS NULL AND d.original_body IS NULL
            AND v.amount_minor - v.paid_minor BETWEEN 1 AND :cap
            AND NOT EXISTS (SELECT 1 FROM app_outbox o WHERE o.draft_id = d.id AND o.status IN ('queued', 'claimed'))
            AND c.status='open' AND c.step_key = d.step_key
            AND c.step_started_at = d.step_started_at AND c.assignee_type = 'agent' AND c.process_key = :p
            AND d.template_key = ANY(:keys)
            AND NOT EXISTS (SELECT 1 FROM autonomy_sends s WHERE s.draft_id = d.id AND s.mode = :mode)
          ORDER BY d.created_at, d.id LIMIT :n"""),
          {"p": process, "keys": list(rule["template_hashes"]), "n": PER_PASS, "cap": rule["max_amount_minor"],
           "mode": rule["channel"]}).mappings().all()
        for draft in drafts:
            debt = agent_staff._receivable(conn, draft)
            if debt is None or int(debt["open"]) > rule["max_amount_minor"]:
                continue  # stays with the owner, per message
            if not _unchanged(conn, draft):
                continue  # edited, or no longer what the approved template writes today: the owner sends it
            if draft_facts.check(conn, draft, draft["body"]) is not None:
                continue  # ONE-218: the source stopped or is a day old; the customer may have paid
            code = _customer(conn, app, draft) if app is not None else None
            if app is not None and code is None:
                continue
            if used >= rule["daily_limit"]:
                # Messages inside the limit still go; the rule stops once the app took them all.
                if not conn.scalar(text("SELECT EXISTS(SELECT 1 FROM app_outbox WHERE rule_id=:r AND status='queued')"),
                                   {"r": rule["id"]}):
                    counts["paused"] += _stop(conn, org, rule["id"], "paused", "limit")
                break
            if room <= 0:
                break  # the organization's own daily limit for the app
            conn.execute(text("""INSERT INTO autonomy_sends(id, organization_id, rule_id, draft_id, case_id,
                template_key, content_hash, mode, amount_minor)
              VALUES (:id, :org, :r, :d, :c, :k, :h, :m, :a)"""),
              {"id": uuid4(), "org": org, "r": rule["id"], "d": draft["draft_id"], "c": draft["id"],
               "k": draft["template_key"], "h": hashlib.sha256(draft["body"].encode()).hexdigest(),
               "m": rule["channel"], "a": int(debt["open"])})
            if app is not None:
                _queue(conn, org, rule, app, draft, code)
                room -= 1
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
        s.created_at, c.title AS case_title, d.body, d.status AS draft_status,
        (SELECT o.status FROM app_outbox o WHERE o.draft_id = s.draft_id AND o.rule_id = s.rule_id) AS zalo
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
                   "body": s["body"], "draft_status": s["draft_status"],
                   "zalo": s["zalo"]} for s in sends],
        "limits": {"max_amount_minor": MAX_AMOUNT_MINOR, "max_daily": MAX_DAILY, "max_days": MAX_DAYS,
                   "first_hour": FIRST_HOUR, "last_hour": LAST_HOUR},
        "kinds": [{"kind": k, "title": v["title"]} for k, v in KINDS.items()],
        "channels": list(CHANNELS),
        "zalo_problem": app_problem(conn),  # why no rule can send through the app now; None: it can
    }


"""ONE-153: the owner sends an AI-written message through a connected app (Zalo of the sales app).

Founder 13/12/2026 13:23 VN: ONE decides who is reminded and writes the message; the department app only sends it.
The owner still approves every message (GOVERNANCE: outbound approved one by one): "Gửi qua Zalo" on a pending
draft queues exactly the text he sees. The app (scope messages.send) takes queued messages, sends each through its
Zalo bot to the customer with that code, and reports (ONE-225: a message may also be queued by a rule the owner approved,
app_outbox.rule_id; autonomy.py decides whether it may go, again when the app takes it):

- sent: the case moves on exactly as when the owner marks the message sent himself;
- no_chat: the customer has no Zalo chat linked in the app; the draft stays with the owner to send by hand;
- failed: the app could not send (Zalo error); the draft stays with the owner;
- skipped (ONE-240): the app did not send it on purpose, with a reason (SKIPS); the draft stays with the owner.

A message is taken by one app call; a claimed message the app has not reported within CLAIM_AGAIN is handed out again
with the same id, so the app must not send one id twice (it keeps the id with its own record). Nothing here calls a
model or the outside world.
"""
import hashlib
from datetime import timedelta
from uuid import uuid4

import agent_staff
import audit
import biz_metrics
import cases
import draft_facts
import send_switches
from sqlalchemy import text

PER_DAY = 100
TAKE = 20
CLAIM_AGAIN = timedelta(minutes=15)
# A message the app took but never reported for this long can be taken back by the owner.
CLAIM_STUCK = timedelta(hours=1)
RESULTS = ("sent", "no_chat", "failed", "skipped")
# ONE-240: why the app left a message of ONE unsent -> the note on the case.
SKIPS = {"app_sent": "App không gửi tin ONE: app hoặc nhân viên vừa nhắn khách này trong 7 ngày, chưa cần nhắn lại",
         "app_off": "App không gửi tin ONE: anh đã tắt nhận tin ONE giao trong app Bán hàng",
         "over_cap": "App không gửi tin ONE: đã đủ số tin ONE giao trong ngày, tin quay về chủ"}
NOTES = {"no_chat": "App chưa gắn Zalo với khách này: tin quay về chủ gửi tay",
         "failed": "App gửi Zalo không được: tin quay về chủ gửi tay"}


class OutboxError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def sending_app(conn):
    """The one active app allowed to send messages; None when there is none, OutboxError when more than one."""
    rows = conn.execute(text("""SELECT id, name, customer_source_id FROM connected_apps
      WHERE status='active' AND 'messages.send' = ANY(scopes)
      ORDER BY created_at, id""")).mappings().all()
    if len(rows) > 1:
        raise OutboxError("many_apps")
    return rows[0] if rows else None


def _customer_code(conn, row, source_id):
    """The customer's code in the app's own software, from the case subject. Only a customer synced from the data
    source tied to the app (source_id) counts (review #324 M1): the same code in another source may be someone else."""
    if row["subject_type"] == "receivable" and row["subject_ref"]:
        customer = conn.scalar(text(f"""SELECT r.customer_id FROM biz_receivables r WHERE r.id = CAST(:id AS uuid)
          AND {biz_metrics._LIVE.format(t="r")}"""), {"id": row["subject_ref"]})
    elif row["subject_type"] == "customer" and row["subject_ref"]:
        customer = row["subject_ref"]
    elif row["subject_type"] == "review_ask" and row["subject_ref"]:  # ONE-197 (A3)
        customer = conn.scalar(text("SELECT customer_id FROM review_asks WHERE id = CAST(:id AS uuid)"),
                               {"id": row["subject_ref"]})
    else:
        customer = None
    if customer is None:
        return None
    return conn.scalar(text(f"""SELECT c.external_id FROM biz_customers c JOIN data_sources s ON s.id = c.source_id
      WHERE c.id = CAST(:id AS uuid) AND c.source_id = :src AND s.status = 'active'
      AND {biz_metrics._LIVE.format(t="c")}"""), {"id": str(customer), "src": source_id})


def live(conn, draft_ids):
    """{draft id: status} of queued/claimed messages for these drafts."""
    if not draft_ids:
        return {}
    rows = conn.execute(text("""SELECT draft_id, status FROM app_outbox WHERE status IN ('queued', 'claimed')
      AND draft_id = ANY(:ids)"""), {"ids": [str(i) for i in draft_ids]}).all()
    return {str(r.draft_id): r.status for r in rows}


def last_result(conn, draft_ids):
    """{draft id: no_chat|failed|a SKIPS reason} when the latest message of a still pending draft came back unsent."""
    if not draft_ids:
        return {}
    rows = conn.execute(text("""SELECT DISTINCT ON (draft_id) draft_id,
        coalesce(skip_reason, status) AS status FROM app_outbox
      WHERE draft_id = ANY(:ids) ORDER BY draft_id, queued_at DESC, id"""), {"ids": [str(i) for i in draft_ids]}).all()
    return {str(r.draft_id): r.status for r in rows if r.status in ("no_chat", "failed", *SKIPS)}


def queue(conn, org, draft_id, *, user_id, body=None, request=None):
    """The owner sends this pending draft through the app. Returns the outbox id.
    body: the text in the box the owner sees (review #324 L1); when it differs from the saved draft it is saved first
    (as "Lưu bản sửa"), so the customer gets exactly what the owner saw."""
    app = sending_app(conn)
    if app is None:
        raise OutboxError("no_app")
    if app["customer_source_id"] is None:
        raise OutboxError("no_source")
    if body is not None:
        agent_staff.edit(conn, org, draft_id, body, user_id=user_id, request=request)
    draft, row = agent_staff._live_draft(conn, draft_id)
    if not send_switches.effective(conn)[send_switches.outbox_kind(draft["template_key"])]:
        raise OutboxError("paused")  # ONE-161: the owner paused this kind on "Tin gửi đi"
    if live(conn, [draft_id]):
        raise OutboxError("queued")
    # ONE-210 (review #438 M1): the debt or the data may have changed since the page was loaded.
    old = draft_facts.check(conn, row, draft["body"])
    if old is not None:
        raise OutboxError(old)
    today = conn.scalar(text("""SELECT count(*) FROM app_outbox
      WHERE queued_at >= date_trunc('day', now() AT TIME ZONE 'Asia/Ho_Chi_Minh') AT TIME ZONE 'Asia/Ho_Chi_Minh'"""))
    if today >= PER_DAY:
        raise OutboxError("limit")
    code = _customer_code(conn, row, app["customer_source_id"])
    if not code:
        raise OutboxError("no_customer")
    outbox_id = uuid4()
    conn.execute(text("""INSERT INTO app_outbox(id, organization_id, draft_id, case_id, app_id, customer_code,
        source_id, template_key, body, body_hash, queued_by)
      VALUES (:id, :org, :d, :c, :app, :code, :src, :k, :b, :h, :u)"""),
                 {"id": outbox_id, "org": org, "d": draft_id, "c": row["id"], "app": app["id"], "code": code[:200],
                  "src": app["customer_source_id"],
                  "k": draft["template_key"], "b": draft["body"],
                  "h": hashlib.sha256(draft["body"].encode()).hexdigest(), "u": user_id})
    cases.event(conn, org, row["id"], "note", actor_type="user", actor_id=user_id, from_step=row["step_key"],
                note=f"Chủ duyệt gửi qua Zalo ({app['name'][:60]})")
    audit.record(conn, org, "app_outbox.queue", actor_id=user_id, request=request, target_type="case",
                 target_id=row["id"], metadata={"template": draft["template_key"], "app_id": str(app["id"])})
    return outbox_id


def queue_many(conn, org, draft_ids, *, user_id, request=None):
    """ONE-195 (A1): the owner ticks several pending drafts and sends them all through the app at once. Each ticked
    draft is his approval of that one message (GOVERNANCE: outbound approved one by one); the saved text goes, as on
    the page. A draft that cannot go (no customer code in the app, paused kind, already queued, decided meanwhile,
    daily limit) is skipped and stays with the owner; the others are queued. No app at all refuses the whole request.
    Returns {"queued": n, "skipped": {reason: n}}."""
    if not 1 <= len(draft_ids) <= agent_staff.MAX_DECIDE or len(set(draft_ids)) != len(draft_ids):
        raise OutboxError("ids")
    app = sending_app(conn)
    if app is None:
        raise OutboxError("no_app")
    if app["customer_source_id"] is None:
        raise OutboxError("no_source")
    queued, skipped = 0, {}
    for draft_id in draft_ids:
        try:
            with conn.begin_nested():
                queue(conn, org, draft_id, user_id=user_id, request=request)
            queued += 1
        except (OutboxError, agent_staff.DraftError, cases.CaseError) as e:
            code = getattr(e, "code", "failed")
            skipped[code] = skipped.get(code, 0) + 1
    audit.record(conn, org, "app_outbox.queue_many", actor_id=user_id, request=request, target_type="connected_app",
                 target_id=app["id"], metadata={"queued": queued, "skipped": sum(skipped.values()),
                                                "reasons": sorted(skipped)})
    return {"queued": queued, "skipped": skipped}


def cancel(conn, org, draft_id, *, user_id, request=None):
    """The owner takes a message back: queued (the app has not taken it), or claimed but not reported for
    CLAIM_STUCK (the app stopped or was revoked; the message is recorded as failed, it may still have gone out)."""
    done = conn.execute(text("""UPDATE app_outbox SET status='cancelled', done_at=now()
      WHERE draft_id=:d AND status='queued' RETURNING case_id"""), {"d": draft_id}).first()
    outcome = "cancelled"
    if done is None:
        done = conn.execute(text("""UPDATE app_outbox SET status='failed', done_at=now()
          WHERE draft_id=:d AND status='claimed' AND claimed_at < now() - make_interval(mins => :m) RETURNING case_id"""),
          {"d": draft_id, "m": int(CLAIM_STUCK.total_seconds() // 60)}).first()
        outcome = "taken_back"
    if done is None:
        raise OutboxError("not_queued")
    if outcome == "taken_back":
        cases.event(conn, org, done.case_id, "note", actor_type="user", actor_id=user_id,
                    note="Chủ lấy lại tin: app nhận tin nhưng không báo kết quả (kiểm tra Zalo trước khi gửi lại)")
    audit.record(conn, org, "app_outbox.cancel", actor_id=user_id, request=request, target_type="case",
                 target_id=done.case_id, metadata={"outcome": outcome})
    return outcome


def close_orphans(conn):
    """Review #324 @407dbec M1: messages no app will send any more are closed, so nothing stays live for ever (the
    draft purge would then fail). Queued with a draft no longer pending, or of an app no longer active -> cancelled;
    claimed by an app no longer active, or claimed for CLAIM_STUCK with a draft no longer pending -> failed (it may
    have gone out). Returns the number of rows closed."""
    gone_draft = "o.draft_id IN (SELECT d.id FROM case_drafts d WHERE d.status <> 'pending')"
    gone_app = "o.app_id IN (SELECT a.id FROM connected_apps a WHERE a.status <> 'active')"
    n = conn.execute(text(f"""UPDATE app_outbox o SET status='cancelled', done_at=now()
      WHERE o.status = 'queued' AND ({gone_draft} OR {gone_app})""")).rowcount
    n += conn.execute(text(f"""UPDATE app_outbox o SET status='failed', done_at=now()
      WHERE o.status = 'claimed' AND ({gone_app}
        OR ({gone_draft} AND o.claimed_at < now() - make_interval(mins => :m)))"""),
                      {"m": int(CLAIM_STUCK.total_seconds() // 60)}).rowcount
    return n


OLD_FACTS = {"old_amount": "Tin chưa gửi: số nợ đã đổi sau khi chủ duyệt, tin quay về chủ",
             "old_data": "Tin chưa gửi: số liệu nguồn đã dừng hoặc quá cũ, tin quay về chủ",
             "old_text": "Tin tự quyền chưa gửi: chữ không còn đúng mẫu với số liệu hôm nay, tin quay về chủ"}


def _old_facts(conn, r):
    row = conn.execute(text("SELECT * FROM cases WHERE id=:id"), {"id": r["case_id"]}).mappings().one()
    return draft_facts.check(conn, row, r["body"])


def take(conn, app_id, now=None, limit=TAKE):
    """At most `limit` messages for the app (its room left today): queued ones (now claimed) and claimed ones it has not reported for CLAIM_AGAIN.
    A message whose draft is no longer live (the case moved on, the customer paid) is cancelled instead; so is one whose
    figures changed or stopped since the owner approved it (ONE-218), which goes back to the owner with a note."""
    now = now or conn.scalar(text("SELECT clock_timestamp()"))
    # ONE-225: first of all, the rules that may send now (this stops a rule whose breaker tripped and takes its messages
    # back). Locking the rules before the messages keeps "Dừng tất cả tự quyền" and this pass in one order.
    import autonomy  # imported late (cycle)
    rules = autonomy.gate(conn)
    # ONE-161: kinds the owner paused stay queued (not handed out); held longer than HOLD_MAX they go back to the owner.
    held = send_switches.paused(conn)
    kind = send_switches.outbox_kind_sql("o.template_key")
    for r in conn.execute(text(f"""UPDATE app_outbox o SET status='cancelled', done_at=:now
      WHERE o.app_id = :app AND o.status = 'queued' AND o.queued_at < :expired AND {kind} = ANY(:held)
      RETURNING o.organization_id, o.case_id"""),
                          {"now": now, "app": app_id, "expired": now - send_switches.HOLD_MAX, "held": held}).all():
        cases.event(conn, r.organization_id, r.case_id, "note", actor_type="system",
                    note="Tin bị giữ quá 24 giờ vì loại tin đang tạm dừng: tin quay về chủ gửi tay")
    rows = conn.execute(text(f"""SELECT o.id, o.status, o.claimed_at, o.customer_code, o.template_key, o.body,
        o.queued_at, o.organization_id, o.case_id, o.rule_id, d.status AS draft_status
      FROM app_outbox o JOIN case_drafts d ON d.id = o.draft_id
      WHERE o.app_id = :app AND (o.rule_id IS NULL OR o.rule_id = ANY(:rules)) AND ((o.status = 'queued' AND NOT ({kind} = ANY(:held)))
        OR (o.status = 'claimed' AND o.claimed_at < :again AND NOT ({kind} = ANY(:held))))
      ORDER BY o.queued_at, o.id LIMIT :n FOR UPDATE OF o SKIP LOCKED"""),
      {"app": app_id, "again": now - CLAIM_AGAIN, "n": min(limit, TAKE), "held": held, "rules": rules}).mappings().all()
    out = []
    for r in rows:
        if r["status"] == "queued" and r["draft_status"] != "pending":
            conn.execute(text("UPDATE app_outbox SET status='cancelled', done_at=:now WHERE id=:id"),
                         {"now": now, "id": r["id"]})
            continue
        # Only a message never handed out: one handed out already may have reached the customer, so it is not taken back.
        old = _old_facts(conn, r) if r["status"] == "queued" else None
        if old is None and r["status"] == "queued" and r["rule_id"] and not autonomy.still_template(conn, r):
            old = "old_text"
        if old is not None:
            conn.execute(text("UPDATE app_outbox SET status='cancelled', done_at=:now WHERE id=:id"),
                         {"now": now, "id": r["id"]})
            cases.event(conn, r["organization_id"], r["case_id"], "note", actor_type="system", note=OLD_FACTS[old])
            continue
        conn.execute(text("UPDATE app_outbox SET status='claimed', claimed_at=:now WHERE id=:id"),
                     {"now": now, "id": r["id"]})
        out.append({"id": str(r["id"]), "customer_code": r["customer_code"], "kind": r["template_key"],
                    "text": r["body"], "queued_at": r["queued_at"].isoformat()})
    return out


def report(conn, org, app_id, outbox_id, result, app_ref=None, reason=None):
    """The app's result for a message it took. Returns the outbox status after it (RESULTS)."""
    if result not in RESULTS or (result == "skipped") != (reason in SKIPS):
        raise OutboxError("result")
    row = conn.execute(text("SELECT * FROM app_outbox WHERE id=:id AND app_id=:app FOR UPDATE"),
                       {"id": outbox_id, "app": app_id}).mappings().first()
    if row is None:
        raise OutboxError("not_found")
    if row["status"] != "claimed":
        if row["status"] == result:
            return result  # the same report again
        raise OutboxError("closed")
    conn.execute(text("UPDATE app_outbox SET status=:s, done_at=now(), app_ref=:ref, skip_reason=:why WHERE id=:id"),
                 {"s": result, "why": reason, "ref": (app_ref or "")[:60] or None, "id": outbox_id})
    draft = conn.execute(text("SELECT status FROM case_drafts WHERE id=:id"), {"id": row["draft_id"]}).scalar()
    if result == "sent":
        moved = None
        if draft == "pending":
            try:
                with conn.begin_nested():
                    moved = agent_staff.decide(conn, org, row["draft_id"], "sent", user_id=row["queued_by"],
                                               by_rule=row["rule_id"] is not None)
            except (agent_staff.DraftError, cases.CaseError):
                moved = None
        if moved != "sent":
            cases.event(conn, org, row["case_id"], "note", actor_type="system",
                        note="App đã gửi Zalo, nhưng Việc đã sang bước khác trước đó")
    else:
        cases.event(conn, org, row["case_id"], "note", actor_type="system", note=SKIPS[reason] if reason else NOTES[result])
    audit.record(conn, org, f"app_outbox.{result}", actor_type="system", target_type="case", target_id=row["case_id"],
                 metadata={"template": row["template_key"], "app_id": str(app_id),
                           **({"reason": reason} if reason else {})})
    return result


REACTIONS = {"complaint": "Khách phàn nàn sau tin ONE gửi qua Zalo", "opt_out": "Khách xin ngừng nhận tin sau tin ONE gửi qua Zalo"}


def record_reactions(conn, org, app_id, items):
    """ONE-225: what customers answered to messages of this app: [{"id": outbox id, "kind": complaint|opt_out}]. An empty
    list is the app saying it looked and found nothing. A new reaction stops every rule that sends (autonomy.gate).
    Returns how many are new; ids that are not this app's, or never went out, are ignored."""
    import autonomy  # imported late (cycle)
    autonomy._active(conn)  # the rules are locked before anything else, as in take()
    conn.execute(text("""UPDATE connected_apps SET reactions_at=now(), updated_at=now(), version=version+1
      WHERE id=:id AND status='active'"""), {"id": app_id})
    new = 0
    for item in items:
        row = conn.execute(text("""INSERT INTO outbox_reactions(id, organization_id, outbox_id, kind)
          SELECT :id, o.organization_id, o.id, :kind FROM app_outbox o
          WHERE o.id = :outbox AND o.app_id = :app AND o.status IN ('claimed', 'sent', 'failed')
          ON CONFLICT (organization_id, outbox_id, kind) DO NOTHING RETURNING outbox_id"""),
                           {"id": uuid4(), "kind": item["kind"], "outbox": item["id"], "app": app_id}).first()
        if row is None:
            continue
        new += 1
        case_id = conn.scalar(text("SELECT case_id FROM app_outbox WHERE id=:id"), {"id": row.outbox_id})
        cases.event(conn, org, case_id, "note", actor_type="system", note=REACTIONS[item["kind"]])
        audit.record(conn, org, f"app_outbox.{item['kind']}", actor_type="system", target_type="case", target_id=case_id,
                     metadata={"app_id": str(app_id)})
    autonomy.gate(conn)
    return new

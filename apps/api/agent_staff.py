"""AI does the staff work of a department (ONE-139, Founder 12/12/2026: a one-person company, AI instead of staff).

The owner turns on "AI làm thay" for a department. Then, every worker pass:

1. An open case of that department that nobody has goes to the department's agent when its step is a message with a
   template here (debt reminders, buy-again invitations, quote follow-ups); any other step that needs a person
   (a call, a delivery, a decision) goes to the owner. Waiting steps are left alone: they move on data.
2. A case on an agent whose step has no template (it moved on to a call, say) goes to the owner.
3. For a case on an agent at a templated step, the agent writes the message once per step entry: a fixed Vietnamese
   template filled by code from the synced data (customer name, amount, due date, products). No model writes the
   text, and ONE sends nothing (mức B, ADR-0007 D5): the owner copies the message, sends it by phone/Zalo, then
   marks it sent; the case moves to its next step exactly as when a person presses "Xong".

The drafts hold customer names and amounts (level R): owner only, deleted 90 days after they were decided or went
stale. Audit holds ids, keys and counts only.
"""
import logging
from uuid import uuid4

import audit
import biz_metrics
import business_profile
import cases
import processes
import support
from sqlalchemy import text

LOGGER = logging.getLogger("one.agent_staff")

# Department -> the agent role that works there. Only these departments can be handed to AI.
DEPARTMENT_ROLES = {"finance": "finance", "sales": "sales", "customer_care": "customer_care",
                    "marketing": "marketing", "operations": "operations"}
# ONE-223: departments whose agent only does the internal Việc the CEO or the owner gives it (agent_work.py). Turning
# one on hands over nothing by itself: a Việc nobody took there stays as it is. Research is left out: its sources are
# not checked by anyone (research_agent.py). "service" has no agent.
WORK_ROLES = {"strategy": "strategy", "product": "product", "engineering": "engineering", "auditor": "auditor"}
SWITCHES = DEPARTMENT_ROLES | WORK_ROLES
PER_PASS = 100
MAX_DECIDE = 50
KEEP_DAYS = 90
NAME_CHARS = 80
PRODUCT_CHARS = 60
MAX_BODY = 1500
DECISIONS = ("sent", "skip")
# The note of a handover to an agent by "AI làm thay". Only cases handed over this way are worked by the pass:
# a case an admin gave an agent by hand (C01) is left alone (review #296 M1).
HANDOVER = "AI làm thay: AI soạn tin, chủ gửi"
# ONE-140: calls the owner makes himself. At most CALLS_PER_DAY a day ("Anh gọi hôm nay"), the most money first;
# the others wait with the agent for the next day's slots, and a debt call is replaced by one more message.
CALL_STEPS = ("call", "call_again", "offer")
CALLS_PER_DAY = 5
CALL_NOTE = "Anh gọi hôm nay"
# Never two messages to the same customer case within this many hours.
MIN_GAP_HOURS = 48


class DraftError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _vnd(minor):
    return f"{int(minor):,}".replace(",", ".") + " đ"


def _clean(value, limit):
    cleaned, _hits = support.mask(" ".join(str(value or "").split())[:limit])
    return cleaned


def _business(conn):
    row = business_profile.current(conn)
    name = row["document"].get("name") if row is not None and isinstance(row["document"], dict) else ""
    return _clean(name, NAME_CHARS) or "bên em"


def _customer(conn, customer_id):
    if not customer_id:
        return None
    return conn.scalar(text(f"""SELECT c.display_name FROM biz_customers c
      WHERE c.id = CAST(:id AS uuid) AND {biz_metrics._LIVE.format(t="c")}"""), {"id": str(customer_id)})


def _today(conn):
    return conn.scalar(text("SELECT (now() AT TIME ZONE :tz)::date"), {"tz": biz_metrics._timezone(conn)})


# ---- templates: (process, step) -> fn(conn, case_row) -> message | None (None: no data, no draft) -------------------

def _receivable(conn, row):
    if row["subject_type"] != "receivable" or not row["subject_ref"]:
        return None
    return conn.execute(text(f"""SELECT r.amount_minor - r.paid_minor AS open, r.due_date, r.customer_id
      FROM biz_receivables r WHERE r.id = CAST(:id AS uuid) AND {biz_metrics._LIVE.format(t="r")}
        AND r.amount_minor > r.paid_minor"""), {"id": row["subject_ref"]}).mappings().first()


def _debt(nth):
    def render(conn, row):
        r = _receivable(conn, row)
        if r is None:
            return None
        name = _clean(_customer(conn, r["customer_id"]), NAME_CHARS) or "quý khách"
        biz = _business(conn)
        due = r["due_date"].strftime("%d/%m/%Y") if r["due_date"] else ""
        late = max(0, (_today(conn) - r["due_date"]).days) if r["due_date"] else 0
        amount = _vnd(r["open"])
        if nth == 1:
            return (f"Dạ chào quý khách {name}, {biz} xin phép nhắc khoản công nợ {amount}"
                    f"{f' đến hạn ngày {due}' if due else ''}. Quý khách vui lòng thanh toán giúp bên em; "
                    "chuyển khoản xong quý khách nhắn lại để bên em đối chiếu. Cảm ơn quý khách!")
        if nth == 2:
            return (f"Dạ chào quý khách {name}, {biz} nhắc lại khoản công nợ {amount}"
                    f"{f' đã quá hạn {late} ngày (hạn {due})' if late else ''}. Nếu quý khách đã thanh toán, "
                    "nhờ quý khách báo giúp để bên em kiểm tra lại. Cảm ơn quý khách!")
        if nth == "call":
            return (f"Dạ chào quý khách {name}, {biz} đã nhắn hai lần về khoản công nợ {amount}"
                    f"{f' (quá hạn {late} ngày)' if late else ''}. Quý khách cho bên em xin ngày quý khách thanh toán "
                    "để bên em ghi nhận, hoặc báo nếu có vướng mắc gì. Cảm ơn quý khách!")
        return (f"Dạ chào quý khách {name}, khoản công nợ {amount} tại {biz}"
                f"{f' đã quá hạn {late} ngày' if late else ''}. Bên em mong quý khách thanh toán trong tuần này, "
                "hoặc báo giúp bên em ngày cụ thể để bên em sắp xếp. Cảm ơn quý khách!")
    return render


def _products(conn, customer_id):
    """Up to two product names of the customer's latest live, not cancelled order."""
    rows = conn.execute(text(f"""SELECT p.name FROM biz_orders o
      JOIN biz_order_lines l ON l.order_id = o.id AND {biz_metrics._LIVE.format(t="l")}
      JOIN biz_products p ON p.id = l.product_id AND {biz_metrics._LIVE.format(t="p")}
      WHERE o.id = (SELECT o2.id FROM biz_orders o2 WHERE o2.customer_id = CAST(:c AS uuid)
          AND NOT {biz_metrics._CANCELLED_SQL.format(col="o2.status")} AND {biz_metrics._LIVE.format(t="o2")}
          ORDER BY o2.ordered_at DESC, o2.id LIMIT 1)
      ORDER BY l.line_total_minor DESC, l.id LIMIT 2"""),
      {"c": str(customer_id), "cancelled": list(biz_metrics.CANCELLED)}).scalars().all()
    names = [n for n in (_clean(r, PRODUCT_CHARS) for r in rows) if n]
    return ", ".join(names)


def _customer_case(row):
    return row["subject_ref"] if row["subject_type"] == "customer" and row["subject_ref"] else None


def _buy_again(nth):
    def render(conn, row):
        customer = _customer_case(row)
        name = _clean(_customer(conn, customer), NAME_CHARS) if customer else ""
        if not name:
            return None
        biz = _business(conn)
        products = _products(conn, customer)
        if nth == 1:
            what = f"{products} quý khách dùng lần trước" if products else "hàng quý khách dùng lần trước"
            return (f"Dạ chào quý khách {name}, {biz} xin hỏi thăm: {what} chắc cũng sắp cần thay hoặc bổ sung. "
                    "Quý khách cần bên em giao thêm không ạ? Quý khách nhắn số lượng, bên em giao tận nơi.")
        what = f" {products}" if products else ""
        return (f"Dạ {biz} nhắn lại quý khách {name}: bên em vẫn sẵn hàng{what}. "
                "Quý khách cần đặt cứ nhắn bên em, bên em giao ngay. Cảm ơn quý khách!")
    return render


def _quote_follow(conn, row):
    customer = _customer_case(row)
    name = _clean(_customer(conn, customer), NAME_CHARS) if customer else ""
    if not name:
        return None
    return (f"Dạ chào quý khách {name}, {_business(conn)} xin hỏi quý khách đã xem báo giá bên em gửi hôm trước chưa ạ? "
            "Quý khách cần điều chỉnh gì cứ báo bên em, bên em sửa ngay.")


def _review_ask(conn, row):
    """ONE-197 (A3): thank a recent buyer, ask for a review (the organization's review link) and a referral. Only with
    a review link set (Xin đánh giá › cài đặt); otherwise the owner gets the case as before."""
    import review_asks  # imported late: review_asks -> app_outbox -> agent_staff
    url = review_asks.review_url(conn)
    customer = conn.scalar(text("SELECT customer_id FROM review_asks WHERE id = CAST(:id AS uuid)"),
                           {"id": row["subject_ref"]}) if row["subject_type"] == review_asks.SUBJECT else None
    name = _clean(_customer(conn, customer), NAME_CHARS) if customer else ""
    if not url or not name:
        return None
    return (f"Dạ chào quý khách {name}, {_business(conn)} cảm ơn quý khách đã mua hàng vừa rồi. Quý khách dùng thấy "
            f"ổn không ạ? Nếu hài lòng, quý khách giúp bên em một đánh giá tại đây: {url} . Quý khách biết ai cần "
            "máy in, mực in cứ giới thiệu bên em, bên em cảm ơn nhiều ạ!")


TEMPLATES = {
    ("collect", "remind1"): ("collect.remind1", _debt(1)),
    ("collect", "remind2"): ("collect.remind2", _debt(2)),
    ("collect", "remind3"): ("collect.remind3", _debt(3)),
    # ONE-140: a debt call beyond the owner's daily calls becomes one more message.
    ("collect", "call"): ("collect.call_msg", _debt("call")),
    ("repurchase", "contact"): ("repurchase.contact", _buy_again(1)),
    ("repurchase", "follow_up"): ("repurchase.follow_up", _buy_again(2)),
    ("quote", "follow_up"): ("quote.follow_up", _quote_follow),
    ("review_ask", "ask"): ("review_ask.ask", _review_ask),  # ONE-197 (A3)
}


def template_for(row):
    """(template key, render) for the case's current step, or None."""
    return TEMPLATES.get((row["process_key"], row["step_key"]))


# ---- settings -------------------------------------------------------------------------------------------------

def enabled(conn):
    return set(conn.execute(text("SELECT department FROM agent_departments")).scalars().all())


def set_enabled(conn, org, department, on, *, actor_id, request=None):
    if department not in SWITCHES:
        raise DraftError("department")
    if on:
        conn.execute(text("""INSERT INTO agent_departments(organization_id, department, enabled_by)
          VALUES (:org, :d, :by) ON CONFLICT DO NOTHING"""), {"org": org, "d": department, "by": actor_id})
    else:
        conn.execute(text("DELETE FROM agent_departments WHERE department=:d"), {"d": department})
    audit.record(conn, org, "agent_staff.department", actor_id=actor_id, request=request,
                 metadata={"department": department, "enabled": bool(on)})


def _agents(conn):
    """(role -> the agent that takes new cases, ids of every active agent)."""
    rows = conn.execute(text("SELECT role_key, id FROM agents WHERE status='active' ORDER BY role_key, created_at, id")).all()
    first = {}
    for r in rows:
        first.setdefault(r.role_key, r.id)
    return first, {r.id for r in rows}


def _owner(conn, org):
    return conn.scalar(text("""SELECT user_id FROM memberships WHERE organization_id=:org AND role='owner'
      AND status='active' AND deleted_at IS NULL ORDER BY created_at, user_id LIMIT 1"""), {"org": org})


def _give(conn, org, row, atype, aid, why):
    conn.execute(text("""UPDATE cases SET assignee_type=:t, assignee_id=:a, updated_at=now(), version=version+1
      WHERE id=:id"""), {"t": atype, "a": aid, "id": row["id"]})
    cases.event(conn, org, row["id"], "assign", actor_type="system", from_step=row["step_key"], note=why)
    audit.record(conn, org, "agent_staff.assign", actor_type="system", target_type="case", target_id=row["id"],
                 metadata={"process": row["process_key"], "step": row["step_key"], "assignee_type": atype})


def _step(row):
    process = processes.get(row["process_key"])
    return process.step(row["step_key"]) if process else None


# ---- the worker pass ------------------------------------------------------------------------------------------

def _is_call(step):
    return step.level == "person" and step.key in CALL_STEPS


def _value(conn, row):
    """Money at stake, to put the biggest calls first: the open debt of a collection case, else 0."""
    if row["process_key"] == "collect":
        r = _receivable(conn, row)
        return int(r["open"]) if r is not None else 0
    return 0


def calls_today(conn):
    return int(conn.scalar(text("""SELECT count(*) FROM case_events WHERE kind='assign' AND actor_type='system'
      AND note LIKE :n AND created_at >= ((now() AT TIME ZONE :tz)::date::timestamp AT TIME ZONE :tz)"""),
      {"n": CALL_NOTE + "%", "tz": biz_metrics._timezone(conn)}))


def _app_went_first(conn, org, row):
    """ONE-240: the app wrote to this customer by itself within the last days, so ONE writes later. The step is not late
    in the meantime (its deadline moves once to the end of the wait)."""
    import send_switches  # imported late (cycle)
    subject = _receivable(conn, row)
    customer = subject["customer_id"] if subject is not None else _customer_case(row)
    if not send_switches.app_wrote(conn, customer):
        return False
    if conn.execute(text("""UPDATE cases SET step_due_at = now() + make_interval(days => :d), updated_at = now(),
        version = version + 1 WHERE id = :id AND step_due_at IS NOT NULL
        AND step_due_at < step_started_at + make_interval(days => :d)"""),
                    {"id": row["id"], "d": send_switches.APP_FIRST}).rowcount:
        cases.event(conn, org, row["id"], "note", actor_type="system", from_step=row["step_key"],
                    note=f"App vừa tự nhắn khách này; ONE chờ {send_switches.APP_FIRST} ngày rồi mới soạn tin")
    return True


def _draft(conn, org, row, owner, counts):
    """Write the agent's message for the case's step once (no template or no data: the owner gets the case)."""
    found = template_for(row)
    if found is None:
        if owner is not None:
            _give(conn, org, row, "user", owner, "AI không làm được bước này, giao chủ")
            counts["to_owner"] += 1
        return
    key, render = found
    exists = conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM case_drafts WHERE case_id=:c AND step_key=:s
      AND step_started_at=:t)"""), {"c": row["id"], "s": row["step_key"], "t": row["step_started_at"]})
    # ONE-140: never two messages to the same case within MIN_GAP_HOURS (e.g. a debt call replaced by a message,
    # then the third reminder right after it).
    recent = conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM case_drafts WHERE case_id=:c AND status='sent'
      AND decided_at > now() - make_interval(hours => :h))"""), {"c": row["id"], "h": MIN_GAP_HOURS})
    if exists or recent or _app_went_first(conn, org, row):
        return
    import wording  # ONE-229: the owner's approved wording; imported late (cycle)
    try:
        with conn.begin_nested():
            body, facts = wording.write(conn, key, render, row)
    except Exception:  # noqa: BLE001 - one bad case must not stop the pass
        LOGGER.error("draft failed process=%s step=%s", row["process_key"], row["step_key"])
        return
    if not body:  # no data to write it from (e.g. the customer is gone): a person looks
        if owner is not None:
            _give(conn, org, row, "user", owner, "AI không đủ dữ liệu để soạn tin, giao chủ")
            counts["to_owner"] += 1
        return
    conn.execute(text("""INSERT INTO case_drafts(id, organization_id, case_id, step_key, step_started_at,
        template_key, body, agent_id, facts)
      VALUES (:id, :org, :c, :s, :t, :k, :b, :a, CAST(:f AS jsonb))"""),
                 {"id": uuid4(), "org": org, "c": row["id"], "s": row["step_key"], "t": row["step_started_at"],
                  "k": key, "b": body, "a": row["assignee_id"], "f": facts})
    cases.event(conn, org, row["id"], "note", actor_type="agent", actor_id=row["assignee_id"],
                from_step=row["step_key"], note="AI đã soạn tin, chờ chủ gửi (trang AI làm thay)")
    audit.record(conn, org, "agent_staff.draft", actor_type="agent", actor_id=row["assignee_id"],
                 target_type="case", target_id=row["id"], metadata={"template": key})
    counts["drafted"] += 1


def run(conn, org):
    """One pass for the organization (tenant transaction). Returns counts."""
    on = enabled(conn) & set(DEPARTMENT_ROLES)
    agents, active = _agents(conn)
    owner = _owner(conn, org)
    counts = {"to_agent": 0, "to_owner": 0, "calls": 0, "drafted": 0, "stale": 0, "purged": 0}
    calls = []  # (case row, agent that holds or will hold it)
    if on:
        rows = conn.execute(text("""SELECT * FROM cases WHERE status='open' AND assignee_type IS NULL
          AND department = ANY(:d) ORDER BY step_due_at NULLS LAST, created_at, id LIMIT :n FOR UPDATE SKIP LOCKED"""),
          {"d": sorted(on), "n": PER_PASS}).mappings().all()
        for row in rows:
            step = _step(row)
            if step is None or (step.level == "A" and step.check is not None):
                continue  # unknown, or a waiting step that moves on data
            agent = agents.get(DEPARTMENT_ROLES.get(row["department"]))
            if _is_call(step):  # with or without an agent: the daily cap holds either way
                calls.append((row, agent))
            elif step.level == "person" and template_for(row) and agent:
                _give(conn, org, row, "agent", agent, HANDOVER)
                counts["to_agent"] += 1
            elif owner is not None:
                _give(conn, org, row, "user", owner, "AI làm thay: bước cần người thật, giao chủ")
                counts["to_owner"] += 1
    rows = conn.execute(text("""SELECT * FROM cases c WHERE c.status='open' AND c.assignee_type='agent'
        AND EXISTS (SELECT 1 FROM case_events e WHERE e.case_id = c.id AND e.kind = 'assign'
          AND e.actor_type = 'system' AND e.note = :handover)
      ORDER BY c.step_started_at, c.id LIMIT :n FOR UPDATE OF c SKIP LOCKED"""),
      {"n": PER_PASS, "handover": HANDOVER}).mappings().all()
    for row in rows:
        step = _step(row)
        if step is None or (step.level == "A" and step.check is not None):
            continue  # waits on data with the agent; the next step decides
        if row["assignee_id"] not in active:
            if _is_call(step):
                calls.append((row, None))  # a call goes through the daily cap even when its agent stopped
            elif owner is not None:
                _give(conn, org, row, "user", owner, "Agent đã tạm dừng, giao chủ")
                counts["to_owner"] += 1
        elif _is_call(step):
            calls.append((row, row["assignee_id"]))
        else:
            _draft(conn, org, row, owner, counts)
    # ONE-140: the biggest calls go to the owner, up to CALLS_PER_DAY a day; the rest stay with the agent, which
    # writes one more message where a template exists (debt), else waits for tomorrow's slots.
    calls.sort(key=lambda item: (-_value(conn, item[0]), item[0]["step_started_at"], str(item[0]["id"])))
    slots = max(0, CALLS_PER_DAY - calls_today(conn)) if owner is not None else 0
    for row, agent in calls:
        if slots > 0:
            _give(conn, org, row, "user", owner, CALL_NOTE)
            slots -= 1
            counts["calls"] += 1
            continue
        if row["assignee_type"] == "agent" and row["assignee_id"] not in active:
            continue  # its agent stopped: waits for tomorrow's call slots, no message from a stopped agent
        if row["assignee_type"] is None:
            if agent is None:
                continue  # no agent to hold it: stays unassigned until a call slot frees up tomorrow
            _give(conn, org, row, "agent", agent, HANDOVER)  # waits for a call slot; a message where a template exists
            counts["to_agent"] += 1
            row = conn.execute(text("SELECT * FROM cases WHERE id=:id"), {"id": row["id"]}).mappings().one()
        if template_for(row):
            _draft(conn, org, row, owner, counts)
    counts["stale"] = mark_stale(conn)
    import wording  # ONE-229: imported late (cycle)
    counts["wordings"] = wording.learn(conn, org)  # before the retention below removes the messages
    import autonomy  # ONE-149: rules the owner approved take drafts in them; imported late (cycle)
    counts["auto"] = autonomy.run(conn, org)["taken"]
    import app_outbox  # ONE-153: close messages no app will send, then keep drafts an app still holds
    counts["outbox_closed"] = app_outbox.close_orphans(conn)
    counts["purged"] = conn.execute(text("""DELETE FROM case_drafts d WHERE d.status <> 'pending'
      AND d.decided_at < now() - make_interval(days => :d)
      AND NOT EXISTS (SELECT 1 FROM app_outbox o WHERE o.draft_id = d.id AND o.status IN ('queued', 'claimed'))"""),
                                     {"d": KEEP_DAYS}).rowcount
    return counts


def mark_stale(conn):
    """Pending drafts whose case left that step (moved, closed, cancelled) or went to someone else."""
    return conn.execute(text("""UPDATE case_drafts d SET status='stale', decided_at=now()
      FROM cases c WHERE c.id = d.case_id AND d.status='pending'
        AND (c.status <> 'open' OR c.step_key <> d.step_key OR c.step_started_at <> d.step_started_at
          OR c.assignee_type IS DISTINCT FROM 'agent')""")).rowcount


def due_organizations(engine):
    with engine.connect() as conn:
        return conn.execute(text("SELECT organization_id FROM agent_staff_due_organizations()")).scalars().all()


# ---- the owner's page -----------------------------------------------------------------------------------------

def pending(conn, limit=200):
    rows = conn.execute(text("""SELECT d.id, d.case_id, d.template_key, d.body, d.created_at, d.edited_at,
        c.title AS case_title,
        c.department, c.process_key, c.step_key, c.step_due_at, c.escalation
      FROM case_drafts d JOIN cases c ON c.id = d.case_id
      WHERE d.status='pending' AND c.status='open' AND c.step_key = d.step_key AND c.step_started_at = d.step_started_at
        AND c.assignee_type = 'agent'
      ORDER BY c.step_due_at NULLS LAST, d.created_at, d.id LIMIT :n"""), {"n": limit}).mappings().all()
    ids = [r["id"] for r in rows]
    # ONE-153: where the message stands with the sending app (queued, claimed) or why it came back (no_chat, failed).
    state = {str(d): s for d, s in conn.execute(text("""SELECT DISTINCT ON (draft_id) draft_id,
        coalesce(skip_reason, status) FROM app_outbox
      WHERE draft_id = ANY(:ids) ORDER BY draft_id, queued_at DESC, id"""), {"ids": ids}).all()} if ids else {}
    out = []
    for r in rows:
        step = _step(r)
        zalo = state.get(str(r["id"]))
        out.append({"id": str(r["id"]), "case_id": str(r["case_id"]), "template": r["template_key"],
                    "zalo": zalo if zalo in ("queued", "claimed", "no_chat", "failed", "app_sent", "app_off", "over_cap") else None,
                    "body": r["body"], "created_at": r["created_at"].isoformat(), "case_title": r["case_title"],
                    "edited": r["edited_at"] is not None,
                    "department": r["department"],
                    "department_name": processes.DEPARTMENT_NAMES.get(r["department"], r["department"]),
                    "step_title": step.title if step else r["step_key"],
                    "step_due_at": r["step_due_at"].isoformat() if r["step_due_at"] else None,
                    "overdue": r["escalation"] > 0})
    return out


def call_list(conn, user_id, limit=50):
    """Open call steps on this person: "Anh gọi hôm nay" (ONE-140)."""
    rows = conn.execute(text("""SELECT id, title, process_key, step_key, step_due_at, escalation FROM cases
      WHERE status='open' AND assignee_type='user' AND assignee_id=:u AND step_key = ANY(:steps)
      ORDER BY escalation DESC, step_due_at NULLS LAST, id LIMIT :n"""),
      {"u": user_id, "steps": list(CALL_STEPS), "n": limit}).mappings().all()
    out = []
    for r in rows:
        step = _step(r)
        if step is None or not _is_call(step):
            continue
        out.append({"case_id": str(r["id"]), "case_title": r["title"], "step_title": step.title,
                    "step_due_at": r["step_due_at"].isoformat() if r["step_due_at"] else None,
                    "overdue": r["escalation"] > 0})
    return out


def overview(conn):
    on = enabled(conn)
    agents, _active = _agents(conn)
    counts = {r.department: (int(r.agent), int(r.nobody)) for r in conn.execute(text("""SELECT department,
        count(*) FILTER (WHERE assignee_type='agent') AS agent, count(*) FILTER (WHERE assignee_type IS NULL) AS nobody
      FROM cases WHERE status='open' GROUP BY department"""))}
    return [{"department": d, "name": processes.DEPARTMENT_NAMES[d], "enabled": d in on,
             "has_agent": role in agents, "agent_cases": counts.get(d, (0, 0))[0],
             "unassigned": counts.get(d, (0, 0))[1], "work_only": d in WORK_ROLES} for d, role in SWITCHES.items()]


def _following(process, step):
    """The step a plain "Xong" moves to (same rule as a person's done, cases.staff_action)."""
    return next((n for n in step.next if n != processes.DONE and not process.step(n).form_only), None)


def _queued(conn, draft_id):
    """ONE-153: the owner sent this draft to the app (Gửi qua Zalo) and the app has not reported yet."""
    return conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM app_outbox WHERE draft_id=:id
      AND status IN ('queued', 'claimed'))"""), {"id": draft_id})


def decide(conn, org, draft_id, decision, *, user_id, request=None, by_rule=False):
    """The owner sent the message (the case moves on) or does the step himself (the case goes to him).
    by_rule (ONE-225): a rule he approved sent it; user_id is then the owner who approved the rule, and the case history
    says a rule did it, not him.
    Returns "sent", "skip" or "stale"."""
    if decision not in DECISIONS:
        raise DraftError("decision")
    draft = conn.execute(text("SELECT * FROM case_drafts WHERE id=:id FOR UPDATE"), {"id": draft_id}).mappings().first()
    if draft is None:
        raise DraftError("not_found")
    if draft["status"] != "pending":
        raise DraftError("decided")
    if _queued(conn, draft_id):
        raise DraftError("queued")
    row = conn.execute(text("SELECT * FROM cases WHERE id=:id FOR UPDATE"), {"id": draft["case_id"]}).mappings().first()
    if (row is None or row["status"] != "open" or row["step_key"] != draft["step_key"]
            or row["step_started_at"] != draft["step_started_at"] or row["assignee_type"] != "agent"):
        conn.execute(text("UPDATE case_drafts SET status='stale', decided_at=now() WHERE id=:id"), {"id": draft_id})
        return "stale"
    process = processes.get(row["process_key"])
    step = process.step(row["step_key"]) if process else None
    if decision == "sent" and row["process_key"] == "review_ask":
        # ONE-197: the message asked the customer; record it as the person would on the form (closes the case).
        import review_asks
        try:
            review_asks.record(conn, org, row["subject_ref"], "asked", user_id,
                               note="Đã gửi tin AI soạn: hỏi thăm, xin đánh giá và giới thiệu")
        except review_asks.Invalid:
            raise DraftError("step") from None
    elif decision == "sent":
        following = _following(process, step) if step is not None and step.form is None else None
        if following is None:
            raise DraftError("step")
        cases.advance(conn, org, row, following, actor_type="system" if by_rule else "user",
                      actor_id=None if by_rule else user_id,
                      note="Quy tắc tự quyền đã gửi tin AI soạn" if by_rule else "Chủ đã gửi tin do AI soạn")
    else:
        conn.execute(text("""UPDATE cases SET assignee_type='user', assignee_id=:u, updated_at=now(), version=version+1
          WHERE id=:id"""), {"u": user_id, "id": row["id"]})
        cases.event(conn, org, row["id"], "assign", actor_type="user", actor_id=user_id, from_step=row["step_key"],
                    note="Chủ tự làm bước này, không dùng tin AI soạn")
    conn.execute(text("""UPDATE case_drafts SET status=:s, decided_by=:u, decided_at=now() WHERE id=:id"""),
                 {"s": "sent" if decision == "sent" else "skipped", "u": user_id, "id": draft_id})
    audit.record(conn, org, f"agent_staff.{decision}", actor_type="system" if by_rule else "user",
                 actor_id=None if by_rule else user_id, request=request, target_type="case",
                 target_id=row["id"], metadata={"template": draft["template_key"]})
    return decision


def _live_draft(conn, draft_id):
    """(draft, case) for a pending draft whose case is still on that step with the agent; stale/decided raise."""
    draft = conn.execute(text("SELECT * FROM case_drafts WHERE id=:id FOR UPDATE"), {"id": draft_id}).mappings().first()
    if draft is None:
        raise DraftError("not_found")
    if draft["status"] != "pending":
        raise DraftError("decided")
    if _queued(conn, draft_id):
        raise DraftError("queued")
    row = conn.execute(text("SELECT * FROM cases WHERE id=:id FOR UPDATE"), {"id": draft["case_id"]}).mappings().first()
    if (row is None or row["status"] != "open" or row["step_key"] != draft["step_key"]
            or row["step_started_at"] != draft["step_started_at"] or row["assignee_type"] != "agent"):
        raise DraftError("stale")  # the worker marks it stale (mark_stale); the error rolls this transaction back
    return draft, row


def edit(conn, org, draft_id, body, *, user_id, request=None):
    """ONE-146: the owner rewrites the message before sending it. The agent's text is kept once (original_body)."""
    body = (body or "").strip()
    if not 1 <= len(body) <= MAX_BODY:
        raise DraftError("body")
    draft, _row = _live_draft(conn, draft_id)
    if body == draft["body"]:
        return "unchanged"
    conn.execute(text("""UPDATE case_drafts SET original_body = COALESCE(original_body, body), body=:b,
        edited_by=:u, edited_at=now() WHERE id=:id"""), {"b": body, "u": user_id, "id": draft_id})
    audit.record(conn, org, "agent_staff.edit", actor_id=user_id, request=request, target_type="case",
                 target_id=draft["case_id"], metadata={"template": draft["template_key"], "length": len(body)})
    return "edited"


def redraft(conn, org, draft_id, *, user_id, request=None):
    """ONE-146: AI writes the message again from today's data (e.g. the customer paid part of the debt). The template
    stays the same; an edit by the owner is replaced (the agent's first text stays in original_body)."""
    draft, row = _live_draft(conn, draft_id)
    found = TEMPLATES.get((row["process_key"], row["step_key"]))
    if found is None or found[0] != draft["template_key"]:
        raise DraftError("step")
    import wording  # imported late (cycle)
    try:
        with conn.begin_nested():
            body, facts = wording.write(conn, found[0], found[1], row)
    except Exception:  # noqa: BLE001 - a failed render leaves the draft as it was
        LOGGER.error("redraft failed process=%s step=%s", row["process_key"], row["step_key"])
        raise DraftError("no_data") from None
    if not body:
        raise DraftError("no_data")
    conn.execute(text("""UPDATE case_drafts SET body=:b, facts=CAST(:f AS jsonb), edited_by=NULL, edited_at=NULL
      WHERE id=:id"""), {"b": body, "f": facts, "id": draft_id})
    audit.record(conn, org, "agent_staff.redraft", actor_id=user_id, request=request, target_type="case",
                 target_id=draft["case_id"], metadata={"template": draft["template_key"]})
    return "redrafted"


def decide_many(conn, org, ids, decision, *, user_id, request=None):
    if not 1 <= len(ids) <= MAX_DECIDE or len(set(ids)) != len(ids):
        raise DraftError("ids")
    out = {"sent": 0, "skip": 0, "stale": 0, "failed": 0}
    for draft_id in ids:
        try:
            with conn.begin_nested():
                out[decide(conn, org, draft_id, decision, user_id=user_id, request=request)] += 1
        except (DraftError, cases.CaseError):
            out["failed"] += 1
    return out


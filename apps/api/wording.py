"""ONE learns the owner's wording (ONE-229, DATA-CONTRACT §153). No model.

A message ONE writes is kept with its pattern: the same text with {khach}, {so_tien}… where the values were. When the
owner rewrites messages before sending them, the sentences he changed are compared as patterns, so the same change made
for several customers is recognised although names and amounts differ. ONE then proposes it; nothing changes until the
owner approves. An approved change replaces those sentences in new messages of that template, for his organization only.

The templates themselves (agent_staff.TEMPLATES) stay code. A change is part of the hash an A+ rule was approved with
(autonomy.live_hashes), so approving one stops the running rule of that template until the owner approves it again.
"""
import json
import re
import unicodedata
from collections import defaultdict
from difflib import SequenceMatcher
from uuid import uuid4

import agent_staff
import audit
import support
import text_guard
from sqlalchemy import text

LEARN_MIN = 3       # the same change for this many customers
LEARN_ROWS = 500
DROP_DAYS = 30
DROP_MIN = 5        # the owner did the step himself this often, and at least as often as he sent the message
MAX_TO = 700
MAX_PATTERN = 3000  # case_drafts.facts holds 8000 characters in all
LABELS = {"khach": "tên khách", "cong_ty": "tên công ty", "so_tien": "số tiền", "den_han": "ngày đến hạn",
          "qua_han": "số ngày quá hạn", "hang": "hàng khách mua", "link": "link đánh giá"}
# What a message of each process can name.
ALLOWED = {"collect": {"khach", "cong_ty", "so_tien", "den_han", "qua_han"},
           "repurchase": {"khach", "cong_ty", "hang"}, "quote": {"khach", "cong_ty"},
           "review_ask": {"khach", "cong_ty", "link"}}
KEEP = {"khach", "so_tien", "link"}  # a change never loses these from the sentences it replaces
TITLES = {"collect.remind1": "Nhắc nợ lần 1", "collect.remind2": "Nhắc nợ lần 2", "collect.remind3": "Nhắc nợ lần 3",
          "collect.call_msg": "Nhắc nợ thay cuộc gọi", "repurchase.contact": "Mời mua lại",
          "repurchase.follow_up": "Mời mua lại, nhắn lần 2", "quote.follow_up": "Nhắc báo giá",
          "review_ask.ask": "Xin đánh giá"}
_SLOT = re.compile(r"\{(" + "|".join(LABELS) + r")\}")
_END = re.compile(r"(?<=[.!?])\s+")
# 30/12, 30 tháng 12, 1.500.000 without a unit, or an account number
_NUMBER = re.compile(r"\d{1,2}\s*[/-]\s*\d{1,2}|\d{1,2}\s*(?:tháng|thang)\s*\d|\d{1,3}(?:[.,]\d{3})+|\d{6,}", re.IGNORECASE)


class WordingError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _flat(value):
    return " ".join(unicodedata.normalize("NFC", value or "").split())


def _process(key):
    return key.split(".")[0]


def slots(value):
    return set(_SLOT.findall(value))


def _values(conn, row):
    """What this case's message is filled with, by the same helpers the templates use."""
    process, customer, out = row["process_key"], agent_staff._customer_case(row), {}
    if process == "collect":
        debt = agent_staff._receivable(conn, row)
        if debt is not None:
            customer = debt["customer_id"]
            out["so_tien"] = agent_staff._vnd(debt["open"])
            if debt["due_date"]:
                out["den_han"] = debt["due_date"].strftime("%d/%m/%Y")
                late = (agent_staff._today(conn) - debt["due_date"]).days
                if late > 0:
                    out["qua_han"] = f"{late} ngày"
    elif process == "repurchase" and customer:
        out["hang"] = agent_staff._products(conn, customer)
    elif process == "review_ask":
        import review_asks  # imported late (cycle)
        out["link"] = review_asks.review_url(conn)
        customer = conn.scalar(text("SELECT customer_id FROM review_asks WHERE id = CAST(:id AS uuid)"),
                               {"id": row["subject_ref"]})
    out["khach"] = agent_staff._clean(agent_staff._customer(conn, customer), agent_staff.NAME_CHARS)
    business = agent_staff._business(conn)
    out["cong_ty"] = "" if business == "bên em" else business  # "bên em" is also a plain word of the templates
    return {k: _flat(v) for k, v in out.items() if v}


def pattern(body, values):
    """The text with each value replaced by its slot (whole words, the longest value first)."""
    body = _flat(body)
    by_value = {}
    for slot, value in values.items():
        by_value.setdefault(value, slot)
    if not by_value:
        return body
    any_value = "|".join(re.escape(v) for v in sorted(by_value, key=len, reverse=True))
    return re.sub(rf"(?<!\w)(?:{any_value})(?!\w)", lambda m: "{" + by_value[m.group(0)] + "}", body)


def fill(value, values):
    return _SLOT.sub(lambda m: values[m.group(1)], value)


def sentences(value):
    return [s for s in _END.split(value) if s]


def apply(value, wordings, values=None):
    """The pattern with the approved changes. A change may build on another one, whichever was approved first, so they
    are tried until none fits any more, each at most once. One that names something this message has no value for (e.g.
    no due date) is left out."""
    now = sentences(value)
    left = [(sentences(w["from_text"]), sentences(w["to_text"])) for w in wordings
            if values is None or not slots(w["to_text"]) - set(values)]
    while True:
        for change in left:
            old, new = change
            at = next((i for i in range(len(now) - len(old) + 1) if now[i:i + len(old)] == old), None)
            if at is not None:
                now[at:at + len(old)] = new
                left.remove(change)
                break
        else:
            return " ".join(now)


def active(conn, key=None):
    rows = conn.execute(text("""SELECT id, template_key, from_text, to_text FROM message_wordings
      WHERE status='active' AND (CAST(:k AS text) IS NULL OR template_key = :k) ORDER BY decided_at, id"""),
                        {"k": key}).mappings().all()
    return rows


def write(conn, key, render, row):
    """(message, facts) for this case: the template's text with the owner's approved wording. (None, None): no data."""
    body = render(conn, row)
    if not body:
        return None, None
    values = _values(conn, row)
    base = used = pattern(body, values)
    changed = apply(base, active(conn, key), values)
    if changed and changed != base:
        used, body = changed, fill(changed, values)
    # "pattern" is what this message says (learn() compares with it); "base" is the template before any change.
    return body[:agent_staff.MAX_BODY], json.dumps({"base": base, "pattern": used[:MAX_PATTERN], "values": values}, ensure_ascii=False)


# ---- what the owner changed -----------------------------------------------------------------------------------------

def changes(base, edited):
    """[(sentences before, sentences after)] between two patterns."""
    a, b, out = sentences(base), sentences(edited), []
    for op, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        if op == "replace" and i2 - i1 == j2 - j1:
            out += [(x, y) for x, y in zip(a[i1:i2], b[j1:j2], strict=True) if x != y]
        elif op == "insert":  # a new sentence belongs to the one before it, else to the one after it
            if i1 > 0:
                out.append((a[i1 - 1], " ".join([a[i1 - 1], *b[j1:j2]])))
            elif a:
                out.append((a[0], " ".join([*b[j1:j2], a[0]])))
        else:
            out.append((" ".join(a[i1:i2]), " ".join(b[j1:j2])))
    return out


def problem(key, before, after):
    """Why this change cannot become part of a template, or None."""
    if not before or before == after or len(after) > MAX_TO:
        return "text"
    left = _SLOT.sub("", after)
    if "{" in left or "}" in left or slots(after) - ALLOWED.get(_process(key), set()):
        return "slot"
    if (slots(before) & KEEP) - slots(after):
        return "keep"
    if text_guard.has_link(left):
        return "link"
    if support.mask(left)[1]:
        return "personal"
    # An amount or a date typed by hand is one customer's, not the template's.
    if text_guard.PRICE.search(left) or text_guard.PRICE_WORDS.search(left) or _NUMBER.search(left) or text_guard.PHONE_LIKE.search(left):
        return "number"
    return None


def learn(conn, org):
    """Propose the changes the owner made for LEARN_MIN customers. Returns how many are new. A change he already
    decided is never proposed again."""
    if not conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM case_drafts WHERE status='sent' AND edited_at IS NOT NULL
        AND facts IS NOT NULL AND decided_at > now() - interval '1 day')""")):
        return 0
    rows = conn.execute(text("""SELECT template_key, case_id, body, facts FROM case_drafts
      WHERE status='sent' AND edited_at IS NOT NULL AND facts IS NOT NULL ORDER BY decided_at DESC, id LIMIT :n"""),
                        {"n": LEARN_ROWS}).mappings().all()
    seen = defaultdict(set)
    for r in rows:
        values = r["facts"].get("values") or {}
        who = values.get("khach") or str(r["case_id"])
        for before, after in changes(r["facts"].get("pattern") or "", pattern(r["body"], values)):
            if problem(r["template_key"], before, after) is None:
                seen[(r["template_key"], before, after)].add(who)
    new = 0
    for (key, before, after), who in seen.items():
        if len(who) < LEARN_MIN:
            continue
        fresh = conn.scalar(text("""INSERT INTO message_wordings(id, organization_id, template_key, from_text, to_text,
            status, seen) VALUES (:id, :org, :k, :f, :t, 'proposed', :n)
          ON CONFLICT (organization_id, template_key, md5(from_text), md5(to_text)) DO UPDATE SET seen = EXCLUDED.seen
            WHERE message_wordings.status = 'proposed' AND message_wordings.seen <> EXCLUDED.seen
          RETURNING (xmax = 0)"""), {"id": uuid4(), "org": org, "k": key, "f": before, "t": after, "n": len(who)})
        if fresh:
            new += 1
            audit.record(conn, org, "agent_staff.wording_proposed", actor_type="system",
                         metadata={"template": key, "seen": len(who)})
    return new


# ---- the owner decides ----------------------------------------------------------------------------------------------

def _turn_on(conn, org, row_id, key, before, *, user_id, request):
    conn.execute(text("""UPDATE message_wordings SET status='off', decided_by=:u, decided_at=clock_timestamp()
      WHERE status='active' AND template_key=:k AND from_text=:f AND id <> :id"""),
                 {"u": user_id, "k": key, "f": before, "id": row_id})
    conn.execute(text("""UPDATE message_wordings SET status='active', decided_by=:u, decided_at=clock_timestamp()
      WHERE id=:id"""), {"u": user_id, "id": row_id})
    audit.record(conn, org, "agent_staff.wording_on", actor_id=user_id, request=request,
                 metadata={"template": key, "wording": str(row_id)})


def _add(conn, org, key, before, after, *, user_id, request):
    code = problem(key, before, after)
    if code:
        raise WordingError(code)
    row_id = conn.scalar(text("""INSERT INTO message_wordings(id, organization_id, template_key, from_text, to_text,
        status, decided_by, decided_at) VALUES (:id, :org, :k, :f, :t, 'off', :u, now())
      ON CONFLICT (organization_id, template_key, md5(from_text), md5(to_text)) DO UPDATE SET seen=message_wordings.seen
      RETURNING id"""), {"id": uuid4(), "org": org, "k": key, "f": before, "t": after, "u": user_id})
    _turn_on(conn, org, row_id, key, before, user_id=user_id, request=request)
    return row_id


def _lock(conn, org):
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('message_wordings:' || :o, 0))"), {"o": str(org)})


def decide(conn, org, wording_id, on, *, after=None, user_id, request=None):
    """The owner uses a proposed (or an earlier) change, in his own words when `after` differs, or turns it off."""
    _lock(conn, org)
    row = conn.execute(text("SELECT * FROM message_wordings WHERE id=:id FOR UPDATE"), {"id": wording_id}).mappings().first()
    if row is None:
        raise WordingError("not_found")
    key, before = row["template_key"], row["from_text"]
    if not on:
        if row["status"] == "off":
            return "off"
        _turn_off(conn, org, row, user_id=user_id, request=request)
        return "off"
    after = row["to_text"] if after is None else _flat(after)
    if after != row["to_text"]:
        _add(conn, org, key, before, after, user_id=user_id, request=request)
        if row["status"] == "proposed":
            _turn_off(conn, org, row, user_id=user_id, request=request)
        return "active"
    if row["status"] != "active":
        _turn_on(conn, org, row["id"], key, before, user_id=user_id, request=request)
    return "active"


def _turn_off(conn, org, row, *, user_id, request):
    conn.execute(text("""UPDATE message_wordings SET status='off', decided_by=:u, decided_at=clock_timestamp()
      WHERE id=:id"""), {"u": user_id, "id": row["id"]})
    audit.record(conn, org, "agent_staff.wording_off", actor_id=user_id, request=request,
                 metadata={"template": row["template_key"], "wording": str(row["id"])})


def current(conn, key):
    """The sentences this template writes now: the template as last seen in a message, with today's changes; [] before
    the first message."""
    last = conn.scalar(text("""SELECT facts->>'base' FROM case_drafts WHERE template_key=:k AND facts IS NOT NULL
      ORDER BY created_at DESC, id LIMIT 1"""), {"k": key})
    return sentences(apply(last, active(conn, key))) if last else []


def rewrite(conn, org, key, before, after, *, user_id, request=None):
    """The owner changes one sentence of a template himself."""
    if key not in TITLES:
        raise WordingError("template")
    _lock(conn, org)
    if before not in current(conn, key):
        raise WordingError("changed")
    _add(conn, org, key, before, _flat(after), user_id=user_id, request=request)
    return "active"


def overview(conn):
    rows = conn.execute(text("""SELECT id, template_key, from_text, to_text, status, seen, decided_at
      FROM message_wordings ORDER BY created_at DESC, id LIMIT 200""")).mappings().all()
    counts = {r.template_key: (int(r.sent), int(r.skipped)) for r in conn.execute(text("""SELECT template_key,
        count(*) FILTER (WHERE status='sent') AS sent, count(*) FILTER (WHERE status='skipped') AS skipped
      FROM case_drafts WHERE decided_at > now() - make_interval(days => :d) GROUP BY template_key"""),
      {"d": DROP_DAYS})}
    out = []
    for key, title in TITLES.items():
        sent, skipped = counts.get(key, (0, 0))
        out.append({"template": key, "title": title, "sentences": current(conn, key),
                    "slots": [s for s in LABELS if s in ALLOWED[_process(key)]],
                    "sent": sent, "skipped": skipped, "often_dropped": skipped >= DROP_MIN and skipped >= sent,
                    "wordings": [{"id": str(r["id"]), "from": r["from_text"], "to": r["to_text"], "status": r["status"],
                                  "seen": r["seen"]} for r in rows if r["template_key"] == key]})
    return {"labels": LABELS, "templates": out, "proposed": sum(r["status"] == "proposed" for r in rows)}

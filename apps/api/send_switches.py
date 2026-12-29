"""ONE-161: the owner's switches per kind of outgoing message, and the log of what the apps sent (DATA-CONTRACT §110).

Founder 15/12/2026 14:11 VN: ONE decides what goes out; the department apps only send. The owner turns each kind of
message on or off on the "Tin gửi đi" page; the master switch `customer_all` stops every kind sent to customers at once
(the owner's own morning brief keeps going).

- No row = on (what every app did before this page). Only the owner changes a switch; each change is audited.
- ONE's own queued messages (app_outbox, "Gửi qua Zalo") obey the switches inside ONE: a paused kind is not handed
  to the app; a message held longer than HOLD_MAX is cancelled and goes back to the owner (the draft stays pending).
- What the apps send by themselves (ZNS rounds, OA broadcasts, the morning brief) they check against
  GET /ext/v1/send-switches before each round, and report with POST /ext/v1/sent-log (scope sends.log).
- The log names a customer only by its code in the app's software; the page shows the name ONE already synced for that
  code from the app's customer source. Broadcasts carry a count. Rows older than KEEP_DAYS are deleted.
Nothing here sends anything or calls a model.
"""
import re
from datetime import timedelta
from uuid import uuid4

import audit
import support
from sqlalchemy import text

MASTER = "customer_all"
# kind -> (label, who receives it, channel shown, what it is)
KINDS = {
    "debt_reminder": ("Nhắc nợ", "customer", "Zalo Bot · app Bán hàng", "Khoản quá hạn, từ quy trình Thu nợ"),
    "repurchase": ("Nhắc mực / mua lại", "customer", "Zalo Bot · app Bán hàng",
                   "Bỏ khách vừa gọi, còn mực, có hợp đồng"),
    "other_message": ("Tin ONE soạn khác", "customer", "Zalo Bot · app Bán hàng", "Hỏi lại báo giá và tin khác"),
    "oa_broadcast": ("Tin Zalo OA hàng loạt", "customer", "Zalo OA · app Marketing",
                     "Chiến dịch cho người theo dõi OA"),
    "zns_debt": ("Nhắc nợ qua ZNS", "customer", "ZNS · app Bán hàng", "Cho khách chưa nhắn Zalo Bot"),
    "zns_repair_done": ("Báo sửa xong", "customer", "ZNS · app Bán hàng", "Khi phiếu chuyển sửa xong chờ trả"),
    "zns_followup": ("Hỏi thăm + mời đánh giá", "customer", "ZNS · app Bán hàng",
                     "Sau sửa 2–7 ngày, ONE chọn khách, chủ duyệt đợt trong app"),
    "zns_order_confirm": ("Xác nhận đơn hàng", "customer", "ZNS · app Bán hàng", "App tự gửi khi đơn chốt"),
    "morning_brief": ("Bản tin sáng ONE", "internal", "Zalo · app Bán hàng", "07:45, không bị công tắc tổng dừng"),
    "morning_brief_backup": ("Bản tin dự phòng của app", "internal", "Zalo · app Bán hàng",
                             "Chỉ gửi khi 9:00 chưa có bản ONE"),
}
ALL = (MASTER, *KINDS)
CHANNELS = ("zalo_bot", "zns", "zalo_oa", "zalo", "email")
STATUSES = ("sent", "failed", "blocked")
REF_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}")
REASON_RE = re.compile(r"[a-z][a-z0-9_]{0,29}")
HOLD_MAX = timedelta(hours=24)
KEEP_DAYS = 90
MAX_ITEMS = 200
TODAY = ("(CAST(now() AT TIME ZONE 'Asia/Ho_Chi_Minh' AS date)::timestamp AT TIME ZONE 'Asia/Ho_Chi_Minh')")


class Invalid(ValueError):
    """Refused input; the message is a short field name."""


def outbox_kind(template_key):
    """The switch of a message ONE wrote (case_drafts.template_key)."""
    head = (template_key or "").split(".", 1)[0]
    return {"collect": "debt_reminder", "repurchase": "repurchase"}.get(head, "other_message")


def outbox_kind_sql(col):
    """outbox_kind in SQL, for a template_key column."""
    return (f"(CASE split_part({col}, '.', 1) WHEN 'collect' THEN 'debt_reminder' "
            f"WHEN 'repurchase' THEN 'repurchase' ELSE 'other_message' END)")


# ONE-240 (ADR-0010 luật 5): care messages an app sent by itself. The app does not send ONE's message to a customer it
# wrote to within APP_FIRST days, so ONE does not write one either.
CARE = ("debt_reminder", "zns_debt", "repurchase", "zns_followup")
APP_FIRST = 7


def app_wrote_sql(customer):
    """SQL: the sending app wrote to this customer (biz_customers id expression) within APP_FIRST days."""
    return f"""EXISTS (SELECT 1 FROM sent_messages m JOIN connected_apps ma ON ma.id = m.app_id
      JOIN biz_customers mc ON mc.source_id = ma.customer_source_id AND mc.external_id = m.customer_code
      WHERE mc.id = {customer} AND m.status = 'sent' AND m.kind IN ({", ".join(f"'{k}'" for k in CARE)})
        AND m.sent_at > now() - make_interval(days => {APP_FIRST}))"""


def app_wrote(conn, customer_id):
    return customer_id is not None and bool(conn.scalar(text("SELECT " + app_wrote_sql("CAST(:c AS uuid)")),
                                                        {"c": str(customer_id)}))


def paused(conn):
    """Kinds the apps may not send now."""
    return sorted(k for k, on in effective(conn).items() if not on)


def stored(conn):
    """{kind: row} of the organization's switches that were ever changed."""
    rows = conn.execute(text("SELECT kind, enabled, changed_at FROM send_switches")).mappings().all()
    return {r["kind"]: dict(r) for r in rows}


def effective(conn, rows=None):
    """{kind: bool}: what the apps may send now. A customer kind is on only when it and the master switch are on."""
    rows = stored(conn) if rows is None else rows
    master = rows.get(MASTER, {}).get("enabled", True)
    out = {}
    for kind, (_, audience, _, _) in KINDS.items():
        on = rows.get(kind, {}).get("enabled", True)
        out[kind] = bool(on and (master or audience != "customer"))
    return out


def view(conn):
    """The page's switches: master first, then each kind with its own and effective state."""
    rows = stored(conn)
    live = effective(conn, rows)
    master = rows.get(MASTER, {})
    out = {"customer_all": {"enabled": master.get("enabled", True), "changed_at": master.get("changed_at")}, "kinds": []}
    for kind, (label, audience, channel, note) in KINDS.items():
        row = rows.get(kind, {})
        out["kinds"].append({"kind": kind, "label": label, "audience": audience, "channel": channel, "note": note,
                             "enabled": row.get("enabled", True), "effective": live[kind],
                             "changed_at": row.get("changed_at")})
    return out


def set_switch(conn, org, kind, enabled, *, user_id, request=None):
    if kind not in ALL:
        raise Invalid("kind")
    conn.execute(text("""INSERT INTO send_switches(organization_id, kind, enabled, changed_by)
      VALUES (:org, :k, :on, :u) ON CONFLICT (organization_id, kind)
      DO UPDATE SET enabled = EXCLUDED.enabled, changed_by = EXCLUDED.changed_by, changed_at = now()"""),
                 {"org": org, "k": kind, "on": bool(enabled), "u": user_id})
    audit.record(conn, org, "send_switch.set", actor_id=user_id, request=request,
                 metadata={"kind": kind, "enabled": bool(enabled)})


def _item(raw):
    if not isinstance(raw, dict):
        raise Invalid("item")
    ref, kind, channel, status = raw.get("id"), raw.get("kind"), raw.get("channel"), raw.get("status")
    if not isinstance(ref, str) or not REF_RE.fullmatch(ref):
        raise Invalid("id")
    if kind not in KINDS:
        raise Invalid("kind")
    if channel not in CHANNELS:
        raise Invalid("channel")
    if status not in STATUSES:
        raise Invalid("status")
    reason = raw.get("reason")
    if reason is not None and (not isinstance(reason, str) or not REASON_RE.fullmatch(reason)):
        raise Invalid("reason")
    code = raw.get("customer_code")
    if code is not None and (not isinstance(code, str) or not 0 < len(code.strip()) <= 200):
        raise Invalid("customer_code")
    count = raw.get("recipients")
    if count is not None and (type(count) is not int or not 0 <= count <= 1_000_000):
        raise Invalid("recipients")
    return {"ref": ref, "kind": kind, "channel": channel, "status": status, "reason": reason,
            "code": code.strip() if code else None, "count": count, "at": raw.get("at")}


def record(conn, org, app_id, items):
    """Store the app's report of what it sent. The same id again is ignored. Returns {"stored", "repeated"}."""
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise Invalid("items")
    parsed = [_item(i) for i in items]
    stored_n = 0
    for p in parsed:
        n = conn.execute(text("""INSERT INTO sent_messages(id, organization_id, app_id, app_ref, kind, channel,
            customer_code, recipients, status, reason, sent_at)
          VALUES (:id, :org, :app, :ref, :kind, :ch, :code, :n, :st, :reason, :at)
          ON CONFLICT (organization_id, app_id, app_ref) DO NOTHING"""),
                         {"id": uuid4(), "org": org, "app": app_id, "ref": p["ref"], "kind": p["kind"],
                          "ch": p["channel"], "code": p["code"], "n": p["count"], "st": p["status"],
                          "reason": p["reason"], "at": p["at"]}).rowcount
        stored_n += n
    conn.execute(text("DELETE FROM sent_messages WHERE sent_at < now() - make_interval(days => :d)"),
                 {"d": KEEP_DAYS})
    return {"stored": stored_n, "repeated": len(parsed) - stored_n}


def _name_sql(code, source):
    return f"""(SELECT c.display_name FROM biz_customers c JOIN data_sources ds ON ds.id = c.source_id
      WHERE c.source_id = {source} AND c.external_id = {code} AND ds.deleted_at IS NULL LIMIT 1)"""


def _who(name):
    """A synced customer name as shown on the page: level-R values (phone, tax code) masked."""
    return support.mask(name)[0][:120] if name else "Khách (chưa đồng bộ tên)"


def today(conn):
    """Today's messages (Vietnam day), newest first: ONE's queued ones (app_outbox) and those the apps reported."""
    live = effective(conn)
    outbox = conn.execute(text(f"""SELECT o.id, o.template_key, o.status, o.skip_reason, o.queued_at, o.claimed_at, o.done_at,
        a.name AS app_name, {_name_sql("o.customer_code", "o.source_id")} AS customer, o.case_id
      FROM app_outbox o JOIN connected_apps a ON a.id = o.app_id
      WHERE o.queued_at >= {TODAY} OR o.done_at >= {TODAY} OR o.status IN ('queued', 'claimed')
      ORDER BY o.queued_at DESC, o.id LIMIT 300""")).mappings().all()
    reported = conn.execute(text(f"""SELECT m.id, m.kind, m.channel, m.status, m.reason, m.recipients, m.sent_at,
        m.customer_code IS NOT NULL AS has_customer, a.name AS app_name,
        {_name_sql("m.customer_code", "a.customer_source_id")} AS customer
      FROM sent_messages m JOIN connected_apps a ON a.id = m.app_id
      WHERE m.sent_at >= {TODAY} ORDER BY m.sent_at DESC, m.id LIMIT 500""")).mappings().all()
    rows = []
    for r in outbox:
        kind = outbox_kind(r["template_key"])
        status = {"queued": "queued", "claimed": "sending", "sent": "sent", "no_chat": "failed",
                  "failed": "failed", "cancelled": "cancelled", "skipped": "blocked"}[r["status"]]
        reason = {"no_chat": "no_chat", "failed": "app_error", "skipped": r["skip_reason"]}.get(r["status"])
        if r["status"] == "queued" and not live[kind]:
            status, reason = "held", "switch_off"
        rows.append({"id": str(r["id"]), "source": "one", "kind": kind, "channel": "zalo_bot", "status": status,
                     "reason": reason, "at": r["done_at"] or r["claimed_at"] or r["queued_at"],
                     "to": _who(r["customer"]), "recipients": None,
                     "app": r["app_name"], "case_id": str(r["case_id"])})
    for r in reported:
        audience = KINDS[r["kind"]][1]
        to = _who(r["customer"]) if r["has_customer"] else (
            "Giám đốc (nội bộ)" if audience == "internal" else "Người theo dõi OA")
        rows.append({"id": str(r["id"]), "source": "app", "kind": r["kind"], "channel": r["channel"],
                     "status": r["status"], "reason": r["reason"], "at": r["sent_at"], "to": to,
                     "recipients": r["recipients"], "app": r["app_name"], "case_id": None})
    rows.sort(key=lambda x: x["at"], reverse=True)
    counts = {k: 0 for k in ("sent", "queued", "failed", "blocked")}
    for r in rows:
        bucket = {"sending": "queued", "held": "queued", "cancelled": "blocked"}.get(r["status"], r["status"])
        counts[bucket] += 1
    counts["approve"] = conn.scalar(text("SELECT count(*) FROM case_drafts WHERE status = 'pending'"))
    for r in rows:
        r["at"] = r["at"].isoformat()
    return {"rows": rows, "counts": counts}

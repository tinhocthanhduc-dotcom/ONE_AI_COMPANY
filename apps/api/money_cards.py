"""Decision cards with money on the home page (ONE-210, DATA-CONTRACT §137).

The owner's messages and calls of the day gathered into a few cards, each with the money at stake and one button. The
"send" card posts the ids it lists to POST /org/agent-staff/drafts/zalo (ONE-195), so nothing here sends or changes
anything: the owner sees every message in the card and each ticked one is his approval of that message (GOVERNANCE).

One read-only pass over the pending drafts (agent_staff.pending) sorts each message:
- app: already with the sending app (queued or claimed); counted, never offered again;
- changed: a debt message whose amount is no longer the open debt (the customer paid part of it, or all): to be written
  again, never sent from the card;
- hand: the app cannot send it (no sending app, no customer code, no Zalo chat, it failed before, or the owner paused
  the kind): copied or called by the owner;
- ready: everything else, at most MAX_DECIDE per card, the most money first.
A card whose figures come from a source not synced for STALE_HOURS offers no button: a customer who paid since then
must not be reminded. The send itself checks both again (app_outbox.queue, draft_facts.check): a page left open since
the morning cannot send an old amount. (Incident 22/12/2026: the app key was replaced and the data stood still for two days.)

Money: a debt message = the open debt; a buy-again message = the customer's latest order (what they bought last time,
not a forecast). Other kinds carry no figure. Owner only: customer names and amounts (level R); no model is called.
"""
import agent_staff
import app_outbox
import biz_metrics
import draft_facts
import send_switches
from fastapi import APIRouter, Request
from sqlalchemy import text
from tenant import TenantContext

router = APIRouter()
STALE_HOURS = draft_facts.STALE_HOURS
KINDS = ("collect", "repurchase", "quote", "review_ask")


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _engine():
    from main import engine  # imported late: main includes this router
    return engine()


def _message_card(conn, kind, drafts, rows, app, switches):
    money = draft_facts.MONEY.get(kind)
    paused = not switches[send_switches.outbox_kind(kind)]
    ready, sources = [], set()
    counts = {"app": 0, "changed": 0, "hand": 0}
    hand_minor = 0
    for d in drafts:
        row = rows[d["case_id"]]
        amount, source = money(conn, row) if money else (None, None)
        if source is not None:
            sources.add(source)
        if d["zalo"] in ("queued", "claimed"):
            counts["app"] += 1
        elif kind == "collect" and draft_facts.old_amount(d["body"], amount):
            counts["changed"] += 1
        elif (paused or app is None or d["zalo"] in ("no_chat", "failed", "app_sent", "app_off")
              or not app_outbox._customer_code(conn, row, app["customer_source_id"])):
            counts["hand"] += 1
            hand_minor += amount or 0
        else:
            ready.append({"id": d["id"], "case_id": d["case_id"], "title": d["case_title"], "body": d["body"],
                          "amount_minor": amount})
    ready.sort(key=lambda i: (-(i["amount_minor"] or 0), i["id"]))
    items = ready[:agent_staff.MAX_DECIDE]
    synced_at, stale = draft_facts.synced(conn, sources)
    return {"kind": kind, "items": items, "ready": len(ready),
            "amount_minor": sum(i["amount_minor"] or 0 for i in items) if money else None,
            "with_app": counts["app"], "changed": counts["changed"], "hand": counts["hand"],
            "hand_minor": hand_minor if money else None, "paused": paused, "synced_at": synced_at, "stale": stale}


def _call_card(conn, user_id):
    calls = agent_staff.call_list(conn, user_id)
    if not calls:
        return None
    rows = _cases(conn, [c["case_id"] for c in calls])
    items, sources = [], set()
    for c in calls:
        row = rows[c["case_id"]]
        amount, source = draft_facts.debt(conn, row) if row["process_key"] == "collect" else draft_facts.last_order(conn, row)
        if source is not None:
            sources.add(source)
        items.append({"case_id": c["case_id"], "title": c["case_title"], "step": c["step_title"],
                      "amount_minor": amount, "debt": row["process_key"] == "collect"})
    items.sort(key=lambda i: (-(i["amount_minor"] or 0), i["case_id"]))
    synced_at, stale = draft_facts.synced(conn, sources)
    return {"kind": "calls", "items": items, "ready": len(items),
            "amount_minor": sum(i["amount_minor"] or 0 for i in items), "synced_at": synced_at, "stale": stale}


def _cases(conn, ids):
    return {str(r["id"]): r for r in conn.execute(text("SELECT * FROM cases WHERE id = ANY(CAST(:ids AS uuid[]))"),
                                                  {"ids": list(ids)}).mappings()}


def build(conn, user_id):
    """{"cards": [...]}: message cards then the calls, the most money first; cards with nothing in them are left out."""
    drafts = agent_staff.pending(conn)
    rows = _cases(conn, {d["case_id"] for d in drafts})
    try:
        app = app_outbox.sending_app(conn)
    except app_outbox.OutboxError:
        app = None
    if app is not None and app["customer_source_id"] is None:
        app = None
    switches = send_switches.effective(conn)
    by_kind = {}
    for d in drafts:
        by_kind.setdefault(d["template"].split(".", 1)[0], []).append(d)
    cards = [_message_card(conn, k, by_kind[k], rows, app, switches) for k in KINDS if k in by_kind]
    calls = _call_card(conn, user_id)
    if calls:
        cards.append(calls)
    cards.sort(key=lambda c: -((c["amount_minor"] or 0) + (c.get("hand_minor") or 0)))
    return {"cards": cards, "can_send": app is not None, "stale_hours": STALE_HOURS}


@router.get("/org/money-cards")
@access("owner")
def get_money_cards(request: Request):
    s = request.state.session
    with biz_metrics.snapshot_transaction(_engine(), TenantContext(s["organization_id"])) as c:
        return build(c, s["user_id"])

"""Stock running out becomes a purchase proposal (ONE-226, PROCESSES.md P7, DATA-CONTRACT §150).

Code only, from the synced data of the business's own sales software. Per product: how fast it leaves the shop (order
lines and goods used on service tickets, 30 and 90 days), what is free on the shelf, what is already ordered, how long
its last supplier takes. A product that will not last until a new order arrives (plus SAFETY_DAYS), or is under the
minimum level set in the software, is proposed, enough for COVER_DAYS after the goods come.

One open case per supplier: decide (C, the owner sets the quantities and approves the spending, or closes it) → order
(a person places it in the software) → receive → done. The software's purchase orders move the case by themselves; a
business without that data moves it by hand. ONE orders nothing, sends nothing to a supplier and writes nothing back.
"""
import json
import math
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import biz_metrics
import cases
import processes
import sales_agent
import support
from processes import DONE, CheckResult, Process, Step
from sqlalchemy import text

PROCESS_KEY = "restock"
SUBJECT = "supplier"
NO_SUPPLIER = "-"  # subject of the case for products never bought through a purchase order
OUTCOMES = ("skipped", "received", "completed", "not_needed")
SAFETY_DAYS = 7
COVER_DAYS = 30
LEAD_DAYS = 3  # a supplier without a finished purchase order yet
MAX_LEAD_DAYS = 60
MIN_SALE_DAYS = 2  # sold on one single day in 90 days is not a pace
INCOMING_DAYS = 90  # an order placed longer ago and never received is taken as forgotten, not as goods on the way
STALE = timedelta(hours=24)
MAX_LINES = 30
MAX_OPEN = 10
SKIP_COOLDOWN = timedelta(days=7)
DONE_COOLDOWN = timedelta(days=2)  # the stock must be read again before the same supplier is proposed
MAX_QUANTITY = 100_000
STOPPED = ("ngung_ban", "inactive", "stopped", "discontinued")


class RestockError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _recent(conn, at):
    return at > conn.scalar(text("SELECT now()")) - STALE


def fresh(conn):
    """Every live stock source was read in the last STALE hours, and so were the purchase orders where the business has
    them: old stock, or an order placed since, must not turn into a purchase."""
    bought = biz_metrics.part_read_at(conn, "purchases")
    if bought is not None and not _recent(conn, bought):
        return False
    return bool(conn.scalar(text("""SELECT count(*) > 0 AND bool_and(coalesce(last_synced_at > now() - :stale, false))
      FROM data_sources WHERE entity = 'inventory' AND deleted_at IS NULL AND status IN ('active', 'failed')"""),
                            {"stale": STALE}))


_LIVE, _CANCELLED = biz_metrics._LIVE, biz_metrics._CANCELLED_SQL
PLAN = f"""WITH stock AS (
    SELECT product_id, sum(quantity) AS on_hand, sum(coalesce(reserved, 0)) AS reserved, sum(coalesce(min_level, 0)) AS min_level
    FROM (SELECT DISTINCT ON (i.product_id, coalesce(i.warehouse, '')) i.product_id, i.quantity, i.reserved, i.min_level
      FROM biz_inventory i WHERE i.product_id IS NOT NULL AND {_LIVE.format(t="i")}
      ORDER BY i.product_id, coalesce(i.warehouse, ''), i.snapshot_at DESC, i.id) l GROUP BY product_id),
  used AS (
    SELECT l.product_id, l.quantity, o.ordered_at AS at FROM biz_order_lines l
      JOIN biz_orders o ON o.organization_id = l.organization_id AND o.id = l.order_id
      WHERE l.product_id IS NOT NULL AND {_LIVE.format(t="l")} AND o.ordered_at > now() - interval '90 days'
        AND NOT {_CANCELLED.format(col="o.status")}
    UNION ALL
    SELECT s.product_id, s.quantity, coalesce(t.completed_at, t.priced_at, t.opened_at) FROM biz_service_lines s
      JOIN biz_service_tickets t ON t.organization_id = s.organization_id AND t.id = s.ticket_id
      WHERE s.product_id IS NOT NULL AND {_LIVE.format(t="s")} AND t.status IN ('open', 'completed')
        AND coalesce(t.completed_at, t.priced_at, t.opened_at) > now() - interval '90 days'),
  pace AS (
    SELECT product_id, sum(quantity) AS sold_90, coalesce(sum(quantity) FILTER (WHERE at > now() - interval '30 days'), 0) AS sold_30,
      count(DISTINCT (at AT TIME ZONE :tz)::date) AS sale_days
    FROM used GROUP BY product_id),
  bought AS (
    SELECT l.product_id, l.quantity, l.received, l.unit_cost_minor, p.status, p.supplier_ref, p.supplier_name, p.ordered_on
    FROM biz_purchase_lines l JOIN biz_purchase_orders p ON p.organization_id = l.organization_id AND p.id = l.purchase_id
    WHERE l.product_id IS NOT NULL AND p.status IS DISTINCT FROM 'cancelled' AND {_LIVE.format(t="l")}),
  incoming AS (
    SELECT product_id, sum(greatest(quantity - received, 0)) AS qty FROM bought
    WHERE status IN ('ordered', 'partial') AND ordered_on > current_date - {INCOMING_DAYS} GROUP BY product_id),
  last_buy AS (
    SELECT DISTINCT ON (product_id) product_id, supplier_ref, supplier_name, unit_cost_minor FROM bought
    WHERE supplier_ref IS NOT NULL ORDER BY product_id, ordered_on DESC NULLS LAST),
  lead AS (
    SELECT supplier_ref, percentile_cont(0.5) WITHIN GROUP (ORDER BY first_receipt_on - ordered_on) AS days
    FROM biz_purchase_orders p WHERE supplier_ref IS NOT NULL AND first_receipt_on >= ordered_on AND {_LIVE.format(t="p")}
    GROUP BY supplier_ref)
  SELECT p.id, p.code, p.name, p.unit, s.on_hand, s.reserved, s.min_level, coalesce(i.qty, 0) AS incoming,
    coalesce(c.sold_30, 0) AS sold_30, coalesce(c.sold_90, 0) AS sold_90, coalesce(c.sale_days, 0) AS sale_days,
    b.supplier_ref, b.supplier_name, coalesce(b.unit_cost_minor, p.cost_minor) AS unit_cost_minor, d.days AS lead_days
  FROM stock s JOIN biz_products p ON p.id = s.product_id AND {_LIVE.format(t="p")}
  LEFT JOIN pace c ON c.product_id = p.id LEFT JOIN incoming i ON i.product_id = p.id
  LEFT JOIN last_buy b ON b.product_id = p.id LEFT JOIN lead d ON d.supplier_ref = b.supplier_ref
  WHERE (s.min_level > 0 OR c.sale_days >= {MIN_SALE_DAYS})
    AND NOT (p.status IS NOT NULL AND lower(btrim(p.status)) = ANY(:stopped))"""


def _name(value):
    return support.mask(sales_agent._display(value, 80))[0]


def suggest(row):
    """One product of PLAN → its line when it must be ordered now, else None."""
    free = max(0.0, float(row["on_hand"]) - float(row["reserved"]))
    incoming, floor = float(row["incoming"]), float(row["min_level"])
    paced = row["sale_days"] >= MIN_SALE_DAYS
    rate = max(float(row["sold_30"]) / 30, float(row["sold_90"]) / 90) if paced else 0.0
    lead = LEAD_DAYS if row["lead_days"] is None else min(MAX_LEAD_DAYS, max(1.0, float(row["lead_days"])))
    have = free + incoming
    under_min = floor > 0 and have < floor
    if not under_min and not (rate > 0 and have <= rate * (lead + SAFETY_DAYS)):
        return None
    quantity = math.ceil(round(max(rate * (lead + COVER_DAYS), floor) - have, 6))
    if quantity < 1:
        return None
    quantity = min(quantity, MAX_QUANTITY)
    cost = row["unit_cost_minor"]
    return {"product_id": str(row["id"]), "code": sales_agent._display(row["code"] or "", 100), "label": _name(row["name"]),
            "quantity": quantity, "suggested": quantity, "unit_cost_minor": cost,
            "line_total_minor": None if cost is None else quantity * int(cost), "free": round(free, 3),
            "incoming": round(incoming, 3), "min_level": round(floor, 3), "sold_30": round(float(row["sold_30"]), 3),
            "lead_days": round(lead), "days_left": math.floor(free / rate) if rate > 0 else None}


def _key(ref):
    return ref[:120] if ref else NO_SUPPLIER


def plan(conn):
    """{subject: {"name", "lines"}} of every supplier with something to order, the most urgent first."""
    rows = conn.execute(text(PLAN), {"tz": biz_metrics._timezone(conn), "cancelled": list(biz_metrics.CANCELLED),
                                     "stopped": list(STOPPED)}).mappings().all()
    groups = {}
    for r in rows:
        line = suggest(r)
        if line is not None:
            key = _key(r["supplier_ref"])
            group = groups.setdefault(key, {"name": None if key == NO_SUPPLIER else _name(r["supplier_name"] or key), "lines": []})
            group["lines"].append(line)

    def urgency(line):
        return (line["days_left"] if line["days_left"] is not None else 10**6, line["code"], line["product_id"])
    for group in groups.values():
        group["lines"].sort(key=urgency)
    return dict(sorted(groups.items(), key=lambda g: (urgency(g[1]["lines"][0]), g[0])))


# ---- lists --------------------------------------------------------------------------------------------------------

def _store(conn, org, case_id, kind, name, lines, user_id=None, note=""):
    lines = lines[:MAX_LINES]
    list_id = uuid4()
    conn.execute(text("""INSERT INTO restock_lists(id, organization_id, case_id, kind, supplier_name, lines, total_minor,
        unpriced, note, created_by, created_at)
      VALUES (:id, :org, :case, :kind, :name, CAST(:lines AS jsonb), :total, :unpriced, :note, :by, clock_timestamp())"""),
                 {"id": list_id, "org": org, "case": case_id, "kind": kind, "name": name,
                  "lines": json.dumps(lines, ensure_ascii=False), "total": total(lines),
                  "unpriced": sum(x["line_total_minor"] is None for x in lines), "note": note[:500], "by": user_id})
    return list_id


def total(lines):
    return sum(x["line_total_minor"] or 0 for x in lines)


def latest_many(conn, case_ids):
    """Latest list of each case, by case id."""
    if not case_ids:
        return {}
    rows = conn.execute(text("""SELECT DISTINCT ON (case_id) case_id, id, kind, supplier_name, lines, total_minor, unpriced,
        note, created_at FROM restock_lists WHERE case_id = ANY(:ids) ORDER BY case_id, created_at DESC, id DESC"""),
                        {"ids": list(case_ids)}).mappings().all()
    return {r["case_id"]: {k: v for k, v in r.items() if k != "case_id"} | {"id": str(r["id"])} for r in rows}


def latest(conn, case_id):
    return latest_many(conn, [case_id]).get(case_id)


def order_lists(conn, case_ids):
    """What the person who orders sees, by case id: the approved goods and the owner's note, never a price or a debt."""
    return {case_id: {"supplier_name": x["supplier_name"], "note": x["note"],
                      "lines": [{k: line[k] for k in ("product_id", "code", "label", "quantity")} for line in x["lines"]]}
            for case_id, x in latest_many(conn, case_ids).items() if x["kind"] == "approved"}


def debt(conn, subject_ref):
    """What the business owes this supplier now, as its software counts it; None when unknown or
    last read too long ago."""
    at = biz_metrics.part_read_at(conn, "payables")
    if subject_ref == NO_SUPPLIER or at is None or not _recent(conn, at):
        return None
    return conn.scalar(text(f"""SELECT sum(b.remaining_minor)::bigint FROM biz_payables b
      WHERE left(b.external_id, 120) = :ref AND {_LIVE.format(t="b")}"""), {"ref": subject_ref})


# ---- the process --------------------------------------------------------------------------------------------------

def _purchases(conn, row):
    """Purchase orders to this supplier made since the case opened that hold a product of its list."""
    current = latest(conn, row["id"])
    products = [x["product_id"] for x in current["lines"]] if current else []
    return conn.execute(text(f"""SELECT p.number, p.status, p.expected_on FROM biz_purchase_orders p
      WHERE {_LIVE.format(t="p")} AND p.source_created_at >= :since AND p.status IS NOT NULL AND p.status <> 'draft'
        AND (:ref = '{NO_SUPPLIER}' OR left(p.supplier_ref, 120) = :ref)
        AND EXISTS (SELECT 1 FROM biz_purchase_lines l WHERE l.organization_id = p.organization_id AND l.purchase_id = p.id
          AND l.product_id = ANY(CAST(:products AS uuid[])))
      ORDER BY p.source_created_at DESC, p.id"""),
                        {"since": row["created_at"], "ref": row["subject_ref"], "products": products}).mappings().all()


def _number(purchase):
    return support.mask(purchase["number"] or "")[0] or "không số"


def ordered(conn, row):
    """The order was placed in the software: wait for the goods."""
    live = [p for p in _purchases(conn, row) if p["status"] != "cancelled"]
    return CheckResult("receive", f"Phần mềm đã có đơn mua {_number(live[0])}, chờ hàng về.") if live else None


def still_needed(conn, row):
    """While the owner has not decided: the order may be placed already, or the list may have changed with the stock."""
    result = ordered(conn, row)
    if result is not None or not fresh(conn):
        return result
    group = plan(conn).get(row["subject_ref"])
    if group is None:
        return CheckResult(DONE, "Hàng đã đủ, không cần nhập nữa.", "not_needed")
    current = latest(conn, row["id"])
    lines = group["lines"][:MAX_LINES]
    if current is None or {x["product_id"]: x["quantity"] for x in current["lines"]} != {x["product_id"]: x["quantity"] for x in lines}:
        _store(conn, row["organization_id"], row["id"], "suggested", group["name"], lines)
    return None


def received(conn, row):
    purchases = _purchases(conn, row)
    waiting = [p for p in purchases if p["status"] in ("ordered", "partial")]
    if waiting:
        # The supplier's own date is the deadline: later than that the case is overdue, not before.
        expected = max((p["expected_on"] for p in waiting if p["expected_on"] is not None), default=None)
        if expected is not None and row["escalation"] == 0:
            conn.execute(text("""UPDATE cases SET step_due_at = (CAST(:day AS date) + 1)::timestamp AT TIME ZONE :tz,
                version = version + 1
              WHERE id = :id AND step_due_at IS DISTINCT FROM (CAST(:day AS date) + 1)::timestamp AT TIME ZONE :tz"""), {"day": expected, "tz": biz_metrics._timezone(conn), "id": row["id"]})
        return None
    if any(p["status"] == "received" for p in purchases):
        return CheckResult(DONE, "Phần mềm ghi hàng đã về đủ.", "received")
    # A cancelled order sends the case back once: after that the person may have ordered again, not in the software yet.
    said = set(conn.execute(text("SELECT note FROM case_events WHERE case_id = :id AND to_step IN ('order', 'decide')"),
                            {"id": row["id"]}).scalars())
    for p in purchases:
        note = f"Đơn mua {_number(p)} đã hủy trong phần mềm, cần đặt lại."
        if note not in said:
            # Ordered in the software before the owner decided here: a new order needs the owner's yes first.
            return CheckResult("order" if latest(conn, row["id"])["kind"] == "approved" else "decide", note)
    return None


H = timedelta(hours=1)
RESTOCK = processes.register(Process(
    key=PROCESS_KEY, version=1, title="Nhập hàng", outcomes=OUTCOMES,
    steps=(
        # Never escalates: it waits on the morning page, not as an alarm. Only the data check
        # may skip the approval ("receive": the order is already placed in the software), never a person's plain move.
        Step("decide", "Chủ chốt số lượng và duyệt chi", "owner", "C", timedelta(hours=48), ("order", DONE),
             check=still_needed, check_every=6 * H, assign_to="owner", form="restock", escalate=False,
             check_only=("receive",)),
        Step("order", "Đặt hàng nhà cung cấp và ghi đơn mua vào phần mềm", "operations", "person", timedelta(hours=24),
             ("receive",), check=ordered, check_every=H, assign_to="department", form_only=True),
        Step("receive", "Chờ hàng về, nhận và nhập kho trong phần mềm", "operations", "person", timedelta(days=7),
             (DONE, "order"), check=received, check_every=H, check_only=("decide",)),
    ),
))


def approve(conn, org, row, lines, *, user_id, note=""):
    """The owner's yes with their quantities: [{product_id, quantity}] out of the current list; a product left out is
    not bought. Stored, then a person places the order."""
    _process, step = cases._process_step(row)
    if step.form != "restock":
        raise cases.CaseError("step")
    current = latest(conn, row["id"])
    if current is None:
        raise RestockError("list")
    known = {x["product_id"]: x for x in current["lines"]}
    out = []
    for x in lines:
        base = known.pop(str(x["product_id"]), None)
        if base is None:
            raise RestockError("product")
        quantity = Decimal(str(x["quantity"]))
        if not 0 < quantity <= MAX_QUANTITY:
            raise RestockError("quantity")
        cost = base["unit_cost_minor"]
        out.append(base | {"quantity": int(quantity) if quantity == int(quantity) else float(quantity),
                           "line_total_minor": None if cost is None else int((quantity * cost).quantize(Decimal(1)))})
    if not out:
        raise RestockError("lines")
    _store(conn, org, row["id"], "approved", current["supplier_name"], out, user_id, note)
    conn.execute(text("UPDATE cases SET title = :title, version = version + 1 WHERE id = :id"),
                 {"id": row["id"], "title": f"Nhập hàng {current['supplier_name'] or '(chưa rõ nhà cung cấp)'}: {len(out)} mã"[:200]})
    # No cost in the note: the person who orders reads the timeline.
    items = "; ".join(f"{x['code'] or x['label']} × {x['quantity']}" for x in out)
    text_note = f"Chủ duyệt nhập {len(out)} mã. " + (f"{note.rstrip('.')}. " if note else "") + items
    cases.advance(conn, org, row, "order", actor_type="user", actor_id=user_id, note=text_note[:cases.MAX_NOTE])
    return {"lines": out, "total_minor": total(out)}


# ---- opening cases ------------------------------------------------------------------------------------------------

def _resting(conn, subject_ref):
    """The supplier's last case ended too recently: skipped or cancelled 7 days ago, or bought, or not needed after all, 2 days ago."""
    return conn.scalar(text("""SELECT EXISTS (SELECT 1 FROM cases WHERE process_key = :p AND subject_type = :s
        AND subject_ref = :ref AND status <> 'open' AND closed_at > now() - CASE
          WHEN outcome_code IN ('received', 'completed', 'not_needed') THEN CAST(:done AS interval) ELSE CAST(:skip AS interval) END)"""),
                       {"p": PROCESS_KEY, "s": SUBJECT, "ref": subject_ref, "done": DONE_COOLDOWN, "skip": SKIP_COOLDOWN})


def open_due(conn, org):
    """Open a case for each supplier with something to order now. Returns the number opened; call in a tenant
    transaction."""
    if not fresh(conn):
        return 0
    taken = set(conn.execute(text("SELECT subject_ref FROM cases WHERE process_key = :p AND status = 'open'"),
                             {"p": PROCESS_KEY}).scalars())
    room = MAX_OPEN - len(taken)
    if room <= 0:
        return 0
    owner = conn.scalar(text("""SELECT user_id FROM memberships WHERE organization_id=:org AND role='owner'
      AND status='active' AND deleted_at IS NULL ORDER BY created_at, user_id LIMIT 1"""), {"org": org})
    opened = 0
    for ref, group in plan(conn).items():
        if opened >= room:
            break
        if ref in taken or _resting(conn, ref):
            continue
        lines = group["lines"][:MAX_LINES]
        title = f"Nhập hàng {group['name'] or '(chưa rõ nhà cung cấp)'}: {len(lines)} mã sắp hết"
        case_id, created = cases.open_case(conn, org, RESTOCK, title=title[:200], assignee_type="user" if owner else None,
                                           assignee_id=owner, subject_type=SUBJECT, subject_ref=ref)
        if created:
            _store(conn, org, case_id, "suggested", group["name"], lines)
            opened += 1
    return opened


def due_organizations(engine):
    with engine.connect() as conn:
        return conn.execute(text("SELECT organization_id FROM restock_due_organizations()")).scalars().all()

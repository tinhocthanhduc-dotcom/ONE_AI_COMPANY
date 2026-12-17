"""ONE-170: the shop's own stock book and its alerts (sắp hết, bán chậm).

Stock on hand of a SKU = the last count (kiểm kho) + goods received and adjustments after the count day
- units sold on synced orders after the count day (cancelled and returned orders excluded, biz_metrics.CANCELLED).
Without a count, everything since the start is added up. A count holds at the end of its day; moves of the same
day entered after the count are added to it. Sales match a SKU through biz_products.code (marketplace exports
carry the seller SKU there, ONE-166); lines without a SKU cannot be tracked and are only counted.

Unit cost: weighted average of the counts and receipts that carry a cost; else the synced product cost.
Everything here is computed by code; nothing is sent to a model.
"""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

import biz_metrics
from sqlalchemy import text

KINDS = ("count", "receive", "adjust")
MAX_LINES = 500
WINDOW_DAYS = 30
LOW_DAYS = 14          # sắp hết: fewer days of sales left than this
SLOW_DAYS = 90         # bán chậm: stock lasts longer than this at the last 30 days' pace
MAX_ITEMS = 2000


def sales_by_day(conn, tz):
    """{sku: {local date: units}} of live, not-cancelled orders."""
    rows = conn.execute(text(f"""
      SELECT p.code AS sku, (o.ordered_at AT TIME ZONE :tz)::date AS day, sum(l.quantity) AS qty
      FROM biz_order_lines l
      JOIN biz_orders o ON o.organization_id = l.organization_id AND o.id = l.order_id
      JOIN biz_products p ON p.organization_id = l.organization_id AND p.id = l.product_id
      WHERE p.code IS NOT NULL AND btrim(p.code) <> ''
        AND NOT {biz_metrics._CANCELLED_SQL.format(col="o.status")}
        AND {biz_metrics._LIVE.format(t="l")} AND {biz_metrics._LIVE.format(t="o")} AND {biz_metrics._LIVE.format(t="p")}
      GROUP BY 1, 2"""), {"tz": tz, "cancelled": list(biz_metrics.CANCELLED)}).mappings()
    out = defaultdict(dict)
    for r in rows:
        sku = r["sku"].strip()
        out[sku][r["day"]] = out[sku].get(r["day"], Decimal(0)) + Decimal(r["qty"])
    return out


def untracked_units(conn, since):
    """Units sold since a day on lines whose product has no SKU (cannot be matched to the stock book)."""
    return conn.scalar(text(f"""
      SELECT coalesce(sum(l.quantity), 0) FROM biz_order_lines l
      JOIN biz_orders o ON o.organization_id = l.organization_id AND o.id = l.order_id
      LEFT JOIN biz_products p ON p.organization_id = l.organization_id AND p.id = l.product_id
      WHERE (p.id IS NULL OR p.code IS NULL OR btrim(p.code) = '') AND o.ordered_at >= :since
        AND NOT {biz_metrics._CANCELLED_SQL.format(col="o.status")}
        AND {biz_metrics._LIVE.format(t="l")} AND {biz_metrics._LIVE.format(t="o")}"""),
                       {"since": since, "cancelled": list(biz_metrics.CANCELLED)})


def _names_and_costs(conn):
    rows = conn.execute(text(f"""
      SELECT DISTINCT ON (btrim(p.code)) btrim(p.code) AS sku, p.name, p.cost_minor FROM biz_products p
      WHERE p.code IS NOT NULL AND btrim(p.code) <> '' AND {biz_metrics._LIVE.format(t="p")}
      ORDER BY btrim(p.code), p.synced_at DESC, p.id""")).mappings()
    return {r["sku"]: r for r in rows}


def _num(value):
    value = Decimal(value)
    return int(value) if value == value.to_integral_value() else float(round(value, 3))


def item(sku, moves, sold, product, today):
    """One SKU's numbers; moves sorted by (moved_on, created_at)."""
    at = max((i for i, m in enumerate(moves) if m["kind"] == "count"), default=None)
    last = moves[at] if at is not None else None
    base_day = last["moved_on"] if last else None
    on_hand = Decimal(last["quantity"]) if last else Decimal(0)
    after = moves[at + 1:] if last else moves
    for m in after:
        if m["kind"] != "count":
            on_hand += Decimal(m["quantity"])
    on_hand -= sum((q for day, q in sold.items() if base_day is None or day > base_day), Decimal(0))
    since = today - timedelta(days=WINDOW_DAYS - 1)
    sold_window = sum((q for day, q in sold.items() if day >= since), Decimal(0))
    costed = [m for m in moves if m["kind"] in ("count", "receive") and m["unit_cost_minor"] is not None
              and Decimal(m["quantity"]) > 0]
    weight = sum((Decimal(m["quantity"]) for m in costed), Decimal(0))
    if weight > 0:
        cost = int((sum(Decimal(m["quantity"]) * m["unit_cost_minor"] for m in costed) / weight).to_integral_value())
    else:
        cost = product["cost_minor"] if product is not None else None
    first_seen = min([m["moved_on"] for m in moves] + list(sold))
    per_day = sold_window / WINDOW_DAYS
    days_left = None if per_day <= 0 else int(on_hand / per_day) if on_hand > 0 else 0
    if on_hand <= 0:
        flag = "out"
    elif days_left is not None and days_left < LOW_DAYS:
        flag = "low"
    elif (today - first_seen).days >= WINDOW_DAYS and (days_left is None or days_left > SLOW_DAYS):
        flag = "slow"
    else:
        flag = "ok"
    name = next((m["name"] for m in reversed(moves) if m["name"]), "") or (product["name"] if product else "")
    return {
        "sku": sku, "name": (name or "")[:300], "on_hand": _num(on_hand), "sold_30d": _num(sold_window),
        "days_left": days_left, "unit_cost_minor": cost,
        "stock_value_minor": int(on_hand * cost) if cost is not None and on_hand > 0 else None,
        "last_count_on": base_day.isoformat() if base_day else None,
        "last_sold_on": max(sold).isoformat() if sold else None, "flag": flag,
        "counted": last is not None,
    }


def report(conn, today):
    tz = biz_metrics._timezone(conn)
    moves = defaultdict(list)
    for m in conn.execute(text("""SELECT sku, name, kind, quantity, unit_cost_minor, moved_on, created_at
        FROM stock_moves ORDER BY moved_on, created_at, id""")).mappings():
        moves[m["sku"]].append(m)
    sold = sales_by_day(conn, tz)
    products = _names_and_costs(conn)
    skus = sorted(set(moves) | set(sold))[:MAX_ITEMS]
    items = [item(s, moves.get(s, []), sold.get(s, {}), products.get(s), today) for s in skus]
    order = {"out": 0, "low": 1, "slow": 2, "ok": 3}
    items.sort(key=lambda i: (order[i["flag"]], -(i["stock_value_minor"] or 0), i["sku"]))
    since = today - timedelta(days=WINDOW_DAYS - 1)
    summary = {f: sum(1 for i in items if i["flag"] == f) for f in order}
    summary["stock_value_minor"] = sum(i["stock_value_minor"] or 0 for i in items)
    summary["slow_value_minor"] = sum(i["stock_value_minor"] or 0 for i in items if i["flag"] == "slow")
    summary["uncounted"] = sum(1 for i in items if not i["counted"])
    summary["untracked_units_30d"] = _num(untracked_units(conn, since))
    return {"as_of": today.isoformat(), "window_days": WINDOW_DAYS, "low_days": LOW_DAYS, "slow_days": SLOW_DAYS,
            "summary": summary, "items": items, "truncated": len(set(moves) | set(sold)) > MAX_ITEMS}


def recent_moves(conn, limit=30):
    rows = conn.execute(text("""SELECT batch_id, kind, moved_on, min(note) AS note, count(*) AS lines,
        sum(quantity) AS quantity, min(created_at) AS created_at FROM stock_moves
      GROUP BY batch_id, kind, moved_on ORDER BY min(created_at) DESC LIMIT :n"""), {"n": limit}).mappings()
    return [{"batch_id": str(r["batch_id"]), "kind": r["kind"], "moved_on": r["moved_on"].isoformat(),
             "note": r["note"], "lines": r["lines"], "quantity": _num(r["quantity"]),
             "created_at": r["created_at"].isoformat()} for r in rows]

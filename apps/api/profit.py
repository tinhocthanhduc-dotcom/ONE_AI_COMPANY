"""ONE-171: the shop's real profit after marketplace fees, for one month (computed by code, never by a model).

profit = revenue - marketplace fees - cost of goods
- revenue: total of the month's orders that are not cancelled or returned (biz_metrics.CANCELLED); for marketplace
  exports this is the goods after the shop's own discounts and voucher (ONE-172).
- fees: the settled amount from the income / settlement file when the shop uploaded it, else the estimate listed on
  the order export (Shopee); orders with neither are counted as "no fee data" so the gap stays visible.
- cost of goods: units x unit cost of the SKU (weighted average of the stock book's counts and receipts, ONE-170,
  else the synced product cost); units without a cost are counted, not guessed.
Fees of an order are shared among its lines by revenue for the per-product view.
"""
from collections import defaultdict
from decimal import Decimal

import biz_metrics
from sqlalchemy import text

TOP_PRODUCTS = 50
PART_LABELS = ("fixed", "service", "payment", "commission", "affiliate", "shipping", "other")


def unit_costs(conn):
    """{sku: unit cost (minor)} from the stock book: weighted average of counts and receipts that carry a cost."""
    rows = conn.execute(text("""SELECT sku, sum(quantity * unit_cost_minor) AS value, sum(quantity) AS units
      FROM stock_moves WHERE kind IN ('count', 'receive') AND unit_cost_minor IS NOT NULL AND quantity > 0
      GROUP BY sku""")).mappings()
    return {r["sku"]: int((Decimal(r["value"]) / Decimal(r["units"])).to_integral_value()) for r in rows if r["units"]}


def report(conn, start, stop):
    tz = biz_metrics._timezone(conn)
    params = {"start": start, "stop": stop, "tz": tz, "cancelled": list(biz_metrics.CANCELLED)}
    orders = conn.execute(text(f"""
      SELECT o.id, o.total_minor, coalesce(nullif(btrim(o.channel), ''), 'Khác') AS channel,
        s.fee_minor AS settled_fee, s.payout_minor, s.parts AS settled_parts,
        e.fee_minor AS estimated_fee, e.parts AS estimated_parts
      FROM biz_orders o
      LEFT JOIN biz_order_fees s ON s.organization_id = o.organization_id AND s.order_id = o.id AND s.basis = 'settled'
      LEFT JOIN biz_order_fees e ON e.organization_id = o.organization_id AND e.order_id = o.id AND e.basis = 'estimate'
      WHERE {biz_metrics._WINDOW} AND {biz_metrics._LIVE.format(t="o")}
        AND NOT {biz_metrics._CANCELLED_SQL.format(col="o.status")}"""), params).mappings().all()
    lines = conn.execute(text(f"""
      SELECT l.order_id, l.quantity, l.line_total_minor, nullif(btrim(p.code), '') AS sku, p.name, p.cost_minor
      FROM biz_order_lines l
      JOIN biz_orders o ON o.organization_id = l.organization_id AND o.id = l.order_id
      LEFT JOIN biz_products p ON p.organization_id = l.organization_id AND p.id = l.product_id
      WHERE {biz_metrics._WINDOW} AND {biz_metrics._LIVE.format(t="o")} AND {biz_metrics._LIVE.format(t="l")}
        AND NOT {biz_metrics._CANCELLED_SQL.format(col="o.status")}"""), params).mappings().all()
    costs = unit_costs(conn)
    by_order = defaultdict(list)
    for ln in lines:
        by_order[ln["order_id"]].append(ln)

    total = {"orders": 0, "revenue_minor": 0, "fee_minor": 0, "cogs_minor": 0, "orders_settled": 0,
             "orders_estimated": 0, "orders_without_fees": 0, "payout_minor": 0, "units": Decimal(0),
             "units_without_cost": Decimal(0), "revenue_without_cost_minor": 0}
    parts = defaultdict(int)
    channels = defaultdict(lambda: {"orders": 0, "revenue_minor": 0, "fee_minor": 0, "cogs_minor": 0,
                                    "orders_without_fees": 0})
    products = defaultdict(lambda: {"name": "", "units": Decimal(0), "revenue_minor": 0, "fee_minor": 0,
                                    "cogs_minor": 0, "units_without_cost": Decimal(0)})
    for o in orders:
        revenue = int(o["total_minor"])
        if o["settled_fee"] is not None:
            fee, part_map, basis = int(o["settled_fee"]), o["settled_parts"] or {}, "settled"
            total["payout_minor"] += int(o["payout_minor"] or 0)
        elif o["estimated_fee"] is not None:
            fee, part_map, basis = int(o["estimated_fee"]), o["estimated_parts"] or {}, "estimated"
        else:
            fee, part_map, basis = 0, {}, None
        total["orders"] += 1
        total["revenue_minor"] += revenue
        total["fee_minor"] += fee
        total[f"orders_{basis}" if basis else "orders_without_fees"] += 1
        for k, v in part_map.items():
            parts[k if k in PART_LABELS else "other"] += int(v)
        ch = channels[o["channel"][:100]]
        ch["orders"] += 1
        ch["revenue_minor"] += revenue
        ch["fee_minor"] += fee
        ch["orders_without_fees"] += basis is None
        order_lines = by_order.get(o["id"], [])
        line_sum = sum(int(ln["line_total_minor"]) for ln in order_lines)
        for ln in order_lines:
            qty = Decimal(ln["quantity"])
            key = ln["sku"] or (ln["name"] or "Không rõ sản phẩm")[:120]
            cost = costs.get(ln["sku"]) if ln["sku"] else None
            if cost is None:
                cost = ln["cost_minor"]
            share = int(ln["line_total_minor"]) / line_sum if line_sum else 0
            p = products[key]
            p["name"] = p["name"] or (ln["name"] or "")[:200]
            p["units"] += qty
            p["revenue_minor"] += round(revenue * share)
            p["fee_minor"] += round(fee * share)
            total["units"] += qty
            if cost is None:
                p["units_without_cost"] += qty
                total["units_without_cost"] += qty
                total["revenue_without_cost_minor"] += round(revenue * share)
            else:
                goods = int((qty * cost).to_integral_value())
                p["cogs_minor"] += goods
                total["cogs_minor"] += goods
                ch["cogs_minor"] += goods

    def finish(row):
        row["profit_minor"] = row["revenue_minor"] - row["fee_minor"] - row["cogs_minor"]
        row["margin_percent"] = round(100 * row["profit_minor"] / row["revenue_minor"], 1) if row["revenue_minor"] else None
        return row

    def num(value):
        return int(value) if value == value.to_integral_value() else float(round(value, 3))

    top = sorted(products.items(), key=lambda kv: -kv[1]["revenue_minor"])[:TOP_PRODUCTS]
    return {
        "from": start.isoformat(), "to": stop.isoformat(), "timezone": tz,
        "total": finish({**total, "units": num(total["units"]), "units_without_cost": num(total["units_without_cost"])}),
        "fee_parts": dict(sorted(parts.items())),
        "channels": [finish({"channel": k, **v}) for k, v in sorted(channels.items(), key=lambda kv: -kv[1]["revenue_minor"])],
        "products": [finish({"key": k, **v, "units": num(v["units"]), "units_without_cost": num(v["units_without_cost"])})
                     for k, v in top],
        "products_total": len(products),
    }

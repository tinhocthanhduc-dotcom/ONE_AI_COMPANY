"""Read-only business metrics (ONE-036) from the shared biz_* tables. Call with a tenant transaction.

Every figure is computed here, in code, never by a model. Sales use the requested period in the
business profile's timezone; inventory and receivables are "as of now". ONE-152: money in (receipts) and service
tickets of the period. Customer names are level R
and are never returned. Product and channel names come from the customer's data: they are
untrusted text, to be cleaned (model_input) before they reach a prompt.
"""
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import business_profile
import model_input
from sqlalchemy import text

DEFAULT_TIMEZONE = "Asia/Ho_Chi_Minh"
MAX_DAYS = 366
MIN_DATE = date(2000, 1, 1)
MAX_DATE = date(2100, 12, 31)
TOP_N = 10
AGENT_LABEL_CHARS = 100
# Order/receivable statuses that mean "not a sale / not owed", compared after trim, lower case, NFC.
CANCELLED = ("cancelled", "canceled", "cancel", "void", "voided", "returned", "refunded",
             "huy", "hủy", "da huy", "đã hủy", "tra hang", "trả hàng", "hoàn", "hoan tien", "hoàn tiền")
AGING = (("1_30", 1, 30), ("31_60", 31, 60), ("61_90", 61, 90), ("over_90", 91, None))

# Rows of a deleted source stay until the 30-day purge (ADR-0003 D6) but are no longer business data:
# recreating a source must not count its rows twice. Every biz_* read goes through this filter.
_LIVE = "{t}.source_id IN (SELECT ds.id FROM data_sources ds WHERE ds.deleted_at IS NULL)"
STATEMENT_TIMEOUT = "15s"
# ONE-166 (review #350 M1): buyers read from a Shopee / TikTok Shop order export have no contact ONE may use (the
# marketplace allows messages only in its own chat). Processes that open a case to call or message a customer skip them.
CONTACTABLE = ("{t}.source_id NOT IN (SELECT ds.id FROM data_sources ds WHERE ds.kind = 'xlsx_upload' "
               "AND ds.config ? 'template')")
_CANCELLED_SQL = "({col} IS NOT NULL AND lower(normalize(btrim({col}), NFC)) = ANY(:cancelled))"
_WINDOW = """o.ordered_at >= (CAST(:start AS date)::timestamp AT TIME ZONE :tz)
  AND o.ordered_at < (CAST(:stop AS date)::timestamp AT TIME ZONE :tz)"""
_ORDERS = f"""orders AS (
  SELECT o.id, o.organization_id, o.total_minor, o.discount_minor, o.channel, o.customer_id,
    {_CANCELLED_SQL.format(col="o.status")} AS cancelled
  FROM biz_orders o WHERE {_WINDOW} AND {_LIVE.format(t="o")})"""
_LINES = f"""WITH {_ORDERS},
  lines AS (
    SELECT l.product_id, l.quantity, l.line_total_minor, p.name, p.cost_minor
    FROM biz_order_lines l
    JOIN orders o ON o.organization_id = l.organization_id AND o.id = l.order_id AND NOT o.cancelled
    LEFT JOIN biz_products p ON p.organization_id = l.organization_id AND p.id = l.product_id AND {_LIVE.format(t="p")}
    WHERE {_LIVE.format(t="l")})"""


PARTS = ("purchases", "payables", "jobs")  # rows read along with an entity (sync.EXTRA)


def part_read_at(conn, part):
    """When these rows were last read completely (an empty list is a read too), or None when they never were. A source
    that never gave them (a spreadsheet, an older app) does not count; of several that did, the oldest read."""
    return conn.scalar(text("""SELECT min((parts_synced_at->>:part)::timestamptz) FROM data_sources
      WHERE parts_synced_at ? :part AND deleted_at IS NULL AND status IN ('active', 'failed')"""), {"part": part})


@contextmanager
def snapshot_transaction(engine, tenant):
    """Tenant transaction at REPEATABLE READ: every metric query sees the same snapshot even while sync writes."""
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection, connection.begin():
        connection.execute(text("SELECT set_config('app.organization_id', :org, true)"),
                           {"org": str(tenant.organization_id)})
        yield connection


def validate_range(start, end):
    if not isinstance(start, date) or not isinstance(end, date) or start > end:
        raise ValueError("invalid range")
    if start < MIN_DATE or end > MAX_DATE:
        raise ValueError("date out of range")
    if (end - start).days + 1 > MAX_DAYS:
        raise ValueError("range too long")


def _tenant(conn, org):
    if conn.scalar(text("SELECT current_setting('app.organization_id', true)")) != str(org):
        raise ValueError("tenant mismatch")


def _timezone(conn):
    row = business_profile.current(conn)
    name = row["document"].get("timezone") if row is not None and isinstance(row["document"], dict) else None
    try:
        ZoneInfo(name)
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        return DEFAULT_TIMEZONE
    # Python and PostgreSQL tz databases can differ between images: an unknown name would fail the query.
    if not conn.scalar(text("SELECT EXISTS (SELECT 1 FROM pg_timezone_names WHERE name = :tz)"), {"tz": name}):
        return DEFAULT_TIMEZONE
    return name


def _num(value):
    """Integers stay int; quantities (numeric(14,3)) become int when whole, else float rounded to 3."""
    if value is None:
        return 0
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else round(float(value), 3)
    return int(value)


def _sales(conn, params):
    head = conn.execute(text(f"""WITH {_ORDERS}
      SELECT count(*) FILTER (WHERE NOT cancelled) AS orders,
        count(*) FILTER (WHERE cancelled) AS cancelled_orders,
        coalesce(sum(total_minor) FILTER (WHERE NOT cancelled), 0) AS revenue_minor,
        coalesce(sum(discount_minor) FILTER (WHERE NOT cancelled), 0) AS discount_minor,
        count(DISTINCT customer_id) FILTER (WHERE NOT cancelled) AS customers,
        count(*) FILTER (WHERE NOT cancelled AND customer_id IS NULL) AS orders_without_customer
      FROM orders"""), params).mappings().one()
    lines = conn.execute(text(f"""{_LINES}
      SELECT coalesce(sum(line_total_minor), 0) AS line_revenue_minor,
        coalesce(sum(line_total_minor) FILTER (WHERE cost_minor IS NOT NULL), 0) AS costed_revenue_minor,
        coalesce(sum(round(quantity * cost_minor)) FILTER (WHERE cost_minor IS NOT NULL), 0) AS cost_minor,
        coalesce(sum(quantity), 0) AS units,
        count(*) FILTER (WHERE product_id IS NULL) AS unmatched_lines
      FROM lines"""), params).mappings().one()
    sales = {k: _num(v) for k, v in head.items()} | {k: _num(v) for k, v in lines.items()}
    sales["average_order_minor"] = sales["revenue_minor"] // sales["orders"] if sales["orders"] else 0
    sales["gross_profit_minor"] = sales["costed_revenue_minor"] - sales["cost_minor"]
    # Share of line revenue whose product has a cost price, in whole percent: margin covers only that part.
    sales["cost_coverage_percent"] = (sales["costed_revenue_minor"] * 100 // sales["line_revenue_minor"]
                                      if sales["line_revenue_minor"] else 0)
    return sales


def _top_products(conn, params, limit=TOP_N):
    rows = conn.execute(text(f"""{_LINES}
      SELECT product_id, max(name) AS name, sum(line_total_minor) AS revenue_minor, sum(quantity) AS units
      FROM lines GROUP BY product_id
      ORDER BY revenue_minor DESC, product_id NULLS LAST LIMIT :limit"""), params | {"limit": limit + 1}).mappings().all()
    items = [{"key": str(r["product_id"]) if r["product_id"] else "unmatched",
              "label": r["name"] if r["product_id"] else None,
              "revenue_minor": _num(r["revenue_minor"]), "units": _num(r["units"])} for r in rows[:limit]]
    return items, len(rows) > limit


def _top_channels(conn, params):
    rows = conn.execute(text(f"""WITH {_ORDERS}
      SELECT nullif(btrim(channel), '') AS channel, count(*) AS orders, sum(total_minor) AS revenue_minor
      FROM orders WHERE NOT cancelled GROUP BY 1
      ORDER BY revenue_minor DESC, channel NULLS LAST LIMIT :limit"""), params | {"limit": TOP_N + 1}).mappings().all()
    items = [{"label": r["channel"], "orders": _num(r["orders"]), "revenue_minor": _num(r["revenue_minor"])}
             for r in rows[:TOP_N]]
    return items, len(rows) > TOP_N


def _inventory(conn):
    row = conn.execute(text(f"""WITH latest AS (
        SELECT DISTINCT ON (coalesce(i.product_id::text, i.source_id::text || ':' || i.external_id), coalesce(i.warehouse, ''))
          i.organization_id, i.product_id, i.warehouse, i.quantity, i.snapshot_at
        FROM biz_inventory i WHERE {_LIVE.format(t="i")}
        ORDER BY coalesce(i.product_id::text, i.source_id::text || ':' || i.external_id), coalesce(i.warehouse, ''),
          i.snapshot_at DESC, i.id)
      SELECT count(*) AS items,
        count(*) FILTER (WHERE l.quantity <= 0) AS out_of_stock,
        count(*) FILTER (WHERE l.quantity < 0) AS negative,
        count(*) FILTER (WHERE l.product_id IS NULL) AS unmatched,
        count(*) FILTER (WHERE p.cost_minor IS NOT NULL) AS costed_items,
        coalesce(sum(round(l.quantity * p.cost_minor)) FILTER (WHERE p.cost_minor IS NOT NULL AND l.quantity > 0), 0)
          AS value_at_cost_minor,
        count(DISTINCT coalesce(l.warehouse, '')) AS warehouses,
        coalesce(floor(extract(epoch FROM now() - min(l.snapshot_at)) / 86400), 0) AS oldest_snapshot_days
      FROM latest l LEFT JOIN biz_products p
        ON p.organization_id = l.organization_id AND p.id = l.product_id AND {_LIVE.format(t="p")}""")).mappings().one()
    return {k: _num(v) for k, v in row.items()}


def _receivables(conn, params):
    buckets = ",\n".join(
        f"count(*) FILTER (WHERE live AND d > 0 AND d >= {lo}{'' if hi is None else f' AND d <= {hi}'}) AS overdue_{key}_items,"
        f"coalesce(sum(open) FILTER (WHERE live AND d > 0 AND d >= {lo}{'' if hi is None else f' AND d <= {hi}'}), 0) AS overdue_{key}_minor"
        for key, lo, hi in AGING)
    row = conn.execute(text(f"""WITH r AS (
        SELECT customer_id, greatest(amount_minor - paid_minor, 0) AS open, paid_minor > amount_minor AS overpaid,
          (now() AT TIME ZONE :tz)::date - due_date AS d,
          NOT {_CANCELLED_SQL.format(col="r0.status")} AND amount_minor > paid_minor AS live
        FROM biz_receivables r0 WHERE {_LIVE.format(t="r0")}),
      per_customer AS (SELECT customer_id, sum(open) AS open FROM r WHERE live AND customer_id IS NOT NULL GROUP BY 1)
      SELECT count(*) FILTER (WHERE live) AS open_items,
        coalesce(sum(open) FILTER (WHERE live), 0) AS open_minor,
        count(DISTINCT customer_id) FILTER (WHERE live) AS customers_open,
        count(*) FILTER (WHERE live AND d > 0) AS overdue_items,
        coalesce(sum(open) FILTER (WHERE live AND d > 0), 0) AS overdue_minor,
        {buckets},
        count(*) FILTER (WHERE live AND d IS NULL) AS no_due_date_items,
        count(*) FILTER (WHERE live AND customer_id IS NULL) AS unmatched_items,
        count(*) FILTER (WHERE overpaid) AS overpaid_items,
        coalesce((SELECT max(open) FROM per_customer), 0) AS largest_customer_open_minor
      FROM r"""), params).mappings().one()
    return {k: _num(v) for k, v in row.items()}


def _cash_in(conn, params):
    """ONE-152: money that came in (Báo thu confirmed in the source) in the period, by received_on (a date in the
    business's own calendar), split by what it paid; receipts still waiting for confirmation, as of now."""
    by = ",\n".join(f"""coalesce(sum(amount_minor) FILTER (WHERE confirmed AND inside AND source_type = '{k}'), 0)
          AS {k}_minor""" for k in ("order", "service_ticket", "opening_debt"))
    row = conn.execute(text(f"""WITH t AS (
        SELECT amount_minor, source_type, status = 'confirmed' AS confirmed, status = 'pending' AS pending,
          received_on >= CAST(:start AS date) AND received_on < CAST(:stop AS date) AS inside
        FROM biz_receipts r0 WHERE {_LIVE.format(t="r0")})
      SELECT count(*) FILTER (WHERE confirmed AND inside) AS receipts,
        coalesce(sum(amount_minor) FILTER (WHERE confirmed AND inside), 0) AS received_minor,
        {by},
        count(*) FILTER (WHERE pending) AS pending_items,
        coalesce(sum(amount_minor) FILTER (WHERE pending), 0) AS pending_minor
      FROM t"""), params).mappings().one()
    return {k: _num(v) for k, v in row.items()}


def _service(conn, params):
    """ONE-152: service tickets (repair, ink) opened and completed in the period, and those still open now."""
    row = conn.execute(text(f"""WITH t AS (
        SELECT status, total_minor, opened_at, completed_at,
          opened_at >= (CAST(:start AS date)::timestamp AT TIME ZONE :tz)
            AND opened_at < (CAST(:stop AS date)::timestamp AT TIME ZONE :tz) AS opened_inside,
          status = 'completed' AND completed_at >= (CAST(:start AS date)::timestamp AT TIME ZONE :tz)
            AND completed_at < (CAST(:stop AS date)::timestamp AT TIME ZONE :tz) AS completed_inside
        FROM biz_service_tickets s0 WHERE {_LIVE.format(t="s0")})
      SELECT count(*) FILTER (WHERE opened_inside) AS opened,
        count(*) FILTER (WHERE completed_inside) AS completed,
        coalesce(sum(total_minor) FILTER (WHERE completed_inside), 0) AS completed_total_minor,
        count(*) FILTER (WHERE opened_inside AND status IN ('failed', 'cancelled')) AS failed_or_cancelled,
        count(*) FILTER (WHERE status = 'open') AS open_now,
        count(*) FILTER (WHERE status = 'open' AND opened_at < now() - interval '7 days') AS open_over_7_days
      FROM t"""), params).mappings().one()
    return {k: _num(v) for k, v in row.items()}


def _data(conn):
    # ONE-208: a source whose latest run ended with its key or account refused. Such a run leaves the source
    # 'active' (only verify_failed turns it 'failed'), so without this count it looks merely late.
    rows = conn.execute(text("""WITH s AS (SELECT d.entity, d.kind, d.status, d.schedule_minutes, d.last_synced_at, coalesce((SELECT r.status = 'failed' AND r.error_code = 'provider_auth_failed'
            FROM sync_runs r WHERE r.source_id = d.id ORDER BY r.created_at DESC, r.id DESC LIMIT 1), false) AS rejected
          FROM data_sources d WHERE d.status <> 'deleted')
      SELECT entity,
        count(*) FILTER (WHERE status = 'active') AS active,
        count(*) FILTER (WHERE status = 'failed') AS failed,
        count(*) FILTER (WHERE status = 'pending_verification') AS pending,
        count(*) FILTER (WHERE status = 'active' AND kind <> 'xlsx_upload' AND (last_synced_at IS NULL
          OR last_synced_at < now() - make_interval(mins => 2 * schedule_minutes))) AS stale,
        count(*) FILTER (WHERE status = 'active' AND rejected) AS key_rejected,
        count(*) FILTER (WHERE status = 'active' AND NOT rejected AND kind <> 'xlsx_upload' AND (last_synced_at IS NULL
          OR last_synced_at < now() - make_interval(mins => 2 * schedule_minutes))) AS stale_other,
        floor(extract(epoch FROM now() - max(last_synced_at)) / 3600) AS hours_since_sync
      FROM s GROUP BY entity ORDER BY entity""")).mappings().all()
    entities = {r["entity"]: {"active": _num(r["active"]), "failed": _num(r["failed"]), "pending": _num(r["pending"]),
                              "stale": _num(r["stale"]),
                              "hours_since_sync": None if r["hours_since_sync"] is None else _num(r["hours_since_sync"])}
                for r in rows}
    return {"entities": entities,
            "sources_failed": sum(e["failed"] for e in entities.values()),
            "sources_stale": sum(e["stale"] for e in entities.values()),
            # The web shows these two apart: refused keys, and sources late for another reason.
            "sources_key_rejected": sum(_num(r["key_rejected"]) for r in rows),
            "sources_stale_other": sum(_num(r["stale_other"]) for r in rows)}


def build_metrics(conn, org, start, end):
    """All business metrics of the connection's tenant, from one read-only snapshot."""
    _tenant(conn, org)
    validate_range(start, end)
    # Defense in depth: metrics never write. Use snapshot_transaction so all queries share one snapshot.
    conn.execute(text("SET LOCAL transaction_read_only = on"))
    conn.execute(text(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'"))
    tz = _timezone(conn)
    params = {"start": start, "stop": end + timedelta(days=1), "tz": tz, "cancelled": list(CANCELLED)}
    products, products_truncated = _top_products(conn, params)
    channels, channels_truncated = _top_channels(conn, params)
    return {
        "currency": "VND",
        "timezone": tz,
        "from": start,
        "to": end,
        "sales": _sales(conn, params),
        "top_products": products,
        "top_products_truncated": products_truncated,
        "top_channels": channels,
        "top_channels_truncated": channels_truncated,
        "inventory": _inventory(conn),
        "receivables": _receivables(conn, params),
        "cash_in": _cash_in(conn, params),
        "service": _service(conn, params),
        "data": _data(conn),
    }


def agent_facts(metrics):
    """Flatten metrics for an agent prompt: (facts by metric key, labels).

    Facts are numbers computed above. Labels (product and channel names) are the customer's data:
    cut to AGENT_LABEL_CHARS and cleaned by model_input (control characters, R values such as phone
    numbers or emails) because they reach the model; the prompt marks them as data, not instructions.
    """
    facts, labels = {}, {}
    for group in ("sales", "inventory", "receivables", "cash_in", "service"):
        for key, value in metrics[group].items():
            facts[f"{group}.{key}"] = value
    for i, item in enumerate(metrics["top_products"], 1):
        facts[f"sales.product.{i}.revenue_minor"] = item["revenue_minor"]
        facts[f"sales.product.{i}.units"] = item["units"]
        labels[f"sales.product.{i}"] = "(unmatched product)" if item["key"] == "unmatched" else item["label"] or ""
    for i, item in enumerate(metrics["top_channels"], 1):
        facts[f"sales.channel.{i}.revenue_minor"] = item["revenue_minor"]
        facts[f"sales.channel.{i}.orders"] = item["orders"]
        labels[f"sales.channel.{i}"] = item["label"] or "(no channel)"
    facts["data.sources_failed"] = metrics["data"]["sources_failed"]
    facts["data.sources_stale"] = metrics["data"]["sources_stale"]
    clean, _dropped, _hits = model_input.build_model_input({k: str(v)[:AGENT_LABEL_CHARS] for k, v in labels.items()})
    return facts, clean


def load_agent_facts(engine, tenant, start, end):
    """Business facts for an agent run, or ({}, {}) when the organization has no data source yet."""
    with snapshot_transaction(engine, tenant) as conn:
        metrics = build_metrics(conn, tenant.organization_id, start, end)
    if not metrics["data"]["entities"]:
        return {}, {}
    return agent_facts(metrics)


# ---------------------------------------------------------------- ONE-047 search terms

SEARCH_WINDOW_DAYS = 28
SEARCH_TOP = 10
# Opportunity (docs/automation/DEPARTMENTS.md, Marketing step 2): seen often, ranked 5-20, few clicks.
OPPORTUNITY_MIN_IMPRESSIONS = 20
OPPORTUNITY_POSITION = (5, 20)
OPPORTUNITY_MAX_CTR = Decimal("0.05")


def search_opportunities(conn):
    """Search Console figures of the last 28 days with data, computed here (never by a model).

    Returns {"from", "to", "opportunities": [...], "top_queries": [...]}, or None without data.
    Queries are strangers' search text: untrusted, cleaned by the caller before any prompt.
    """
    conn.execute(text("SET LOCAL transaction_read_only = on"))
    conn.execute(text(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'"))
    last = conn.scalar(text(f"SELECT max(day) FROM biz_search_terms t WHERE {_LIVE.format(t='t')}"))
    if last is None:
        return None
    start = last - timedelta(days=SEARCH_WINDOW_DAYS - 1)
    rows = conn.execute(text(f"""SELECT query, sum(clicks) AS clicks, sum(impressions) AS impressions,
        round(sum(position * impressions) / nullif(sum(impressions), 0), 1) AS position
      FROM biz_search_terms t WHERE day BETWEEN :start AND :last AND {_LIVE.format(t='t')}
      GROUP BY query"""), {"start": start, "last": last}).mappings().all()
    items = [{"query": r["query"], "clicks": _num(r["clicks"]), "impressions": _num(r["impressions"]),
              "position": float(r["position"]) if r["position"] is not None else None} for r in rows]
    low, high = OPPORTUNITY_POSITION
    opportunities = [i for i in items if i["position"] is not None and low <= i["position"] <= high
                     and i["impressions"] >= OPPORTUNITY_MIN_IMPRESSIONS
                     and Decimal(i["clicks"]) < OPPORTUNITY_MAX_CTR * i["impressions"]]
    opportunities.sort(key=lambda i: (-i["impressions"], i["query"]))
    top = sorted((i for i in items if i["clicks"] > 0), key=lambda i: (-i["clicks"], i["query"]))
    return {"from": start, "to": last, "opportunities": opportunities[:SEARCH_TOP], "top_queries": top[:SEARCH_TOP]}

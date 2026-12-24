"""Are the figures behind an AI-written message still true? (ONE-210, DATA-CONTRACT §137)

Used twice: when the home page shows the cards (money_cards) and again when the owner sends (app_outbox.queue), because
the customer may pay, or the data may stop, between the two. A debt message must not name an amount that is no longer
the open debt; a debt or buy-again message does not go while its source has not synced for STALE_HOURS.
"""
import re
from datetime import timedelta

import agent_staff
import biz_metrics
from sqlalchemy import text

STALE_HOURS = 24
_AMOUNT = re.compile(r"\d[\d.]* ?đ(?!\w)")


def debt(conn, row):
    """(open debt, source id); (0, None) when nothing is owed any more."""
    if row["subject_type"] != "receivable" or not row["subject_ref"]:
        return 0, None
    r = conn.execute(text(f"""SELECT r.amount_minor - r.paid_minor AS open, r.source_id FROM biz_receivables r
      WHERE r.id = CAST(:id AS uuid) AND {biz_metrics._LIVE.format(t="r")}"""), {"id": row["subject_ref"]}).first()
    return (max(0, int(r.open)), r.source_id) if r is not None else (0, None)


def last_order(conn, row):
    """(total of the customer's latest live, not cancelled order, source id) or (None, None)."""
    customer = agent_staff._customer_case(row)
    if customer is None:
        return None, None
    r = conn.execute(text(f"""SELECT o.total_minor, o.source_id FROM biz_orders o WHERE o.customer_id = CAST(:c AS uuid)
        AND NOT {biz_metrics._CANCELLED_SQL.format(col="o.status")} AND {biz_metrics._LIVE.format(t="o")}
      ORDER BY o.ordered_at DESC, o.id LIMIT 1"""),
                     {"c": str(customer), "cancelled": list(biz_metrics.CANCELLED)}).first()
    return (int(r.total_minor), r.source_id) if r is not None else (None, None)


def says(body, amount):
    """The message names exactly this amount ("1.000.000 đ" is not found inside "11.000.000 đ")."""
    return re.search(r"(?<![\d.])" + re.escape(agent_staff._vnd(amount)), body) is not None


def synced(conn, source_ids):
    """(oldest sync among these sources, True when it is too old to act on). An uploaded file has no schedule but ages
    just the same."""
    if not source_ids:
        return None, False
    rows = conn.execute(text("""SELECT last_synced_at, last_synced_at IS NULL
        OR last_synced_at < now() - CAST(:age AS interval) AS old FROM data_sources WHERE id = ANY(:ids)"""),
                        {"ids": sorted(source_ids, key=str), "age": timedelta(hours=STALE_HOURS)}).all()
    known = [r.last_synced_at for r in rows if r.last_synced_at is not None]
    return (min(known).isoformat() if known else None), any(r.old for r in rows)


def old_amount(body, amount):
    """A debt message to write again: nothing is owed any more, or it names money but not the open debt. The owner may
    send a text without any amount."""
    return not amount or (not says(body, amount) and _AMOUNT.search(body) is not None)


MONEY = {"collect": debt, "repurchase": last_order}  # process -> (amount, source id) of its messages


def check(conn, row, body):
    """Why this message must not be sent now: "old_data", "old_amount" or None."""
    money = MONEY.get(row["process_key"])
    if money is None:
        return None
    amount, source = money(conn, row)
    if source is not None and synced(conn, {source})[1]:
        return "old_data"
    return "old_amount" if row["process_key"] == "collect" and old_amount(body, amount) else None

"""Are the figures behind an AI-written message still true? (ONE-210, DATA-CONTRACT §137)

Used when the home page shows the cards (money_cards), again when the owner sends (app_outbox.queue) and once more when
the app takes the message (app_outbox.take, ONE-218), because the customer may pay, or the data may stop, in between;
and by the self-running rules before they take a draft (autonomy.run). A debt message must not name an amount that is
no longer the open debt; a debt or buy-again message does not go while its source has not synced for STALE_HOURS, or at
once when the source is known to have stopped: failed, or its last finished run was refused the key.
"""
import re
import unicodedata
from datetime import timedelta

import agent_staff
import biz_metrics
from sqlalchemy import text

STALE_HOURS = 24
# "1.000.000 đ", "1.000.000 VNĐ", "1000000 đồng", "1tr", "1,5 triệu", "1tr2", "800k", and grouped digits with no unit.
_AMOUNT = re.compile(r"""(?<![\d.,])(?P<n>\d+(?:[.,]\d+)*)\s?
    (?:(?P<dong>đồng|vnđ|vnd|đ)(?!\w) | (?P<mil>triệu|tr)(?P<rest>\d)?(?!\w) | (?P<thou>nghìn|ngàn|k)(?!\w))
  | (?<![\d.,])(?P<bare>[1-9]\d{0,2}(?:[.,]\d{3})+)(?![.,]?\d)""", re.IGNORECASE | re.VERBOSE)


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


def _digits(number):
    return int(re.sub(r"[.,]", "", number))


def _scaled(number, unit):
    """"1,5" x 1.000.000; dots or commas between groups of three are separators, not a decimal point."""
    if re.fullmatch(r"\d+[.,]\d{1,2}", number):
        whole, part = re.split(r"[.,]", number)
        return int(whole) * unit + int(part) * unit // 10 ** len(part)
    return _digits(number) * unit


def amounts(body):
    """Every amount of money the text names, in đồng."""
    found = set()
    for m in _AMOUNT.finditer(unicodedata.normalize("NFC", body)):
        if m["bare"] or m["dong"]:
            found.add(_digits(m["bare"] or m["n"]))
        elif m["mil"]:
            found.add(_scaled(m["n"], 1_000_000) + int(m["rest"] or 0) * 100_000)
        else:
            found.add(_scaled(m["n"], 1_000))
    return found


def says(body, amount):
    """The message names exactly this amount ("1.000.000 đ" is not found inside "11.000.000 đ")."""
    return int(amount) in amounts(body)


def synced(conn, source_ids):
    """(oldest sync among these sources, True when it is too old to act on or a source is known to have stopped). An
    uploaded file has no schedule but ages just the same."""
    if not source_ids:
        return None, False
    rows = conn.execute(text("""SELECT last_synced_at, last_synced_at IS NULL
        OR last_synced_at < now() - CAST(:age AS interval) OR status = 'failed'
        OR coalesce((SELECT r.status = 'failed' AND r.error_code = 'provider_auth_failed' FROM sync_runs r
          WHERE r.source_id = data_sources.id AND r.status IN ('succeeded', 'failed')
          ORDER BY r.created_at DESC, r.id DESC LIMIT 1), false) AS old
      FROM data_sources WHERE id = ANY(:ids)"""),
                        {"ids": sorted(source_ids, key=str), "age": timedelta(hours=STALE_HOURS)}).all()
    known = [r.last_synced_at for r in rows if r.last_synced_at is not None]
    return (min(known).isoformat() if known else None), any(r.old for r in rows)


def old_amount(body, amount):
    """A debt message to write again: nothing is owed any more, or it names money but not the open debt. The owner may
    send a text without any amount."""
    return not amount or (not says(body, amount) and bool(amounts(body)))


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

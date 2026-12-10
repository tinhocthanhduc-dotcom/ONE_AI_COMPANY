"""Contracts with customers and their progress (ONE-096; owner's request 10/12/2026; DATA-CONTRACT §77).

Five common kinds of contract a small business signs:
- sale: one-off sale, delivered and paid in one or more instalments;
- framework: supply agreement over a period with a committed value; progress = the customer's synced orders;
- service: recurring service (maintenance, supplies, bookkeeping), one period after another;
- rental: equipment rental, a payment each period until the end date;
- project: installation or implementation paid by milestones.

The schedule is a list of items (delivery, payment, milestone) with a due date and an amount; a person ticks an
item done. Everything below is computed by code, read-only; nothing is sent and the source is never written.
"""
import calendar
from datetime import date, timedelta

import biz_metrics
import sales_agent
from sqlalchemy import text

KINDS = {"sale": "Mua bán một lần", "framework": "Hợp đồng khung", "service": "Dịch vụ định kỳ",
         "rental": "Cho thuê", "project": "Dự án theo mốc"}
ITEM_KINDS = ("delivery", "payment", "milestone")
STATUSES = ("active", "done", "cancelled")
EXPIRING_DAYS = 30
BEHIND_PERCENT = 80  # framework: below 80 % of the pace expected by elapsed time
MAX_ITEMS = 120
MAX_PERIODS = 60
MAX_LIST = 200


def add_months(day, n):
    index = day.year * 12 + day.month - 1 + n
    y, m = index // 12, index % 12 + 1
    return date(y, m, min(day.day, calendar.monthrange(y, m)[1]))


def schedule(kind, value_minor, starts_on, every_months, count):
    """Items for a recurring contract: one payment per period (value split evenly, remainder on the last one);
    a service contract also gets one delivery per period. Pure function."""
    if not 1 <= count <= MAX_PERIODS or not 1 <= every_months <= 12:
        raise ValueError("schedule")
    share, rest = divmod(value_minor, count)
    items = []
    for i in range(count):
        due = add_months(starts_on, i * every_months)
        if kind == "service":
            items.append({"kind": "delivery", "title": f"Thực hiện kỳ {i + 1}", "due_on": due, "amount_minor": 0})
        items.append({"kind": "payment", "title": f"Thu tiền kỳ {i + 1}", "due_on": due,
                      "amount_minor": share + (rest if i == count - 1 else 0)})
    return items


def _framework_actual(conn, customer_id, start, stop, tz):
    return int(conn.scalar(text(f"""SELECT coalesce(sum(o.total_minor), 0) FROM biz_orders o
      WHERE o.customer_id = :c
        AND o.ordered_at >= (CAST(:a AS date)::timestamp AT TIME ZONE :tz)
        AND o.ordered_at < (CAST(:b AS date)::timestamp AT TIME ZONE :tz)
        AND {biz_metrics._LIVE.format(t="o")} AND NOT {biz_metrics._CANCELLED_SQL.format(col="o.status")}"""),
                           {"c": customer_id, "a": start, "b": stop, "tz": tz, "cancelled": list(biz_metrics.CANCELLED)}))


def progress(contract, items, today, actual_minor=None):
    """Figures and alerts of one contract. Pure function (actual_minor: framework orders, computed by the caller)."""
    value = contract["value_minor"]
    work = [i for i in items if i["kind"] in ("delivery", "milestone")]
    # A project is paid by milestone: a milestone with an amount counts as money due (review #216 I1).
    pay = [i for i in items if i["kind"] == "payment" or (i["kind"] == "milestone" and i["amount_minor"] > 0)]
    paid = sum(i["amount_minor"] for i in pay if i["done_on"])
    overdue = [i for i in items if not i["done_on"] and i["due_on"] < today]
    upcoming = sorted((i for i in items if not i["done_on"]), key=lambda i: (i["due_on"], i["title"]))
    out = {
        "work_done": sum(1 for i in work if i["done_on"]), "work_total": len(work),
        "paid_minor": paid, "unpaid_minor": max(0, value - paid) if pay else None,
        "paid_percent": min(100, paid * 100 // value) if value and pay else None,
        "overdue": len(overdue), "next": upcoming[0] if upcoming else None, "alerts": [],
    }
    active = contract["status"] == "active"
    if active and overdue:
        out["alerts"].append("overdue")
    ends = contract["ends_on"]
    if active and ends is not None and today <= ends <= today + timedelta(days=EXPIRING_DAYS):
        out["alerts"].append("expiring")
    if contract["kind"] == "framework" and actual_minor is not None:
        out["actual_minor"] = actual_minor
        out["actual_percent"] = min(999, actual_minor * 100 // value) if value else None
        if ends is not None and ends > contract["starts_on"]:
            total = (ends - contract["starts_on"]).days
            elapsed = min(max((today - contract["starts_on"]).days, 0), total)
            expected = value * elapsed // total
            out["expected_minor"] = expected
            if active and expected and actual_minor * 100 < expected * BEHIND_PERCENT:
                out["alerts"].append("behind")
    return out


def _clean(row):
    return dict(row) | {"id": str(row["id"]), "customer_id": str(row["customer_id"]) if row["customer_id"] else None,
                        "customer_name": sales_agent._display(row["customer_name"] or "", 120),
                        "title": sales_agent._display(row["title"], 200), "code": sales_agent._display(row["code"], 50)}


def list_contracts(conn, status, today):
    tz = biz_metrics._timezone(conn)
    where = "TRUE" if status == "all" else "c.status = :status"
    rows = conn.execute(text(f"""SELECT c.*, coalesce(bc.display_name, c.customer_name) AS shown_customer
      FROM contracts c LEFT JOIN biz_customers bc ON bc.id = c.customer_id AND {biz_metrics._LIVE.format(t="bc")}
      WHERE {where} ORDER BY (c.status = 'active') DESC, c.ends_on NULLS LAST, c.created_at DESC, c.id
      LIMIT :limit"""), {"status": status, "limit": MAX_LIST}).mappings().all()
    ids = [r["id"] for r in rows]
    items = {}
    if ids:
        for i in conn.execute(text("""SELECT id, contract_id, kind, title, due_on, amount_minor, done_on
            FROM contract_items WHERE contract_id = ANY(:ids) ORDER BY due_on, created_at, id"""), {"ids": ids}).mappings():
            items.setdefault(i["contract_id"], []).append(dict(i))
    counts = dict(conn.execute(text("SELECT status, count(*) FROM contracts GROUP BY status")).all())
    out, alerts = [], {"overdue": 0, "expiring": 0, "behind": 0}
    for r in rows:
        mine = items.get(r["id"], [])
        actual = None
        if r["kind"] == "framework" and r["customer_id"]:
            stop = min(r["ends_on"], today) if r["ends_on"] else today
            actual = _framework_actual(conn, r["customer_id"], r["starts_on"], stop + timedelta(days=1), tz)
        p = progress(r, mine, today, actual)
        for a in p["alerts"]:
            alerts[a] += 1
        item = _clean(r) | {"customer_name": sales_agent._display(r["shown_customer"] or "", 120), "progress": p,
                            "items": [i | {"id": str(i["id"]), "contract_id": str(i["contract_id"]),
                                           "title": sales_agent._display(i["title"], 200)} for i in mine]}
        item.pop("shown_customer", None)
        item.pop("created_by", None)
        item.pop("updated_by", None)
        out.append(item)
    return {"status": status, "counts": {k: int(counts.get(k, 0)) for k in STATUSES}, "alerts": alerts,
            "contracts": out, "kinds": KINDS, "today": today.isoformat()}

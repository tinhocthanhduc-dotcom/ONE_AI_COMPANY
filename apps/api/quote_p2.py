"""Quote -> order (ONE-086, ADR-0007 C06 PR2; docs/company/PROCESSES.md P2).

A person (Sales) opens a quote case when a customer asks for a price, for themselves from "Việc của tôi" or an
admin from the Việc page. The person enters the quote lines; code prices them against the synced catalogue
(list price, cost, stock) and routes the quote:

- below the minimum margin, under the list price, without a known cost, or a new customer above the limit
  -> "owner_price" (C: the owner decides the price);
- otherwise -> "approve" (B: the owner approves the quote as it is).

After the owner's yes the case goes back to the person who drafted it, who sends the quote themselves (ONE sends
nothing). Then it waits for the order like P1: 2 days, follow-up, 3 days, call; a new order of the customer in
the synced data closes the case as "ordered" at any step; the person closes "did not buy" with a reason.
The order itself is still created in the business's own software (ONE never writes back).
"""
import json
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import biz_metrics
import cases
import processes
import sales_agent
from processes import DONE, Process, Step
from repurchase_p1 import LOST, after_follow_up, after_reply, ordered
from sqlalchemy import text

PROCESS_KEY = "quote"
SUBJECT = "customer"
OUTCOMES = ("ordered", *LOST, "not_needed")
MAX_LINES = 20
MAX_QUANTITY = Decimal(100000)
MIN_MARGIN_BP = 1000  # 10 %: a lower margin is the owner's price decision (C)
NEW_CUSTOMER_LIMIT_MINOR = 20_000_000  # a customer without a previous order above this goes to the owner (C)
FLAGS = ("below_margin", "below_list", "no_cost", "new_customer_limit", "short_stock", "no_list_price")
TO_OWNER = ("below_margin", "below_list", "no_cost", "new_customer_limit")

H = timedelta(hours=1)
QUOTE = processes.register(Process(
    key=PROCESS_KEY, version=1, title="Báo giá → chốt đơn", outcomes=OUTCOMES, manual_create=True, staff_create=True,
    steps=(
        Step("draft", "Ghi yêu cầu và nhập báo giá (sản phẩm, số lượng, đơn giá)", "sales", "person", 2 * H,
             ("approve", "owner_price"), check=ordered, check_every=H, assign_to="last_actor", form="quote"),
        Step("owner_price", "Chủ quyết giá (dưới biên lãi, dưới giá niêm yết hoặc khách mới vượt hạn mức)", "owner",
             "C", timedelta(hours=24), ("send", "draft", DONE), check=ordered, check_every=H, assign_to="owner"),
        Step("approve", "Chủ duyệt báo giá", "owner", "B", timedelta(hours=24), ("send", "draft", DONE),
             check=ordered, check_every=H, assign_to="owner"),
        Step("send", "Gửi báo giá đã duyệt cho khách (kênh khách đã đồng ý)", "sales", "person", 4 * H,
             ("wait_reply",), check=ordered, check_every=H, assign_to="last_actor", actor_of="draft"),
        Step("wait_reply", "Chờ khách phản hồi hoặc đặt hàng (2 ngày)", "sales", "A", None, ("follow_up",),
             check=after_reply, check_every=H),
        Step("follow_up", "Nhắc khách về báo giá", "sales", "person", timedelta(hours=24), ("wait_call",),
             check=ordered, check_every=H),
        Step("wait_call", "Chờ thêm (3 ngày)", "sales", "A", None, ("call",), check=after_follow_up, check_every=H),
        Step("call", "Gọi khách chốt đơn; khách không mua thì ghi lý do", "sales", "person", timedelta(hours=48),
             (DONE,), check=ordered, check_every=H, staff_outcomes=LOST),
    ),
))


class QuoteError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _products(conn, lines):
    """Products of the lines by id or code (live sources only), with the stock of the latest snapshots."""
    ids = [str(x["product_id"]) for x in lines if x.get("product_id")]
    codes = [x["code"] for x in lines if not x.get("product_id")]
    rows = conn.execute(text(f"""SELECT p.id, p.code, p.name, p.price_minor, p.cost_minor FROM biz_products p
      WHERE (p.id = ANY(CAST(:ids AS uuid[])) OR p.code = ANY(:codes)) AND {biz_metrics._LIVE.format(t="p")}
      ORDER BY p.synced_at DESC, p.id"""), {"ids": ids, "codes": codes}).mappings().all()
    by_id, by_code = {}, {}
    for r in rows:
        by_id.setdefault(str(r["id"]), r)
        if r["code"]:
            by_code.setdefault(r["code"], r)
    found = [str(r["id"]) for r in rows]
    stock = dict(conn.execute(text(f"""WITH latest AS (
        SELECT DISTINCT ON (i.product_id, coalesce(i.warehouse, '')) i.product_id, i.quantity
        FROM biz_inventory i WHERE i.product_id = ANY(CAST(:ids AS uuid[])) AND {biz_metrics._LIVE.format(t="i")}
        ORDER BY i.product_id, coalesce(i.warehouse, ''), i.snapshot_at DESC, i.id)
      SELECT product_id::text, sum(quantity) FROM latest GROUP BY product_id"""), {"ids": found}).all())
    return by_id, by_code, stock


def price(conn, lines, customer_id):
    """Priced quote for entered lines [{product_id | code, quantity, unit_price_minor}] -> dict (not stored)."""
    if not 1 <= len(lines) <= MAX_LINES:
        raise QuoteError("lines")
    by_id, by_code, stock = _products(conn, lines)
    out, flags, total, cost_total, costed = [], set(), 0, 0, True
    for x in lines:
        product = by_id.get(str(x["product_id"])) if x.get("product_id") else by_code.get(x.get("code") or "")
        if product is None:
            raise QuoteError("product")
        quantity = Decimal(str(x["quantity"]))
        if not Decimal(0) < quantity <= MAX_QUANTITY:
            raise QuoteError("quantity")
        unit = int(x["unit_price_minor"])
        line_total = int((quantity * unit).quantize(Decimal(1)))
        line_cost = None if product["cost_minor"] is None else int((quantity * product["cost_minor"]).quantize(Decimal(1)))
        on_hand = stock.get(str(product["id"]))
        line_flags = []
        if product["price_minor"] is None:
            line_flags.append("no_list_price")
        elif unit < product["price_minor"]:
            line_flags.append("below_list")
        if line_cost is None:
            line_flags.append("no_cost")
            costed = False
        else:
            cost_total += line_cost
            if line_total * 10000 < line_cost * (10000 + MIN_MARGIN_BP):
                line_flags.append("below_margin")
        if on_hand is not None and Decimal(str(on_hand)) < quantity:
            line_flags.append("short_stock")
        flags.update(line_flags)
        total += line_total
        out.append({"product_id": str(product["id"]), "code": product["code"], "label": sales_agent._display(product["name"]),
                    "quantity": float(quantity), "unit_price_minor": unit, "line_total_minor": line_total,
                    "list_price_minor": product["price_minor"], "cost_minor": product["cost_minor"],
                    "stock": None if on_hand is None else float(on_hand), "flags": line_flags})
    new_customer = customer_id is None or not conn.scalar(text(f"""SELECT EXISTS(SELECT 1 FROM biz_orders o
      WHERE o.customer_id = CAST(:c AS uuid) AND NOT {biz_metrics._CANCELLED_SQL.format(col="o.status")}
        AND {biz_metrics._LIVE.format(t="o")})"""), {"c": customer_id, "cancelled": list(biz_metrics.CANCELLED)})
    if new_customer and total > NEW_CUSTOMER_LIMIT_MINOR:
        flags.add("new_customer_limit")
    margin = None
    if costed and total > 0:
        margin = max(-1_000_000, int((total - cost_total) * 10000 // total))
    route = "owner_price" if flags & set(TO_OWNER) else "approve"
    return {"lines": out, "total_minor": total, "cost_minor": cost_total if costed else None, "margin_bp": margin,
            "flags": sorted(flags), "route": route, "new_customer": new_customer}


def _vnd(minor):
    return f"{int(minor):,}".replace(",", ".") + " đ"


OWNER_STEPS = ("owner_price", "approve")


def submit(conn, org, row, lines, *, user_id, note="", by_owner=False):
    """Store a priced quote on a case at its quote step and move it to the owner (C or B). The owner (admin+) may
    also enter the price they decided on the owner's steps (review #198 I2): stored, then straight to "send"."""
    _process, step = cases._process_step(row)
    owner_entry = by_owner and step.key in OWNER_STEPS
    if step.form != "quote" and not owner_entry:
        raise cases.CaseError("step")
    customer = row["subject_ref"] if row["subject_type"] == SUBJECT and row["subject_ref"] else None
    quote = price(conn, lines, customer)
    if owner_entry:
        quote["route"] = "owner"
    conn.execute(text("""INSERT INTO case_quotes(id, organization_id, case_id, lines, total_minor, cost_minor, margin_bp,
        flags, route, created_by)
      VALUES (:id, :org, :case, CAST(:lines AS jsonb), :total, :cost, :margin, :flags, :route, :by)"""),
                 {"id": uuid4(), "org": org, "case": row["id"], "lines": _json(quote["lines"]), "total": quote["total_minor"],
                  "cost": quote["cost_minor"], "margin": quote["margin_bp"], "flags": quote["flags"],
                  "route": quote["route"], "by": user_id})
    # No margin or cost in the note: the assignee reads the timeline (review #198 M1).
    summary = f"Báo giá {len(quote['lines'])} dòng, tổng {_vnd(quote['total_minor'])}"
    if owner_entry:
        summary = "Chủ chốt giá: " + summary
    if note:
        summary += f". {note}"
    to_step = "send" if owner_entry else quote["route"]
    cases.advance(conn, org, row, to_step, actor_type="user", actor_id=user_id, note=summary[:cases.MAX_NOTE])
    return quote


def latest(conn, case_id):
    row = conn.execute(text("""SELECT lines, total_minor, cost_minor, margin_bp, flags, route, created_at
      FROM case_quotes WHERE case_id = :id ORDER BY created_at DESC, id DESC LIMIT 1"""), {"id": case_id}).mappings().first()
    return dict(row) if row else None


def latest_many(conn, case_ids):
    """Latest quote of each case, by case id."""
    if not case_ids:
        return {}
    rows = conn.execute(text("""SELECT DISTINCT ON (case_id) case_id, lines, total_minor, cost_minor, margin_bp, flags,
        route, created_at FROM case_quotes WHERE case_id = ANY(:ids) ORDER BY case_id, created_at DESC, id DESC"""),
                        {"ids": list(case_ids)}).mappings().all()
    return {r["case_id"]: {k: v for k, v in r.items() if k != "case_id"} for r in rows}


def open_for(conn, org, *, title, customer_id, assignee_id, created_by, note=""):
    """Open a quote case (one open per customer); returns (id, created)."""
    subject = (SUBJECT, str(customer_id)) if customer_id else ("none", "")
    return cases.open_case(conn, org, QUOTE, title=title, assignee_type="user" if assignee_id else None,
                           assignee_id=assignee_id, subject_type=subject[0], subject_ref=subject[1],
                           created_by=created_by, note=note)


def _json(value):
    return json.dumps(value, ensure_ascii=False)

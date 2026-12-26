"""Purchase proposals over HTTP (ONE-226, DATA-CONTRACT §150).

GET /org/restock (admin+): products running out by supplier, open "Nhập hàng" cases, goods on the way and what is owed
to suppliers, all from synced data. POST /org/cases/{id}/restock (owner): the quantities approved for one case; it
spends nothing by itself, a person then places the order in the business's own software.
"""
from decimal import Decimal
from uuid import UUID

import biz_metrics
import cases
import cases_api
import restock_p7
import support
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from tenant import TenantContext

router = APIRouter()
MAX_ROWS = 100


class Line(BaseModel):
    model_config = ConfigDict(extra="forbid")
    product_id: UUID
    quantity: Decimal = Field(gt=0, le=restock_p7.MAX_QUANTITY, max_digits=9, decimal_places=3)


class Approve(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lines: list[Line] = Field(min_length=1, max_length=restock_p7.MAX_LINES)
    note: str = Field(default="", max_length=500)


def _engine():
    from main import engine  # imported late: main includes this router
    return engine()


def open_cases(conn, step=None, limit=restock_p7.MAX_OPEN):
    """Open restock cases with their latest list, the oldest first."""
    rows = conn.execute(text("""SELECT id, title, step_key, subject_ref, coalesce(step_due_at < now(), false) AS overdue
      FROM cases WHERE process_key = :p AND status = 'open' AND (CAST(:step AS text) IS NULL OR step_key = :step)
      ORDER BY created_at, id LIMIT :n"""), {"p": restock_p7.PROCESS_KEY, "step": step, "n": limit}).mappings().all()
    lists = restock_p7.latest_many(conn, [r["id"] for r in rows])
    return [{"id": str(r["id"]), "title": r["title"], "step": r["step_key"], "subject_ref": r["subject_ref"],
             "step_title": restock_p7.RESTOCK.step(r["step_key"]).title, "overdue": r["overdue"],
             "list": lists.get(r["id"])} for r in rows]


def build(conn):
    live = biz_metrics._LIVE
    groups = restock_p7.plan(conn)
    coming = conn.execute(text(f"""SELECT p.number, p.supplier_name, p.supplier_ref, p.status, p.ordered_on, p.expected_on,
        p.total_minor, coalesce(p.expected_on < current_date, false) AS late
      FROM biz_purchase_orders p WHERE p.status IN ('ordered', 'partial') AND {live.format(t="p")}
      ORDER BY p.expected_on NULLS LAST, p.ordered_on, p.id LIMIT :n"""), {"n": MAX_ROWS}).mappings().all()
    owed = conn.execute(text(f"""SELECT b.external_id, b.supplier_name, b.remaining_minor FROM biz_payables b
      WHERE b.remaining_minor > 0 AND {live.format(t="b")} ORDER BY b.remaining_minor DESC, b.id LIMIT :n"""),
                        {"n": MAX_ROWS}).mappings().all()
    owed_at = biz_metrics.part_read_at(conn, "payables")
    owed_total = conn.scalar(text(f"""SELECT coalesce(sum(b.remaining_minor) FILTER (WHERE b.remaining_minor > 0), 0)
      FROM biz_payables b WHERE {live.format(t="b")}"""))
    has_stock = conn.scalar(text("SELECT EXISTS (SELECT 1 FROM data_sources WHERE entity = 'inventory' AND deleted_at IS NULL)"))
    return {
        "has_stock": has_stock, "fresh": restock_p7.fresh(conn), "cover_days": restock_p7.COVER_DAYS,
        "suppliers": [{"ref": ref, "name": g["name"], "total_minor": restock_p7.total(g["lines"]),
                       "unpriced": sum(x["line_total_minor"] is None for x in g["lines"]), "count": len(g["lines"]),
                       "lines": g["lines"][:restock_p7.MAX_LINES]} for ref, g in list(groups.items())[:MAX_ROWS]],
        "cases": [{k: v for k, v in c.items() if k not in ("list", "subject_ref")}
                  | {"total_minor": c["list"]["total_minor"] if c["list"] else None} for c in open_cases(conn)],
        "on_the_way": [{**p, "supplier_name": p["supplier_name"] or p["supplier_ref"]} for p in map(dict, coming)],
        "owed": [{"name": r["supplier_name"] or r["external_id"], "remaining_minor": r["remaining_minor"]} for r in owed],
        "owed_total_minor": int(owed_total) if owed_at else None, "owed_as_of": owed_at,
    }


@router.get("/org/restock")
@cases_api.access("admin")
def get_restock(request: Request):
    with biz_metrics.snapshot_transaction(_engine(), TenantContext(request.state.session["organization_id"])) as c:
        return build(c)


@router.post("/org/cases/{case_id}/restock")
@cases_api.access("owner")
def approve_restock(case_id: UUID, data: Approve, request: Request):
    s = request.state.session
    body, hits = support.mask(data.note)
    with cases_api._tx(s["organization_id"]) as c:
        row = cases_api._locked(c, case_id)
        try:
            result = restock_p7.approve(c, s["organization_id"], row, [x.model_dump() for x in data.lines],
                                        user_id=s["user_id"], note=" ".join(body.split()))
        except restock_p7.RestockError as error:
            raise HTTPException(422, error.code) from None
        except cases.CaseError as error:
            cases_api._refuse(error)
    return {"id": str(case_id), "total_minor": result["total_minor"], "masked_values": hits}


def approve_list(list_id, request):
    """Duyệt buổi sáng: the list exactly as shown. A list replaced since the page was opened is refused, not swapped."""
    s = request.state.session
    with cases_api._tx(s["organization_id"]) as c:
        case_id = c.scalar(text("SELECT case_id FROM restock_lists WHERE id = :id AND kind = 'suggested'"), {"id": list_id})
        if case_id is None:
            raise HTTPException(409, "kind")
        row = cases_api._locked(c, case_id)
        current = restock_p7.latest(c, case_id)
        if current["id"] != str(list_id):
            raise HTTPException(409, "changed")
        try:
            restock_p7.approve(c, s["organization_id"], row, current["lines"], user_id=s["user_id"])
        except (restock_p7.RestockError, cases.CaseError):
            raise HTTPException(409, "step") from None

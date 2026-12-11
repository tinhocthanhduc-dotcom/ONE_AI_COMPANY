"""HTTP routes of the list of businesses to call or visit (ONE-100, DATA-CONTRACT §80).

- POST /org/prospects/import: admin+ pastes up to 500 rows (name, phone, tax code, address, district, industry,
  registration date) with the kind of list; duplicates by phone/tax code are skipped.
- GET /org/prospects: admin+ list (with numbers) and counts by status and district.
- GET /org/my/prospects: operator+ sees the businesses whose open case is assigned to them.
- POST /org/prospects/{id}/result: admin+, or the assignee: interested (-> inquiry), not_interested, unreachable.
Audit holds ids, kinds, counts and results only. Nothing here sends anything.
"""
from typing import Literal
from uuid import UUID

import prospects
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

router = APIRouter()
COLUMNS = """p.id, p.name, p.phone, p.tax_code, p.address, p.district, p.industry, p.list_kind, p.list_name,
  p.registered_on, p.status, p.status_at, p.status_note, p.inquiry_id, p.created_at"""


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _main():
    import main  # imported late: main includes this router
    return main


def _tx(org):
    return tenant_transaction(_main().engine(), TenantContext(org))


class Row(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(default="", max_length=300)
    phone: str | None = Field(default=None, max_length=30)
    tax_code: str | None = Field(default=None, max_length=30)
    address: str = Field(default="", max_length=400)
    district: str = Field(default="", max_length=150)
    industry: str = Field(default="", max_length=150)
    registered_on: str | None = Field(default=None, max_length=10)


class Import(BaseModel):
    model_config = ConfigDict(extra="forbid")
    list_kind: Literal[prospects.LIST_KINDS]
    list_name: str = Field(default="", max_length=100)
    rows: list[Row] = Field(min_length=1, max_length=prospects.MAX_IMPORT)


class Result(BaseModel):
    model_config = ConfigDict(extra="forbid")
    result: Literal[prospects.STAFF_RESULTS]
    note: str = Field(default="", max_length=300)


def _row(r):
    out = dict(r)
    out["id"] = str(out["id"])
    for k in ("inquiry_id", "case_id"):
        if out.get(k) is not None:
            out[k] = str(out[k])
    return out


@router.post("/org/prospects/import", status_code=201)
@access("admin")
def import_prospects(data: Import, request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        counts = prospects.import_rows(c, s["organization_id"], s["user_id"], [r.model_dump() for r in data.rows],
                                       data.list_kind, data.list_name)
    return counts


@router.get("/org/prospects")
@access("admin")
def list_prospects(request: Request, status: str | None = None):
    if status is not None and status not in ("new", "contacting", "interested", "not_interested", "unreachable",
                                              "customer"):
        raise HTTPException(422, "Invalid filter")
    with _tx(request.state.session["organization_id"]) as c:
        rows = c.execute(text(f"""SELECT {COLUMNS} FROM prospects p WHERE (CAST(:st AS text) IS NULL OR p.status = :st)
          ORDER BY (p.status IN ('contacting', 'new')) DESC, p.district, p.registered_on DESC NULLS LAST, p.created_at DESC
          LIMIT :limit"""), {"st": status, "limit": prospects.MAX_LIST}).mappings().all()
        counts = dict(c.execute(text("SELECT status, count(*) FROM prospects GROUP BY status")).all())
        districts = [dict(r) for r in c.execute(text("""SELECT district, count(*) AS waiting FROM prospects
          WHERE status = 'new' GROUP BY district ORDER BY count(*) DESC, district LIMIT 50""")).mappings()]
    return {"counts": {k: int(v) for k, v in counts.items()}, "waiting_by_district": districts,
            "per_day": prospects.PER_DAY, "prospects": [_row(r) for r in rows]}


@router.get("/org/my/prospects")
@access("operator")
def my_prospects(request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        rows = c.execute(text(f"""SELECT {COLUMNS}, k.id AS case_id FROM cases k JOIN prospects p ON p.id::text = k.subject_ref
          WHERE k.process_key = 'prospect' AND k.subject_type = 'prospect' AND k.status = 'open'
            AND k.assignee_type = 'user' AND k.assignee_id = :me
          ORDER BY p.district, k.step_due_at LIMIT :limit"""), {"me": s["user_id"], "limit": prospects.MAX_LIST}).mappings().all()
    return {"prospects": [_row(r) for r in rows]}


@router.post("/org/prospects/{prospect_id}/result")
@access("operator")
def record_result(prospect_id: UUID, data: Result, request: Request):
    s = request.state.session
    org, user = s["organization_id"], s["user_id"]
    with _tx(org) as c:
        admin = _main().ROLES[s["role"]] >= _main().ROLES["admin"]
        if not admin and not prospects.assigned_to(c, prospect_id, user):
            raise HTTPException(404, "Not found")
        try:
            inquiry_id = prospects.record(c, org, prospect_id, data.result, user, data.note)
        except prospects.Invalid as error:
            code = str(error)
            raise HTTPException({"not_found": 404, "final": 409}.get(code, 422), code) from None
    return {"id": str(prospect_id), "result": data.result, "inquiry_id": str(inquiry_id) if inquiry_id else None}

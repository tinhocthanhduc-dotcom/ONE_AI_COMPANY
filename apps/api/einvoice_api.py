"""HTTP API for e-invoice drafts of ONE's own invoices (ONE-058 PR1, level C).

Only the ONE organization sees it (others get 404, like the ledger). Read: admin and above. Buyer details,
export and recording the e-invoice number: owner. The export is a file for the owner; nothing is sent or
issued from ONE.
"""
import hashlib
from typing import Annotated
from uuid import UUID, uuid4

import einvoice
from fastapi import APIRouter, Body, HTTPException, Request, Response
from ledger_api import _house, _log, _rows, _tx, _write
from sqlalchemy import text

router = APIRouter(prefix="/org/ledger")


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


BUYER = "c.legal_name, c.tax_code, c.address, c.invoice_email"
CANDIDATES = f"""SELECT i.id, i.number, i.customer_id, c.name, {BUYER}, i.description, i.amount_minor, i.issue_date,
    i.period_month, i.status
  FROM ledger_invoices i
  JOIN ledger_customers c ON c.organization_id = i.organization_id AND c.id = i.customer_id
  WHERE i.status IN ('draft', 'issued')
    AND NOT EXISTS (SELECT 1 FROM ledger_einvoice_refs r WHERE r.organization_id = i.organization_id
                    AND r.invoice_id = i.id)"""


@router.get("/einvoice")
@access("admin")
def einvoice_overview(request: Request):
    """Invoices still without an e-invoice (with what to complete), buyers, and recorded references."""
    org, _s = _house(request)
    with _tx(org) as c:
        pending = _rows(c, CANDIDATES + " ORDER BY i.issue_date, i.number")
        for row in pending:
            row["missing"] = einvoice.missing(row)
            for key in ("legal_name", "address", "invoice_email"):
                row.pop(key)
        buyers = _rows(c, f"SELECT c.id, c.name, {BUYER} FROM ledger_customers c ORDER BY c.name, c.id")
        refs = _rows(c, """SELECT r.invoice_id, i.number, r.ref, r.issued_on, r.created_at FROM ledger_einvoice_refs r
          JOIN ledger_invoices i ON i.organization_id = r.organization_id AND i.id = r.invoice_id
          ORDER BY r.created_at DESC""")
    return {"pending": pending, "buyers": buyers, "refs": refs, "vat_rates": list(einvoice.VAT_RATES)}


@router.post("/customers/{customer_id}/invoice-info")
@access("owner")
def set_buyer_info(customer_id: UUID, data: einvoice.BuyerInfo, request: Request):
    org, s = _house(request)
    info = einvoice.valid_buyer(data)
    if info is None:
        raise HTTPException(422, "Invalid tax code or e-mail")

    def run():
        with _tx(org) as c:
            found = c.execute(text("""UPDATE ledger_customers SET legal_name=:legal_name, tax_code=:tax_code,
                address=:address, invoice_email=:invoice_email WHERE id=:id RETURNING id"""),
                              info | {"id": customer_id}).first()
            if found is None:
                raise HTTPException(404, "Not found")
            # Which fields are filled, never their values.
            _log(c, org, s, request, "customer.invoice_info", "ledger_customer", customer_id,
                 filled=sorted(k for k, v in info.items() if v))
    _write(run)
    return {"id": customer_id}


@router.post("/einvoice/export")
@access("owner")
def export_drafts(data: einvoice.ExportRequest, request: Request):
    """The .xlsx draft for the chosen invoices. Refused when any is void, unknown or already has an e-invoice."""
    org, s = _house(request)
    if data.vat_rate not in einvoice.VAT_RATES:
        raise HTTPException(422, "Invalid VAT rate")
    ids = list(dict.fromkeys(data.invoice_ids))
    with _tx(org) as c:
        rows = [dict(r) for r in c.execute(text(CANDIDATES + " AND i.id = ANY(:ids) ORDER BY i.issue_date, i.number"),
                                           {"ids": ids}).mappings()]
        if len(rows) != len(ids):
            raise HTTPException(409, "Conflict")
        content = einvoice.build_xlsx(rows, data.vat_rate, data.amount_includes_vat)
        _log(c, org, s, request, "einvoice.export", None, None, invoices=[r["number"] for r in rows],
             vat_rate=data.vat_rate, amount_includes_vat=data.amount_includes_vat,
             file_sha256_16=hashlib.sha256(content).hexdigest()[:16])
    name = f"one-hoa-don-nhap-{rows[0]['issue_date'].isoformat()}.xlsx"
    return Response(content, media_type=einvoice.XLSX, headers={
        "content-disposition": f'attachment; filename="{name}"', "cache-control": "no-store",
        "x-content-type-options": "nosniff"})


@router.post("/invoices/{invoice_id}/einvoice-ref", status_code=201)
@access("owner")
def record_ref(invoice_id: UUID, data: Annotated[einvoice.RefCreate, Body()], request: Request):
    """The owner records the symbol-number the software gave the e-invoice. Once per invoice."""
    org, s = _house(request)
    ref = einvoice.clean(data.ref)
    if not einvoice.REF.match(ref):
        raise HTTPException(422, "Invalid reference")
    ref_id = uuid4()

    def run():
        with _tx(org) as c:
            number = c.scalar(text("SELECT number FROM ledger_invoices WHERE id=:id"), {"id": invoice_id})
            if number is None:
                raise HTTPException(404, "Not found")
            c.execute(text("""INSERT INTO ledger_einvoice_refs(id, organization_id, invoice_id, ref, issued_on, created_by)
              VALUES (:id, :org, :inv, :ref, :on, :user)"""),
                      {"id": ref_id, "org": org, "inv": invoice_id, "ref": ref, "on": data.issued_on,
                       "user": s["user_id"]})
            _log(c, org, s, request, "einvoice.ref", "ledger_invoice", invoice_id, number=number, ref=ref)
    _write(run)
    return {"id": ref_id}

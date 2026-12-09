"""ONE-058 PR1: e-invoice draft file for ONE's own invoices, level C (synthetic data, isolated PostgreSQL)."""
# ruff: noqa: F811
import io
import json

import einvoice
import openpyxl
import pytest
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_auth import sign_in
from test_budget import budget_context, context  # noqa: F401
from test_ledger import as_role, customer, invoice, lctx  # noqa: F401

BUYER = {"legal_name": "CÔNG TY TNHH THÀNH ĐỨC", "tax_code": "0312345678", "address": "1 Đường A, TP.HCM",
         "invoice_email": "ketoan@example.invalid"}


def export(client, ids, rate="10", includes=True):
    return client.post("/org/ledger/einvoice/export",
                       json={"invoice_ids": ids, "vat_rate": rate, "amount_includes_vat": includes})


def sheet(response):
    book = openpyxl.load_workbook(io.BytesIO(response.content))
    rows = list(book["HoaDon"].iter_rows(values_only=True))
    return [dict(zip(rows[0], r, strict=True)) for r in rows[1:]], book


def test_nc_058_01_split_amount_rounding():
    assert einvoice.split_amount(2_000_000, "10", True) == (1_818_182, 181_818, 2_000_000)
    assert einvoice.split_amount(2_000_000, "10", False) == (2_000_000, 200_000, 2_200_000)
    assert einvoice.split_amount(1_000_005, "8", False) == (1_000_005, 80_000, 1_080_005)
    assert einvoice.split_amount(1_080_005, "8", True) == (1_000_005, 80_000, 1_080_005)
    for code in ("0", "KCT", "KKKNT"):
        assert einvoice.split_amount(500_000, code, True) == (500_000, 0, 500_000)


def test_nc_058_02_export_file_and_audit(lctx):
    owner = sign_in(lctx)
    cust = customer(owner, "Thành Đức")
    plain = customer(owner, "Khách lẻ")
    assert owner.post(f"/org/ledger/customers/{cust}/invoice-info", json=BUYER).status_code == 200
    a = invoice(owner, cust, 2_000_000)
    b = invoice(owner, plain, 330_000, issue_it=False)
    view = owner.get("/org/ledger/einvoice").json()
    pending = {p["number"]: p for p in view["pending"]}
    assert pending[a["number"]]["missing"] == [] and "email nhận hóa đơn" in pending[b["number"]]["missing"]
    assert "invoice_email" not in pending[a["number"]] and view["vat_rates"] == list(einvoice.VAT_RATES)

    r = export(owner, [a["id"], b["id"]])
    assert r.status_code == 200 and r.headers["content-type"] == einvoice.XLSX
    assert r.headers["content-disposition"].startswith("attachment;") and r.headers["cache-control"] == "no-store"
    rows, book = sheet(r)
    assert book.sheetnames == ["HoaDon", "HuongDan"] and "10%" in book["HuongDan"]["A2"].value
    first = next(x for x in rows if x["Số chứng từ ONE"] == a["number"])
    assert first["Mã số thuế người mua"] == "0312345678" and first["Tên đơn vị mua"] == BUYER["legal_name"]
    assert (first["Thành tiền chưa thuế"], first["Tiền thuế GTGT"], first["Tổng tiền thanh toán"]) == (1_818_182, 181_818, 2_000_000)
    second = next(x for x in rows if x["Số chứng từ ONE"] == b["number"])
    assert second["Tên đơn vị mua"] == "Khách lẻ" and "email" in second["Cần kiểm tra"]

    with lctx["admin"].connect() as c:
        audit = [r[0] for r in c.execute(text("""SELECT metadata FROM audit_events WHERE organization_id=:a
          AND action IN ('ledger.einvoice.export', 'ledger.customer.invoice_info')"""), lctx)]
    dumped = json.dumps(audit, ensure_ascii=False)
    assert "0312345678" not in dumped and "ketoan@" not in dumped and "Đường A" not in dumped
    assert any(m.get("vat_rate") == "10" and len(m.get("file_sha256_16", "")) == 16 for m in audit)


def test_nc_058_03_no_formula_injection(lctx):
    owner = sign_in(lctx)
    cust = customer(owner, "=HYPERLINK(\"http://x\")")
    inv = invoice(owner, cust, 100_000)
    r = export(owner, [inv["id"]], rate="KCT")
    book = openpyxl.load_workbook(io.BytesIO(r.content))
    cell = book["HoaDon"]["D2"]
    assert cell.value.startswith("=HYPERLINK") and cell.data_type == "s"
    assert all(c.data_type != "f" for row in book["HoaDon"].iter_rows() for c in row)


def test_nc_058_04_refs_once_and_block_reexport(lctx):
    owner = sign_in(lctx)
    cust = customer(owner, "Thành Đức")
    inv = invoice(owner, cust, 2_000_000)
    body = {"ref": "1C26TAA-0000123", "issued_on": "2026-11-06"}
    assert owner.post(f"/org/ledger/invoices/{inv['id']}/einvoice-ref", json=body).status_code == 201
    assert owner.post(f"/org/ledger/invoices/{inv['id']}/einvoice-ref", json=body | {"ref": "1C26TAA-9"}).status_code == 409
    assert export(owner, [inv["id"]]).status_code == 409
    assert owner.get("/org/ledger/einvoice").json()["pending"] == []
    # A voided ONE invoice gets no reference; a bad reference is refused.
    other = invoice(owner, cust, 5_000, issue_it=False)
    assert owner.post(f"/org/ledger/invoices/{other['id']}/einvoice-ref", json=body | {"ref": "=1+1"}).status_code == 422
    assert owner.post(f"/org/ledger/invoices/{other['id']}/void", json={"reason": "nhầm"}).status_code == 200
    assert owner.post(f"/org/ledger/invoices/{other['id']}/einvoice-ref", json=body | {"ref": "X-2"}).status_code == 409
    assert export(owner, [other["id"]]).status_code == 409
    # Insert-only in the database too.
    with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(lctx["a"])) as c:
        c.execute(text("UPDATE ledger_einvoice_refs SET ref='Y'"))


def test_nc_058_05_roles_house_and_validation(lctx, monkeypatch):
    owner = sign_in(lctx)
    cust = customer(owner, "Thành Đức")
    inv = invoice(owner, cust, 1_000)
    assert owner.post(f"/org/ledger/customers/{cust}/invoice-info", json=BUYER | {"tax_code": "123"}).status_code == 422
    assert owner.post(f"/org/ledger/customers/{cust}/invoice-info", json=BUYER | {"invoice_email": "x"}).status_code == 422
    assert export(owner, [inv["id"]], rate="7").status_code == 422
    no_mode = owner.post("/org/ledger/einvoice/export", json={"invoice_ids": [inv["id"]], "vat_rate": "10"})
    assert no_mode.status_code == 422
    owner.post("/auth/logout")
    for role, read in (("viewer", 403), ("operator", 403), ("admin", 200)):
        client = as_role(lctx, role)
        assert client.get("/org/ledger/einvoice").status_code == read, role
        assert export(client, [inv["id"]]).status_code == 403, role
        assert client.post(f"/org/ledger/customers/{cust}/invoice-info", json=BUYER).status_code == 403, role
        assert client.post(f"/org/ledger/invoices/{inv['id']}/einvoice-ref",
                           json={"ref": "A-1", "issued_on": "2026-11-06"}).status_code == 403, role
        client.post("/auth/logout")
    owner = sign_in(lctx)
    monkeypatch.setenv("ONE_HOUSE_ORG_ID", str(lctx["b"]))
    assert owner.get("/org/ledger/einvoice").status_code == 404
    assert export(owner, [inv["id"]]).status_code == 404


def test_nc_064_08_one_dong_difference_is_flagged(lctx):
    # 1_000_000 incl. 10%: net 909_091, tax 90_909; recomputed from net = 90_909.1 -> 90_909 (same).
    assert not einvoice.recomputed_tax_differs(909_091, 90_909, "10")
    # Find a total whose recomputed tax differs and check the export flags it.
    total = next(t for t in range(100_000, 101_000) if einvoice.recomputed_tax_differs(
        *einvoice.split_amount(t, "8", True)[:2], "8"))
    owner = sign_in(lctx)
    cust = customer(owner, "Thành Đức")
    inv = invoice(owner, cust, total)
    ok = invoice(owner, cust, 108_000)
    rows, book = sheet(export(owner, [inv["id"], ok["id"]], rate="8", includes=True))
    flags = {r["Số chứng từ ONE"]: r["Cần kiểm tra"] for r in rows}
    assert "lệch 1 đồng" in flags[inv["number"]] and "lệch 1 đồng" not in flags[ok["number"]]
    assert "lệch 1 đồng" in book["HuongDan"]["A6"].value
    rows, _ = sheet(export(owner, [inv["id"]], rate="8", includes=False))
    assert "lệch" not in rows[0]["Cần kiểm tra"]

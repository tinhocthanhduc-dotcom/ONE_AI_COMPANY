"""ONE-035 PR1: Excel/CSV uploads read by the sync service (NC-035-01..09)."""
import io
import time
import zipfile
from datetime import datetime
from uuid import uuid4

import file_reader
import openpyxl
import pytest
import sync
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_auth import context  # noqa: F401  (fixture)
from test_sync import runs, sync_engine, yctx  # noqa: F401  (fixtures)

XLSX = {"kind": "xlsx_upload", "entity": "products", "name": "Sản phẩm Excel", "source_ref": None, "config": {},
        "mapping": {"external_id": "Mã", "name": "Tên", "price": "Giá"}}
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def workbook(rows, sheet="Sheet1", extra_sheets=()):
    book = openpyxl.Workbook()
    ws = book.active
    ws.title = sheet
    for row in rows:
        ws.append(row)
    for name in extra_sheets:
        book.create_sheet(name).append(["x"])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def rezip(content, replace=None, add=None):
    """Copy an xlsx, replacing or adding entries (to build hostile files from a valid one)."""
    src, out = zipfile.ZipFile(io.BytesIO(content)), io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            dst.writestr(item.filename, (replace or {}).get(item.filename, src.read(item.filename)))
        for name, data in (add or {}).items():
            dst.writestr(name, data)
    return out.getvalue()


def new_source(ctx, body=XLSX):
    r = ctx["client"].post("/org/data-sources", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def upload(ctx, source, content, client=None):
    return (client or ctx["client"]).post(f"/org/data-sources/{source['id']}/upload", content=content,
                                          headers={"content-type": XLSX_TYPE})


def run(ctx):
    return sync.process_due(ctx["sync"], uuid4())


def products(ctx):
    with ctx["admin"].connect() as c:
        return dict(c.execute(text("SELECT external_id, price_minor FROM biz_products WHERE organization_id=:a"), ctx).all())


def test_nc_035_01_owner_upload_is_synced_and_api_cannot_read_it_back(yctx):  # noqa: F811
    source = new_source(yctx)
    content = workbook([["Mã", "Tên", "Giá"], ["SP1", "Mực in", 1200000], ["SP2", "Giấy A4", "65.000 đ"], [None, None, None]])
    r = upload(yctx, source, content)
    assert r.status_code == 201 and r.json()["format"] == "xlsx" and r.json()["sync_run_id"]
    assert "Mực" not in r.text
    assert run(yctx) == {"succeeded": 1}
    assert products(yctx) == {"SP1": 1200000, "SP2": 65000}
    got = yctx["client"].get(f"/org/data-sources/{source['id']}").json()
    assert got["status"] == "active" and got["verified_at"] and got["file"]["format"] == "xlsx"
    assert got["last_run"]["status"] == "succeeded" and got["last_run"]["rows_written"] == 2
    for sql in ("SELECT content FROM source_files", "SELECT * FROM source_files"):
        with pytest.raises(DBAPIError) as exc, tenant_transaction(engine(), TenantContext(yctx["a"])) as c:
            c.execute(text(sql))
        assert exc.value.orig.sqlstate == "42501"
    with yctx["admin"].connect() as c:
        meta = c.scalar(text("SELECT metadata FROM audit_events WHERE organization_id=:a AND action='source.upload'"), yctx)
    assert meta["format"] == "xlsx" and meta["size_bytes"] == len(content) and "Mực" not in str(meta)
    # Scheduled passes do not re-read an uploaded file: only a new upload or "sync now" does.
    with yctx["admin"].begin() as c:
        c.execute(text("UPDATE sync_runs SET created_at=now() - interval '3 days' WHERE source_id=:s"), {"s": source["id"]})
    assert run(yctx) == {}


def test_nc_035_02_only_owner_uploads_and_only_to_upload_sources(yctx):  # noqa: F811
    source = new_source(yctx)
    sheet = new_source(yctx, {**XLSX, "kind": "fake", "name": "Giả"})
    content = workbook([["Mã", "Tên", "Giá"], ["SP1", "x", 1]])
    assert upload(yctx, sheet, content).status_code == 422
    assert yctx["client"].post(f"/org/data-sources/{uuid4()}/upload", content=content).status_code == 404
    with yctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='admin' WHERE id=:id"), {"id": yctx["member_viewer"]})
    from test_auth import sign_in
    admin = sign_in(yctx, "viewer")
    assert upload(yctx, source, content, client=admin).status_code == 403
    with yctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM source_files WHERE organization_id=:a"), yctx) == 0


def test_nc_035_03_formulas_are_never_evaluated(yctx):  # noqa: F811
    source = new_source(yctx)
    # openpyxl writes formulas without a cached result, like a file built by a script: there is
    # no stored value, so nothing is computed and the cell reads as empty.
    content = workbook([["Mã", "Tên", "Giá"], ["SP1", "Có công thức", "=1000*2"], ["SP2", '=HYPERLINK("http://evil.invalid","x")', 5],
                        ["SP3", "Lệnh", "=cmd|' /C calc'!A0"]])
    assert upload(yctx, source, content).status_code == 201
    assert run(yctx) == {"succeeded": 1}
    [last] = runs(yctx, source["id"])
    assert last["rows_written"] == 2 and last["skip_reasons"] == {"missing_required": 1}
    assert products(yctx) == {"SP1": None, "SP3": None}


@pytest.mark.parametrize(("name", "make", "code"), [
    ("zip bomb", lambda ok: rezip(ok, add={"xl/media/pad.bin": b"\0" * 40_000_000}), "zip_ratio"),
    ("too many entries", lambda ok: rezip(ok, add={f"xl/media/{i}.bin": b"x" for i in range(250)}), "zip_too_many_entries"),
    ("macro", lambda ok: rezip(ok, add={"xl/vbaProject.bin": b"VBA"}), "macro_file"),
    ("old xls", lambda _ok: b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 100, "old_excel_format"),
    ("not utf-8 csv", lambda _ok: b"M\xe3;T\xean\n", "csv_encoding"),
    ("broken zip", lambda ok: ok[:200], "bad_xlsx"),
])
def test_nc_035_04_hostile_files_refused_at_upload_and_at_sync(yctx, name, make, code):  # noqa: F811
    source = new_source(yctx)
    bad = make(workbook([["Mã", "Tên", "Giá"], ["SP1", "x", 1]]))
    r = upload(yctx, source, bad)
    assert r.status_code == 422 and code in r.json()["detail"], name
    # The sync service checks again even if a file got past the API (defence in depth).
    with yctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO source_files(organization_id,source_id,format,size_bytes,sha256,content,uploaded_by)
          VALUES (:a,:s,:f,:n,:h,:c,:u)"""), {"a": yctx["a"], "s": source["id"], "f": "csv" if code == "csv_encoding" else "xlsx",
                                           "n": len(bad), "h": "0" * 64, "c": bad, "u": yctx["owner"]})
    assert yctx["client"].post(f"/org/data-sources/{source['id']}/sync").status_code == 201
    assert run(yctx) == {"failed": 1}
    assert runs(yctx, source["id"])[-1]["error_code"] in (code, "format_mismatch")
    assert products(yctx) == {}


def test_nc_035_05_xml_entities_are_not_expanded(yctx):  # noqa: F811
    source = new_source(yctx)
    ok = workbook([["Mã", "Tên", "Giá"], ["SP1", "x", 1]])
    lol = ('<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
           '<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">]><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
           '<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>&c;</t></is></c></row></sheetData></worksheet>')
    assert upload(yctx, source, rezip(ok, replace={"xl/worksheets/sheet1.xml": lol.encode()})).status_code == 201
    assert run(yctx) == {"failed": 1}
    assert runs(yctx, source["id"])[-1]["error_code"] == "bad_xlsx"


def test_nc_035_06_size_limit_before_reading(yctx):  # noqa: F811
    source = new_source(yctx)
    big = b"a," * (file_reader.MAX_FILE_BYTES // 2 + 10)
    assert upload(yctx, source, big).status_code == 413
    # Other routes keep the small JSON limit.
    assert yctx["client"].post("/org/data-sources", content=b"{" + b" " * 70_000 + b"}",
                               headers={"content-type": "application/json"}).status_code == 413


def test_nc_035_07_new_upload_replaces_rows_and_unlinks_references(yctx):  # noqa: F811
    source = new_source(yctx)
    assert upload(yctx, source, workbook([["Mã", "Tên", "Giá"], ["SP1", "a", 1], ["SP2", "b", 2]])).status_code == 201
    run(yctx)
    lines = new_source(yctx, {**XLSX, "name": "Dòng đơn", "entity": "inventory",
                              "mapping": {"external_id": "Mã kho", "product_external_id": "Mã SP", "quantity": "SL"}})
    upload(yctx, lines, workbook([["Mã kho", "Mã SP", "SL"], ["K1", "SP2", 5]]))
    run(yctx)
    with yctx["admin"].connect() as c:
        assert c.scalar(text("SELECT product_id IS NOT NULL FROM biz_inventory WHERE organization_id=:a"), yctx)
    assert upload(yctx, source, workbook([["Mã", "Tên", "Giá"], ["SP1", "a", 10], ["SP3", "c", 3]])).status_code == 201
    assert run(yctx) == {"succeeded": 1}
    assert products(yctx) == {"SP1": 10, "SP3": 3}
    with yctx["admin"].connect() as c:
        assert c.scalar(text("SELECT product_id FROM biz_inventory WHERE organization_id=:a"), yctx) is None
        meta = c.execute(text("""SELECT metadata FROM audit_events WHERE organization_id=:a AND action='sync.completed'
          ORDER BY created_at DESC LIMIT 1"""), yctx).scalar()
    assert meta["rows_removed"] == 1
    # A file with no valid row removes nothing (more likely a wrong file than an empty shop).
    upload(yctx, source, workbook([["Mã", "Tên", "Giá"], ["SP9", "", 1]]))
    assert run(yctx) == {"succeeded": 1}
    assert products(yctx) == {"SP1": 10, "SP3": 3}
    # A row with a bad cell keeps its previous version; a mostly broken file removes nothing.
    upload(yctx, source, workbook([["Mã", "Tên", "Giá"], ["SP1", "a", 11], ["SP3", "c", "1,5"]]))
    assert run(yctx) == {"succeeded": 1}
    assert products(yctx) == {"SP1": 11, "SP3": 3}
    upload(yctx, source, workbook([["Mã", "Tên", "Giá"], ["SP1", "a", 12], ["X1", "", 1], ["X2", "", 1]]))
    assert run(yctx) == {"succeeded": 1}
    assert products(yctx) == {"SP1": 12, "SP3": 3}


def test_nc_035_08_deleting_the_source_deletes_the_file_now(yctx):  # noqa: F811
    source = new_source(yctx)
    upload(yctx, source, workbook([["Mã", "Tên", "Giá"], ["SP1", "a", 1]]))
    assert yctx["client"].delete(f"/org/data-sources/{source['id']}").status_code == 200
    with yctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM source_files WHERE source_id=:s"), {"s": source["id"]}) == 0
    assert upload(yctx, source, workbook([["Mã"], ["x"]])).status_code == 404


def test_nc_035_09_csv_and_named_sheet(yctx):  # noqa: F811
    source = new_source(yctx)
    csv_bytes = "﻿Mã;Tên;Giá\nSP1;Mực in;1.200.000\nSP2;\"Giấy; loại 1\";65000\n".encode()
    r = upload(yctx, source, csv_bytes)
    assert r.status_code == 201 and r.json()["format"] == "csv"
    assert run(yctx) == {"succeeded": 1}
    assert products(yctx) == {"SP1": 1200000, "SP2": 65000}
    named = new_source(yctx, {**XLSX, "name": "Theo sheet", "config": {"sheet": "Hàng"}})
    upload(yctx, named, workbook([["x"]], sheet="Bìa", extra_sheets=()))
    assert run(yctx) == {"failed": 1}
    assert runs(yctx, named["id"])[-1]["error_code"] == "sheet_not_found"
    book = openpyxl.Workbook()
    book.active.append(["bìa"])
    ws = book.create_sheet("Hàng")
    ws.append(["Mã", "Tên", "Giá"])
    ws.append(["SP7", "Ngày", datetime.fromisoformat("2026-12-08T09:30")])  # Excel cells carry no time zone
    ws.append(["SP8", "Đúng", 7000.0])
    out = io.BytesIO()
    book.save(out)
    upload(yctx, named, out.getvalue())
    assert run(yctx) == {"succeeded": 1}
    [*_, last] = runs(yctx, named["id"])
    assert last["rows_written"] == 1 and last["skip_reasons"] == {"bad_number": 1}


SHEET_NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'


def huge_sheet(dimension, last_cell, last_row):
    """A ~2 KB xlsx that declares a huge sheet: header in row 1, one cell far away."""
    xml = (f'<?xml version="1.0" encoding="UTF-8"?><worksheet {SHEET_NS}><dimension ref="{dimension}"/><sheetData>'
           '<row r="1"><c r="A1" t="inlineStr"><is><t>Mã</t></is></c><c r="B1" t="inlineStr"><is><t>Tên</t></is></c></row>'
           f'<row r="{last_row}"><c r="{last_cell}" t="inlineStr"><is><t>x</t></is></c></row></sheetData></worksheet>')
    return rezip(workbook([["x"]]), replace={"xl/worksheets/sheet1.xml": xml.encode()})


@pytest.mark.parametrize(("dimension", "cell", "row"), [
    ("A1:XFD1048576", "XFD1048576", 1048576),   # widest and longest sheet Excel allows
    ("A1:B50000000", "B50000000", 50000000),    # one cell at a row index far past any real sheet
    ("A1:XFD20000", "XFD20000", 20000),
])
def test_nc_035_22_declared_huge_sheet_stops_early(dimension, cell, row):
    content = huge_sheet(dimension, cell, row)
    assert len(content) < 5000
    started = time.monotonic()
    with pytest.raises(file_reader.FileRejected) as exc:
        file_reader.read_file(content, "xlsx", None, 50_000)
    assert exc.value.code in ("too_many_blank_rows", "too_many_rows")
    assert time.monotonic() - started < 30


def test_nc_035_23_parser_runs_isolated_with_time_limit(yctx):  # noqa: F811
    rows = [["Mã", "Tên", "Giá"]] + [[f"SP{i}", "x" * 50, i] for i in range(20_000)]
    with pytest.raises(file_reader.FileRejected, match="file_timeout"):
        file_reader.read_file(workbook(rows), "xlsx", None, 50_000, timeout=0.01)
    # In a run, the time limit is a recorded error and the sync loop carries on with other sources.
    source = new_source(yctx)
    upload(yctx, source, huge_sheet("A1:XFD1048576", "XFD1048576", 1048576))
    other = new_source(yctx, {**XLSX, "name": "Nguồn tốt"})
    upload(yctx, other, workbook([["Mã", "Tên", "Giá"], ["SP1", "a", 1]]))
    assert run(yctx) == {"failed": 1, "succeeded": 1}
    assert runs(yctx, source["id"])[-1]["error_code"] == "too_many_blank_rows"


def test_detect_format_and_reader_limits():
    assert file_reader.detect_format(b"a,b\n1,2\n") == "csv"
    for bad in (b"", b"x" * (file_reader.MAX_FILE_BYTES + 1), b"a\x00b"):
        with pytest.raises(file_reader.FileRejected):
            file_reader.detect_format(bad)
    rows = [["h"]] + [[i] for i in range(5)]
    with pytest.raises(file_reader.FileRejected, match="too_many_rows"):
        file_reader.read_xlsx(workbook(rows), max_rows=3)


def test_web_source_fields_match_the_api():
    import os
    import re

    import data_sources
    path = os.path.join(os.path.dirname(__file__), "..", "web", "app", "lib", "forms.mjs")
    with open(path, encoding="utf-8") as f:
        block = f.read().split("export const SOURCE_ENTITIES = {", 1)[1].split("\n};", 1)[0]
    web = {}
    for entity, body in re.findall(r"(\w+): \{ label: \"[^\"]+\", fields: \[(.*?)\] \}", block, re.DOTALL):
        fields = re.findall(r"\[\"(\w+)\", \"[^\"]+\", (true|false)\]", body)
        web[entity] = ({k for k, r in fields if r == "true"}, {k for k, r in fields if r == "false"})
    # ONE-047 / ONE-050 PR2 / ONE-055: search terms, post metrics, reviews and (ONE-066) conversations come only from their
    # connectors; (ONE-154) ink calls, contracts and equipment only from the app API.
    assert web == {e: (set(req), set(opt)) for e, (req, opt) in data_sources.FIELDS.items()
                   if e not in ("search_terms", "post_metrics", "reviews", "conversations", *data_sources.APP_ONLY_ENTITIES)}

"""Read uploaded Excel/CSV files into rows (ONE-035 PR1, ADR-0003 D3).

Only stored values are read: openpyxl in read-only, data-only mode never evaluates formulas, runs
macros or follows external links, and parses XML through defusedxml. Before openpyxl sees a file,
its zip directory is checked so a small upload cannot expand into gigabytes (zip bomb), and files
with macros or encryption are refused. Errors are short codes; cell values never appear in them.
"""
import csv
import io
import zipfile

import openpyxl
from openpyxl.xml import DEFUSEDXML

MAX_FILE_BYTES = 5_000_000
MAX_ZIP_ENTRIES = 200
MAX_UNZIPPED_BYTES = 60_000_000
MAX_ENTRY_RATIO = 150  # uncompressed / compressed for any entry over 1 MB
MAX_COLUMNS = 100
MAX_HEADER_CHARS = 200
XLSX_MAGIC = b"PK\x03\x04"


class FileRejected(ValueError):
    """The file cannot be read safely; .code is what the sync run records."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def detect_format(content):
    """'xlsx' or 'csv' from the bytes themselves (never from a file name), else FileRejected."""
    if not isinstance(content, bytes | bytearray) or not 1 <= len(content) <= MAX_FILE_BYTES:
        raise FileRejected("file_size")
    if content[:4] == XLSX_MAGIC:
        return "xlsx"
    if content[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise FileRejected("old_excel_format")  # .xls / encrypted OOXML (CFB container)
    try:
        bytes(content).decode("utf-8-sig")
    except UnicodeDecodeError:
        raise FileRejected("csv_encoding") from None
    if b"\x00" in content:
        raise FileRejected("not_text")
    return "csv"


def check_zip(content):
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile:
        raise FileRejected("bad_xlsx") from None
    with archive:
        entries = archive.infolist()
        if len(entries) > MAX_ZIP_ENTRIES:
            raise FileRejected("zip_too_many_entries")
        total = 0
        names = set()
        for entry in entries:
            if entry.flag_bits & 0x1:
                raise FileRejected("encrypted_file")
            total += entry.file_size
            if total > MAX_UNZIPPED_BYTES:
                raise FileRejected("zip_too_large")
            if entry.file_size > 1_000_000 and entry.file_size > MAX_ENTRY_RATIO * max(entry.compress_size, 1):
                raise FileRejected("zip_ratio")
            names.add(entry.filename.lower())
        if any(n.endswith("vbaproject.bin") for n in names):
            raise FileRejected("macro_file")
        if "[content_types].xml" not in names or not any(n.startswith("xl/worksheets/") for n in names):
            raise FileRejected("bad_xlsx")


def headers_of(raw):
    headers = []
    for value in raw[:MAX_COLUMNS]:
        header = "" if value is None else " ".join(str(value).split())
        headers.append(header[:MAX_HEADER_CHARS])
    return headers


def rows_of(headers, values_iter, max_rows):
    rows = []
    for values in values_iter:
        if values is None or all(v is None or (isinstance(v, str) and not v.strip()) for v in values):
            continue  # blank line
        if len(rows) >= max_rows:
            raise FileRejected("too_many_rows")
        rows.append({h: v for h, v in zip(headers, values[:MAX_COLUMNS], strict=False) if h})
    return rows


def read_xlsx(content, sheet=None, max_rows=50_000):
    if not DEFUSEDXML:
        raise FileRejected("reader_unsafe")  # defusedxml must be installed (requirements.txt)
    check_zip(content)
    try:
        book = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True, keep_links=False, keep_vba=False)
    except Exception:  # noqa: BLE001 - any parser failure is the same answer for the owner
        raise FileRejected("bad_xlsx") from None
    try:
        if sheet is None:
            ws = book.worksheets[0] if book.worksheets else None
        else:
            ws = book[sheet] if sheet in book.sheetnames else None
        if ws is None:
            raise FileRejected("sheet_not_found")
        lines = ws.iter_rows(values_only=True)
        header_row = next(lines, None)
        if header_row is None:
            return []
        return rows_of(headers_of(list(header_row)), (list(r) for r in lines), max_rows)
    except FileRejected:
        raise
    except Exception:  # noqa: BLE001
        raise FileRejected("bad_xlsx") from None
    finally:
        book.close()


def read_csv(content, max_rows=50_000):
    text = bytes(content).decode("utf-8-sig")
    sample = text[:20_000]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = ","
    csv.field_size_limit(100_000)
    try:
        lines = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
        header_row = next(lines, None)
        if header_row is None:
            return []
        return rows_of(headers_of(header_row), ([v if v != "" else None for v in r] for r in lines), max_rows)
    except csv.Error:
        raise FileRejected("bad_csv") from None


def read_file(content, file_format, sheet=None, max_rows=50_000):
    if detect_format(content) != file_format:
        raise FileRejected("format_mismatch")
    if file_format == "xlsx":
        return read_xlsx(content, sheet, max_rows)
    return read_csv(content, max_rows)

"""Read uploaded Excel/CSV files into rows (ONE-035 PR1, ADR-0003 D3).

Only stored values are read: openpyxl in read-only, data-only mode never evaluates formulas, runs
macros or follows external links, and parses XML through defusedxml. Before openpyxl sees a file,
its zip directory is checked so a small upload cannot expand into gigabytes (zip bomb), and files
with macros or encryption are refused. Errors are short codes; cell values never appear in them.
"""
import csv
import io
import multiprocessing
import resource
import zipfile

import openpyxl
from openpyxl.xml import DEFUSEDXML

MAX_FILE_BYTES = 5_000_000
MAX_ZIP_ENTRIES = 200
MAX_UNZIPPED_BYTES = 60_000_000
MAX_ENTRY_RATIO = 150  # uncompressed / compressed for any entry over 1 MB
MAX_COLUMNS = 100
MAX_HEADER_CHARS = 200
# Blank lines are scanned too, so they count toward a budget: a sheet that declares millions of
# empty rows (or puts one cell at row 50,000,000) stops here instead of being walked to the end.
MAX_BLANK_ROWS = 10_000
# The parser runs in a child process with these limits; the sync loop survives a hostile file.
PARSE_TIMEOUT_SECONDS = 120
PARSE_MEMORY_BYTES = 2_000_000_000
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
    """Rows as {header: value}; every scanned line, blank or not, counts toward the limits."""
    rows, blank = [], 0
    for values in values_iter:
        cells = list(values[:MAX_COLUMNS]) if values is not None else []
        if all(v is None or (isinstance(v, str) and not v.strip()) for v in cells):
            blank += 1
            if blank > MAX_BLANK_ROWS:
                raise FileRejected("too_many_blank_rows")
            continue
        if len(rows) >= max_rows:
            raise FileRejected("too_many_rows")
        rows.append({h: v for h, v in zip(headers, cells, strict=False) if h})
    return rows


def sheet_rows(ws, last_row):
    """Rows of a read-only sheet as lists of MAX_COLUMNS values, missing rows as blank lists.

    TikTok Shop's order export writes every cell in its own <row r="n"> element; openpyxl's read-only iterator keeps
    only the first element of a row number, so the export would read as one column. Consecutive elements with the
    same row number are merged here. Every parsed cell counts toward a budget, so repeated rows cannot run unbounded.
    """
    from openpyxl.worksheet._reader import WorkSheetParser
    book, budget = ws.parent, last_row * MAX_COLUMNS * 2
    blank = [None] * MAX_COLUMNS
    current, values, seen = 0, None, 0
    with ws._get_source() as src:
        parser = WorkSheetParser(src, ws._shared_strings, data_only=book.data_only, epoch=book.epoch,
                                 date_formats=book._date_formats, timedelta_formats=book._timedelta_formats)
        for idx, cells in parser.parse():
            seen += len(cells)
            if seen > budget:
                raise FileRejected("too_many_cells")
            if idx > last_row:
                # Rows past the limit still count as the blank rows before them (rows_of rejects them).
                if values is not None:
                    yield values
                for _ in range(current + 1, last_row + 1):
                    yield list(blank)
                return
            if idx < current:
                continue  # an earlier row again, out of order: ignored
            if idx > current:
                if values is not None:
                    yield values
                for _ in range(current + 1, idx):
                    yield list(blank)
                current, values = idx, list(blank)
            for cell in cells:
                if 1 <= cell["column"] <= MAX_COLUMNS:
                    values[cell["column"] - 1] = cell["value"]
    if values is not None:
        yield values


def read_xlsx(content, sheet=None, max_rows=50_000, headers_only=False):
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
        # Bound both axes while parsing: openpyxl pads each row to the widest declared column and
        # fills gaps between row numbers, so neither the <dimension> nor row indexes are trusted.
        last_row = 1 + max_rows + MAX_BLANK_ROWS + 1
        lines = sheet_rows(ws, last_row)
        header_row = next(lines, None)
        if header_row is None:
            return []
        if headers_only:
            return headers_of(list(header_row))
        return rows_of(headers_of(list(header_row)), (list(r) for r in lines), max_rows)
    except FileRejected:
        raise
    except Exception:  # noqa: BLE001
        raise FileRejected("bad_xlsx") from None
    finally:
        book.close()


def read_csv(content, max_rows=50_000, headers_only=False):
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
        if headers_only:
            return headers_of(header_row)
        return rows_of(headers_of(header_row), ([v if v != "" else None for v in r] for r in lines), max_rows)
    except csv.Error:
        raise FileRejected("bad_csv") from None


def _read(content, file_format, sheet, max_rows, headers_only=False):
    if detect_format(content) != file_format:
        raise FileRejected("format_mismatch")
    if file_format == "xlsx":
        return read_xlsx(content, sheet, max_rows, headers_only)
    return read_csv(content, max_rows, headers_only)


def _child(conn, content, file_format, sheet, max_rows, memory, headers_only=False):
    try:
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        conn.send(("ok", _read(content, file_format, sheet, max_rows, headers_only)))
    except FileRejected as exc:
        conn.send(("rejected", exc.code))
    except MemoryError:
        conn.send(("rejected", "file_too_complex"))
    except Exception:  # noqa: BLE001 - only a code crosses back
        conn.send(("rejected", "bad_file"))
    finally:
        conn.close()


def read_file(content, file_format, sheet=None, max_rows=50_000, timeout=None, memory=None, headers_only=False):
    """Parse in a separate process with a time and memory limit; returns rows (or the first line's column names)
    or FileRejected."""
    timeout = PARSE_TIMEOUT_SECONDS if timeout is None else timeout
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=_child, args=(child, bytes(content), file_format, sheet, max_rows,
                                            memory or PARSE_MEMORY_BYTES, headers_only), daemon=True)
    proc.start()
    child.close()
    try:
        if not parent.poll(timeout):
            raise FileRejected("file_timeout")
        try:
            status, value = parent.recv()
        except EOFError:
            raise FileRejected("file_too_complex") from None  # the child died (killed, out of memory)
    finally:
        if proc.is_alive():
            proc.kill()
        proc.join(5)
        parent.close()
    if status != "ok":
        raise FileRejected(value)
    return value

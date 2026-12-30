"""Open a new business in one sitting (ONE-231, DATA-CONTRACT §155).

GET /org/start (admin+): what is loaded, and every process that opens cases by itself with the number of cases it would
open (ONE-243: null for the plans ONE makes by itself, which cannot be tried).
POST /org/start/shop (owner): one form connects every kind of data KiotViet or Sapo gives.
POST /org/start/file/{entity} (owner): an Excel/CSV file as the sales software exports it; ONE finds the columns itself.
POST /org/start/processes (owner): turn one process on or off (process_switches.py).

Sources made here are the same sources as on "Nguồn dữ liệu"; the sync service reads and checks them the same way.
"""
import json
import re
import unicodedata
from typing import Literal
from uuid import uuid4

import agent_staff
import data_sources
import file_reader
import process_switches
import staff
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import text
from starlette.concurrency import run_in_threadpool
from tenant import TenantContext, tenant_transaction

router = APIRouter()
HEADER_SECONDS = 20
LABELS = {"products": "Sản phẩm", "customers": "Khách hàng", "orders": "Đơn hàng", "inventory": "Tồn kho", "receivables": "Công nợ"}
SHOPS = {"kiotviet": ("KiotViet", "retailer", data_sources.KIOTVIET_FIELDS), "sapo": ("Sapo", "store", data_sources.SAPO_FIELDS)}
# Rows of these files point at rows of the first one: loading it again links them.
FOLLOWERS = {"products": ("inventory",), "customers": ("orders", "receivables")}
# A file without these loads, but a process has nothing to work with: the page says so.
WANTED = {"customers": ("phone",), "orders": ("customer_external_id",), "receivables": ("customer_external_id", "due_date")}

_PRODUCT = ("ma hang", "ma hang hoa", "ma san pham", "ma sp", "ma sku", "sku", "ma vat tu", "ma sku phien ban", "ma phien ban")
_CUSTOMER = ("ma khach hang", "ma khach", "ma kh", "ma doi tuong")
# Column names as sales software and hand-kept files write them, best first; compared without accents, case or signs.
ALIASES = {
    "products": {
        "external_id": _PRODUCT, "code": _PRODUCT,
        "name": ("ten hang", "ten hang hoa", "ten san pham", "ten sp", "ten vat tu", "ten"),
        "category": ("nhom hang", "nhom hang 3 cap", "nhom san pham", "loai san pham", "danh muc"),
        "unit": ("dvt", "don vi tinh", "don vi"),
        "price": ("gia ban", "gia ban le", "pl gia ban le", "don gia"),
        "cost": ("gia von", "gia nhap", "pl gia nhap"),
    },
    "customers": {
        "external_id": _CUSTOMER, "code": _CUSTOMER,
        "display_name": ("ten khach hang", "ten khach", "ten hien thi", "ten kh", "ho ten", "ho va ten", "khach hang", "ten"),
        "phone": ("dien thoai", "so dien thoai", "sdt", "sdt khach hang", "di dong"),
        "tax_code": ("ma so thue", "mst"),
        "segment": ("nhom khach hang", "nhom khach", "loai khach"),
        "province": ("tinh thanh", "tinh thanh pho", "tinh"),
    },
    "orders": {
        "external_id": ("ma hoa don", "ma don hang", "ma don", "so don", "so don hang", "so hoa don", "so chung tu", "ma dh"),
        "ordered_at": ("thoi gian", "ngay dat", "ngay ban", "ngay ban hang", "ngay dat hang", "ngay tao", "ngay tao don",
                       "ngay hoa don", "ngay chung tu", "ngay"),
        "total": ("khach can tra", "khach phai tra", "tong tien", "tong cong", "tong thanh toan", "thanh tien", "tong tien hang"),
        "customer_external_id": _CUSTOMER,
        "status": ("trang thai", "trang thai don hang", "trang thai don"),
        "discount": ("giam gia", "giam gia hoa don", "chiet khau"),
        "channel": ("kenh ban", "kenh ban hang", "nguon don", "nguon"),
    },
    "inventory": {
        "external_id": _PRODUCT, "product_external_id": _PRODUCT,
        "quantity": ("ton kho", "ton", "so luong ton", "sl ton", "ton cuoi", "ton cuoi ky", "co the ban", "so luong"),
        "min_level": ("ton nho nhat", "ton toi thieu", "muc ton toi thieu", "dinh muc ton it nhat"),
    },
    "receivables": {
        "external_id": ("ma khoan no", "ma hoa don", "ma don hang", "so hoa don", "so chung tu", "ma chung tu", *_CUSTOMER),
        "customer_external_id": _CUSTOMER,
        "amount": ("no can thu hien tai", "no hien tai", "con no", "con lai", "so tien no", "cong no", "phai thu", "no cuoi ky",
                   "so tien"),
        "due_date": ("han tra", "han thanh toan", "ngay den han", "den han"),
    },
}
ENTITIES = tuple(ALIASES)


class Shop(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["kiotviet", "sapo"]
    shop: str = Field(min_length=1, max_length=100)
    secret: str = Field(min_length=1, max_length=4096, repr=False)


class Process(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: Literal["collect", "repurchase", "review_ask", "sales_push", "restock", "repair", "auto_plan", "day_plan"]
    enabled: bool = Field(strict=True)


def _access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _tx(request):
    from main import engine  # imported late: main includes this router
    return tenant_transaction(engine(), TenantContext(request.state.session["organization_id"]))


def plain(header):
    """'Mã khách hàng (*)' -> 'ma khach hang'."""
    folded = unicodedata.normalize("NFD", str(header).lower().replace("đ", "d"))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", "".join(ch for ch in folded if not unicodedata.combining(ch))).split())


def guess(entity, headers):
    """{field: column as written in the file}; a column name used twice in the file is never guessed."""
    names, twice = {}, set()
    for h in headers:
        if h and data_sources.HEADER.match(h):
            key = plain(h)
            if key in names:
                twice.add(key)
            names[key] = h
    found = {}
    for field, aliases in ALIASES[entity].items():
        hit = next((a for a in aliases if a in names and a not in twice), None)
        if hit:
            found[field] = names[hit]
    return found


def _live(c, entities):
    return c.execute(text("""SELECT id, kind, entity, config, mapping FROM data_sources
      WHERE deleted_at IS NULL AND entity = ANY(:e) ORDER BY created_at, id"""), {"e": list(entities)}).mappings().all()


def _own_file(source):
    return source["kind"] == "xlsx_upload" and "template" not in source["config"]


def _queue(c, request, source_id, trigger="manual"):
    s = request.state.session
    c.execute(text("""INSERT INTO sync_runs(id, organization_id, source_id, trigger, requested_by)
      SELECT :id, :org, :source, :trigger, :user WHERE NOT EXISTS (SELECT 1 FROM sync_runs
        WHERE source_id = :source AND status IN ('queued', 'running'))"""),
              {"id": uuid4(), "org": s["organization_id"], "source": source_id, "trigger": trigger, "user": s["user_id"]})


@router.get("/org/start")
@_access("admin")
def get_start(request: Request):
    org = request.state.session["organization_id"]
    with _tx(request) as c:
        rows = c.execute(text("""SELECT s.entity, s.kind, s.status, s.mapping, r.status AS run, r.error_code, r.rows_written,
            r.rows_skipped FROM data_sources s LEFT JOIN LATERAL (SELECT * FROM sync_runs r WHERE r.source_id = s.id
              ORDER BY r.created_at DESC, r.id DESC LIMIT 1) r ON true
          WHERE s.deleted_at IS NULL AND s.entity = ANY(:e) ORDER BY s.created_at, s.id"""), {"e": list(ENTITIES)}).mappings().all()
        sources = [{"entity": r["entity"], "kind": r["kind"], "status": r["status"], "run": r["run"], "error_code": r["error_code"],
                    "rows_written": r["rows_written"], "rows_skipped": r["rows_skipped"],
                    "columns": r["mapping"] if r["kind"] == "xlsx_upload" else {},
                    "missing": [f for f in WANTED.get(r["entity"], ()) if f not in r["mapping"]] if r["kind"] == "xlsx_upload" else []}
                   for r in rows]
        processes = []
        for key in process_switches.KEYS:
            enabled = process_switches.on(c, key)
            processes.append({"key": key, "enabled": enabled,
                              "would_open": None if enabled else process_switches.would_open(c, org, key)})
        # ONE-245: Việc nobody has, so a business of one person sees that step 3 is still to do. ONE-247: and whether
        # "AI làm thay" is already on for the department, still off, or cannot take its Việc at all.
        handed = agent_staff.enabled(c)
        waiting = [u | {"ai": "none" if u["department"] not in agent_staff.DEPARTMENT_ROLES
                        else "on" if u["department"] in handed else "off"} for u in staff.unassigned(c)]
    return {"entities": [{"entity": e, "sources": [x for x in sources if x["entity"] == e]} for e in ENTITIES],
            "processes": processes, "unassigned": waiting}


@router.post("/org/start/shop", status_code=201)
@_access("owner")
def connect_shop(data: Shop, request: Request):
    from main import add_source, lock_sources
    label, field, fields = SHOPS[data.kind]
    try:
        wanted = [data_sources.SourceCreate(kind=data.kind, entity=e, name=f"{LABELS[e]} ({label})", config={field: data.shop},
                                            secret=data.secret) for e in fields]
    except ValidationError:
        raise HTTPException(422, "Invalid shop name or key") from None
    with _tx(request) as c:
        lock_sources(c, request)
        # A second source of the same kind of data would count every order twice.
        if _live(c, fields):
            raise HTTPException(409, "Data of this kind already has a source")
        made = [add_source(c, request, w) for w in wanted]
        for row in made:
            _queue(c, request, row["id"])
    return {"kind": data.kind, "entities": [r["entity"] for r in made]}


@router.post("/org/start/file/{entity}", status_code=201)
@_access("owner")
async def load_file(entity: Literal["products", "customers", "orders", "inventory", "receivables"], request: Request):
    content = await request.body()
    return await run_in_threadpool(_load_file, entity, request, content)


def _load_file(entity, request, content):
    from main import add_source, lock_sources, store_upload
    try:
        file_format = file_reader.detect_format(content)
        if file_format == "xlsx":
            file_reader.check_zip(content)
        headers = file_reader.read_file(content, file_format, timeout=HEADER_SECONDS, headers_only=True)
    except file_reader.FileRejected as exc:
        raise HTTPException(422, f"File refused: {exc.code}") from None
    mapping = guess(entity, headers)
    required, _optional = data_sources.FIELDS[entity]
    with _tx(request) as c:
        lock_sources(c, request)
        live = _live(c, [entity])
        if any(not _own_file(s) for s in live) or len(live) > 1:
            raise HTTPException(409, "Data of this kind already has a source")
        if live:  # a column named before and still in the file is kept, also over what guess() would take
            mapping |= {field: column for field, column in live[0]["mapping"].items() if column in headers}
        missing = sorted(required - set(mapping))
        if missing:
            raise HTTPException(422, "Missing columns: " + ",".join(missing))
        source_id = live[0]["id"] if live else add_source(c, request, data_sources.SourceCreate(
            kind="xlsx_upload", entity=entity, name=f"{LABELS[entity]} (file)", mapping=mapping))["id"]
        if live and mapping != live[0]["mapping"]:
            c.execute(text("UPDATE data_sources SET mapping = CAST(:m AS jsonb), updated_at = now() WHERE id = :id"),
                      {"m": json.dumps(mapping, ensure_ascii=False), "id": source_id})
        store_upload(c, source_id, request, content, file_format)
        for other in _live(c, FOLLOWERS.get(entity, ())):
            if _own_file(other) and c.scalar(text("SELECT EXISTS (SELECT 1 FROM source_files WHERE source_id = :id)"),
                                             {"id": other["id"]}):
                _queue(c, request, other["id"], trigger="schedule")
    return {"entity": entity, "columns": mapping, "missing": [f for f in WANTED.get(entity, ()) if f not in mapping]}


@router.post("/org/start/processes")
@_access("owner")
def set_process(data: Process, request: Request):
    s = request.state.session
    with _tx(request) as c:
        process_switches.switch(c, s["organization_id"], s["user_id"], data.key, data.enabled, request)
    return {"key": data.key, "enabled": data.enabled}

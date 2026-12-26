"""Sync service (ONE-034 PR2, ADR-0003 D3, D4): reads customer sources into the biz_* tables.

Runs as its own container with the one_sync database role (RLS enforced, writes only biz_*,
sync_runs and source status) and ONE_SECRETS_PRIVATE_KEY. It has no model provider or GitHub key.
Per source: claim a run (lease), read the source through its connector, check the verification
code the owner placed in the source (every run), map columns to canonical fields, upsert rows,
record counts and skip reasons (codes only, never values). Also purges rows of sources deleted
more than 30 days ago (ADR-0003 point 5).
"""
import contextlib
import json
import logging
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from uuid import uuid4
from zoneinfo import ZoneInfo

import audit
import campaign
import data_sources
import facebook_insights
import facebook_messenger
import file_reader
import google_reviews
import gsc
import kiotviet
import marketplace_files
import match_keys
import model_input
import pg_source
import sapo
import secret_box
import sheets
import thanhduc_api
from model_input import CONTROL, INVISIBLE
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from tenant import TenantContext, tenant_transaction

log = logging.getLogger("one.sync")
LEASE = timedelta(minutes=10)
MAX_ROWS = 50_000
MAX_MINOR = 10**13
VN = ZoneInfo("Asia/Ho_Chi_Minh")
SOURCE_COLUMNS = ("id, organization_id, kind, entity, name, source_ref, config, mapping, status, verify_code, "
                  "secret_ciphertext, secret_key_id, verified_at, deleted_at")


class SyncFailed(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass
class SourceData:
    verify_value: str | None
    rows: list = field(default_factory=list)  # list of {column header: cell value}
    # ONE-226: canonical rows read with the entity (the app's purchasing with its stock); None = could not be read.
    extra: dict = field(default_factory=dict)


# ---------------------------------------------------------------- connectors

FAKE_DATA = {}  # tests: {str(source_id): SourceData}


def fake_connector(source, _secret):
    """Synthetic data for local runs and tests; only when ONE_ALLOW_FAKE_SOURCES=1."""
    if os.environ.get("ONE_ALLOW_FAKE_SOURCES") != "1":
        raise SyncFailed("kind_disabled")
    if str(source["id"]) in FAKE_DATA:
        return FAKE_DATA[str(source["id"])]
    header = {canonical: column for canonical, column in source["mapping"].items()}
    sample = {"external_id": "1", "name": "Sản phẩm mẫu", "display_name": "Khách mẫu", "ordered_at": "2026-12-01",
              "total": "100000", "order_external_id": "1", "quantity": "1", "unit_price": "100000",
              "line_total": "100000", "amount": "100000",
              "date": "2026-12-01", "query": "mực in", "page": "https://example.com/", "clicks": "1", "impressions": "10",
              "position": "7.5"}
    row = {header[k]: v for k, v in sample.items() if k in header}
    return SourceData(verify_value=source["verify_code"], rows=[row])


def upload_connector(source, _secret):
    """Rows of the owner's latest uploaded Excel/CSV file (source_files, read by execute)."""
    stored = source.get("file")
    if stored is None:
        raise SyncFailed("no_file")
    try:
        rows = file_reader.read_file(bytes(stored["content"]), stored["format"], source["config"].get("sheet"), MAX_ROWS)
    except file_reader.FileRejected as exc:
        raise SyncFailed(exc.code) from None
    template = source["config"].get("template")
    if template is not None:
        # ONE-166: a Shopee / TikTok Shop order export: rows become orders that carry lines, products and buyer.
        try:
            rows = marketplace_files.to_orders(rows, template, source["organization_id"])
        except marketplace_files.TemplateMismatch:
            raise SyncFailed("template_mismatch") from None
    return SourceData(verify_value=None, rows=rows)


CONNECTORS = {"fake": fake_connector, "xlsx_upload": upload_connector, "google_sheets": sheets.make_connector(),
              "gsc": gsc.make_connector(), "kiotviet": kiotviet.make_connector(),
              "sapo": sapo.make_connector(), "facebook_page": facebook_insights.make_connector(),
              "google_business": google_reviews.make_connector(),
              "facebook_messenger": facebook_messenger.make_connector(),
              "postgres_ro": pg_source.make_connector(), "thanhduc_api": thanhduc_api.make_connector()}
# The owner uploads these files through the authenticated API, which is the proof of control;
# there is no ONE_VERIFY sheet to read.
SELF_VERIFIED = frozenset({"xlsx_upload"})


# ---------------------------------------------------------------- parsing

def clean_text(value, limit):
    if value is None:
        return None
    text_value = CONTROL.sub(" ", INVISIBLE.sub("", str(value))).strip()
    if not text_value:
        return None
    if len(text_value) > limit:
        raise ValueError("too_long")
    return text_value


def parse_minor(value):
    """Whole đồng from 1200000, '1.200.000', '1,200,000 đ'; refuses decimals and negatives."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError("bad_number")  # noqa: TRY004 - the code is what the run records
    if isinstance(value, int):
        number = value
    elif isinstance(value, float):
        if not value.is_integer():
            raise ValueError("bad_number")
        number = int(value)
    else:
        raw = re.sub(r"(?i)\s|đ|vnd", "", str(value))
        if not re.fullmatch(r"\d{1,3}(?:([.,])\d{3})(?:\1\d{3})*|\d+", raw):
            raise ValueError("bad_number")
        number = int(re.sub(r"[.,]", "", raw))
    if not 0 <= number <= MAX_MINOR:
        raise ValueError("bad_number")
    return number


# ONE-205: amounts of the app's P&L; a profit line may be a loss.
PL_MONEY = {"revenue", "cost", "gross", "payroll", "expenses", "other", "before_owner", "owner_salary", "net", "cash_net"}
PL_LIMIT = 10**12
PL_MONTH = re.compile(r"^20[0-9]{2}-(0[1-9]|1[0-2])$")


def parse_signed_minor(value):
    """Whole đồng that may be negative (an int from a connector, never text from a sheet)."""
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or not -PL_LIMIT <= value <= PL_LIMIT:
        raise ValueError("bad_number")
    return value


def parse_quantity(value, allow_negative=False):
    if value is None or value == "":
        return None
    raw = str(value).strip().replace(" ", "")
    if re.fullmatch(r"-?\d+,\d{1,3}", raw):
        raw = raw.replace(",", ".")
    try:
        number = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError("bad_number") from exc
    if not number.is_finite() or abs(number) >= Decimal("1e11") or (number < 0 and not allow_negative):
        raise ValueError("bad_number")
    return number.quantize(Decimal("0.001"))


def parse_date(value):
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = str(value).strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=VN).date()
        except ValueError:
            continue
    raise ValueError("bad_date")


def parse_timestamp(value, tz=VN):
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=tz)
    raw = str(value).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M"):
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=tz)
        except ValueError:
            continue
    return datetime.combine(parse_date(raw), datetime.min.time(), tzinfo=tz)


# canonical field -> (parser, required-by-entity is in data_sources.FIELDS)
TEXT_LIMITS = {"external_id": 200, "code": 100, "name": 300, "display_name": 300, "category": 200, "unit": 50,
               "status": 50, "segment": 200, "province": 100, "channel": 100, "warehouse": 200,
               "customer_external_id": 200, "order_external_id": 200, "product_external_id": 200,
               # ONE-047 search terms (text of strangers' searches and page addresses: data only)
               "query": 500, "page": 1000, "number": 40,
               # ONE-120: code of the person who sold (matched to staff_profiles.seller_code)
               "seller": 100,
               # ONE-123: Báo thu and service tickets of the app API source.
               "method": 50, "source_type": 50, "source_external_id": 200, "kind": 50,
               # ONE-154: ink calls, contracts, equipment of the app API source.
               "result": 50, "model_name": 200}
# ONE-119: the code of a ONE inquiry carried by a quote or an order; anything else is dropped, not an error.
ONE_REF = re.compile(r"ONE-[0-9A-F]{8}")
QUOTE_STATUSES = ("draft", "sent", "accepted", "rejected", "cancelled")
# ONE-123: statuses of Báo thu and service tickets as the app API names them; anything else is stored as NULL.
RECEIPT_STATUSES = ("pending", "confirmed", "rejected", "cancelled")
RECEIPT_SOURCES = ("order", "service_ticket", "opening_debt")
TICKET_STATUSES = ("open", "completed", "failed", "cancelled")
# ONE-154: as the app API names them; anything else is stored as NULL.
INK_RESULTS = ("dat_muc", "hen_lai", "khong_nghe", "con_muc", "chuyen_noi_khac")
CONTRACT_STATUSES = ("sent", "active", "stopped")


def _flag(value):
    """ONE-154: a yes/no the app sends as JSON true/false (None stays None)."""
    if value is None or type(value) is bool:
        return value
    raise ValueError("bad_value")


def _document(v):
    """ONE-152: the document a receipt pays or a receivable owes; both parts or neither (a type outside the list,
    or a type without an id, names nothing)."""
    kind, ref = (v.get("source_type") or "").lower(), v.get("source_external_id")
    if kind in RECEIPT_SOURCES and ref:
        return {"source_type": kind, "source_external_id": ref}
    return {"source_type": None, "source_external_id": None}
MONEY = {"price", "cost", "total", "discount", "unit_price", "line_total", "amount", "paid", "vat_total", "receivable"}
COUNTS = {"clicks", "impressions", "reactions", "comments", "shares", "views"}


def _review_rating(value):
    if type(value) is not int or not 1 <= value <= 5:
        raise ValueError("bad_number")
    return value


def _review_flag(value):
    if type(value) is not bool:
        raise ValueError("bad_value")
    return value


def _review_time(value):
    if value is None:
        return None
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("bad_date")
    return value


def _review_comment(value):
    """ONE-055: e-mail addresses, phone numbers and other level-R values are masked before storing."""
    if value is None:
        return None
    masked, _hits = model_input._clean_text(clean_text(value, google_reviews.MAX_COMMENT) or "")
    return masked.strip()[:4096] or None


def _review_state(value):
    if value is not None and value not in google_reviews.REPLY_STATES:
        raise ValueError("bad_value")
    return value


def _conversation_ref(value):
    if facebook_messenger.check_psid(value) is None:
        raise ValueError("bad_value")
    return value


def _conversation_id(value):
    if facebook_messenger.check_conversation_id(value) is None:
        raise ValueError("bad_value")
    return value


def _conversation_message(value):
    """ONE-066: e-mail addresses, phone numbers and other level-R values are masked before storing."""
    if value is None:
        return None
    masked, _hits = model_input._clean_text(clean_text(value, facebook_messenger.MAX_MESSAGE) or "")
    return masked.strip()[:facebook_messenger.MAX_MESSAGE] or None


# The Messenger connector hands typed values too.
CONVERSATION_PARSERS = {"external_id": _conversation_id, "customer_ref": _conversation_ref,
                        "last_customer_at": _review_time, "last_page_at": _review_time,
                        "message": _conversation_message}
# Conversations whose customer has not written for this long are deleted.
CONVERSATION_KEEP_DAYS = 30


# The Business Profile connector hands typed values (no spreadsheet text to parse).
REVIEW_PARSERS = {"reviewed_at": _review_time, "replied_at": _review_time, "rating": _review_rating,
                  "replied": _review_flag, "comment": _review_comment, "reply_state": _review_state}
# Search Console keeps 16 months; older search term rows are dropped.
SEARCH_TERMS_DAYS = 486


def _pl_value(canonical, value):
    if canonical in PL_MONEY:
        return parse_signed_minor(value)
    if canonical == "external_id":
        if not isinstance(value, str) or not PL_MONTH.fullmatch(value):
            raise ValueError("bad_value")
        return value
    if canonical == "month":
        day = parse_date(value)
        if day is not None and day.day != 1:
            raise ValueError("bad_date")
        return day
    return parse_timestamp(value)  # as_of


def map_row(entity, mapping, row, org=None):
    """Canonical values for one source row; ValueError(code) when a value cannot be used."""
    required, _optional = data_sources.FIELDS[entity]
    out = {}
    for canonical, column in mapping.items():
        value = row.get(column)
        if entity == "pl_months":
            out[canonical] = _pl_value(canonical, value)
        elif canonical in MONEY:
            out[canonical] = parse_minor(value)
        elif canonical in ("reserved", "min_level"):
            # ONE-226: a bad extra figure must not cost the stock row itself.
            try:
                out[canonical] = parse_quantity(value)
            except ValueError:
                out[canonical] = None
        elif canonical == "quantity":
            out[canonical] = parse_quantity(value, allow_negative=entity == "inventory")
        elif entity == "reviews" and canonical in REVIEW_PARSERS:
            out[canonical] = REVIEW_PARSERS[canonical](value)
        elif entity == "conversations":
            out[canonical] = CONVERSATION_PARSERS[canonical](value)
        elif canonical == "one_ref":
            code = value.strip().upper() if isinstance(value, str) else ""
            out[canonical] = code if ONE_REF.fullmatch(code) else None
        elif canonical == "seller":
            # ONE-120: a seller code too long to be a code is dropped (the order still counts), not an error.
            try:
                out[canonical] = clean_text(value, TEXT_LIMITS["seller"])
            except ValueError:
                out[canonical] = None
        elif canonical in ("ordered_at", "snapshot_at", "posted_at", "quoted_at", "opened_at", "priced_at", "completed_at",
                           "decided_at", "called_at", "stopped_at"):
            out[canonical] = parse_timestamp(value)
        elif canonical in ("due_date", "date", "signed_on", "apply_until", "valid_until", "warranty_until", "support_until"):
            out[canonical] = parse_date(value)
        elif canonical in COUNTS:
            out[canonical] = parse_minor(value)
        elif canonical == "active":
            out[canonical] = _flag(value)
        elif canonical == "position":
            out[canonical] = parse_quantity(value)
        elif canonical in ("phone", "tax_code"):
            # ONE-099: only a keyed hash is kept (match_keys); an invalid number gives no hash, not an error.
            out[canonical] = match_keys.digest("phone" if canonical == "phone" else "tax", value, org)
        elif canonical == "campaign":
            # ONE-050: a note may hold names or phone numbers; only the campaign code is kept.
            out[canonical] = campaign.find_code(value)
        else:
            out[canonical] = clean_text(value, TEXT_LIMITS[canonical])
    if any(out.get(name) is None for name in required):
        raise ValueError("missing_required")
    return out


# ---------------------------------------------------------------- writing

# Sources whose ids are only meaningful within the same provider (KiotViet ids are small numbers
# that an Excel sheet may reuse): their references resolve only to rows of the same kind (#115 L2).
SAME_KIND_LOOKUP = frozenset({"kiotviet", "sapo", "postgres_ro", "thanhduc_api"})
# Shop sources whose orders carry their lines and cover a recent window only.
SHOP_KINDS = frozenset({"kiotviet", "sapo"})
# Sources whose orders carry their lines (ONE-123: the app API reads all orders, so missing ones are removed).
LINE_KINDS = SHOP_KINDS | {"thanhduc_api"}
# Connectors that fill canonical names. A source keeps the mapping of the day it was made, so fields added later
# (ONE-050 campaign, ONE-099 phone/tax_code) come from the current definition instead of staying unread.
CANONICAL_MAPPINGS = {"kiotviet": data_sources.KIOTVIET_MAPPING, "sapo": data_sources.SAPO_MAPPING,
                      "postgres_ro": data_sources.POSTGRES_MAPPING, "thanhduc_api": data_sources.THANHDUC_API_MAPPING}


def is_marketplace(source):
    """ONE-166: an uploaded Shopee / TikTok Shop order export (orders with lines, products and buyer)."""
    return source["kind"] == "xlsx_upload" and isinstance(source["config"], dict) and "template" in source["config"]


def carries_lines(source):
    return source["entity"] == "orders" and (source["kind"] in LINE_KINDS or is_marketplace(source))


def write_marketplace_refs(conn, org, source_id, row, cache):
    """ONE-166: the buyer and the products of one marketplace order, written before the order and its lines."""
    customer = row.get("customer")
    if isinstance(customer, dict):
        write_row(conn, org, source_id, "customers", map_row("customers", CUSTOMER_FIELDS, customer, org), cache)
    for product in row.get("products") or []:
        with contextlib.suppress(ValueError):
            write_row(conn, org, source_id, "products", map_row("products", PRODUCT_FIELDS, product, org), cache)


RECIPIENT_KEY_ENV = "ONE_RECIPIENT_PUBLIC_KEY"


def write_recipient(conn, org, source_id, order_external_id, recipient, counts):
    """ONE-167: the recipient of a marketplace order, sealed for the API (ONE_RECIPIENT_PRIVATE_KEY) and bound to the
    organization and order. Without the public key nothing is kept (counted as recipients_not_kept). A recipient the
    owner erased stays erased: the marker row is never overwritten."""
    if not isinstance(recipient, dict):
        return
    try:
        key = secret_box.public_key_from_env(RECIPIENT_KEY_ENV)
    except secret_box.SecretError:
        counts["reasons"]["recipients_not_kept"] = counts["reasons"].get("recipients_not_kept", 0) + 1
        return
    order_id = conn.scalar(text("SELECT id FROM biz_orders WHERE source_id=:s AND external_id=:x"),
                           {"s": source_id, "x": order_external_id})
    if order_id is None:
        return
    body = json.dumps({k: str(recipient.get(k) or "")[:marketplace_files.RECIPIENT_LIMITS[k]]
                       for k in marketplace_files.RECIPIENT_LIMITS}, ensure_ascii=False, separators=(",", ":"))
    sealed, key_id = secret_box.seal(key, org, order_id, body)
    conn.execute(text("""INSERT INTO biz_order_recipients(id, organization_id, source_id, order_id, sealed, key_id)
      VALUES (:id, :org, :s, :o, :sealed, :kid)
      ON CONFLICT (organization_id, order_id) DO UPDATE SET sealed=EXCLUDED.sealed, key_id=EXCLUDED.key_id,
        source_id=EXCLUDED.source_id, synced_at=now()
      WHERE biz_order_recipients.erased_at IS NULL"""),
                 {"id": uuid4(), "org": org, "s": source_id, "o": order_id, "sealed": sealed, "kid": key_id})


def write_fees(conn, source_id, order_external_id, fees, basis, payout=None, settled_at=None):
    """ONE-171: the marketplace fees of one order (amounts only). 'estimate' from the order export, 'settled' from the
    income / settlement export; the profit report prefers settled."""
    if not isinstance(fees, dict) or not isinstance(fees.get("parts"), dict):
        return
    parts = {str(k)[:20]: int(v) for k, v in list(fees["parts"].items())[:12] if isinstance(v, int) and 0 <= v < 10**12}
    row = conn.execute(text("SELECT id, organization_id FROM biz_orders WHERE source_id=:s AND external_id=:x"),
                       {"s": source_id, "x": order_external_id}).first()
    if row is None:
        return
    conn.execute(text("""INSERT INTO biz_order_fees(id, organization_id, source_id, order_id, basis, fee_minor, payout_minor,
        parts, settled_at)
      VALUES (:id, :org, :s, :o, :basis, :fee, :payout, CAST(:parts AS jsonb), :settled)
      ON CONFLICT (organization_id, order_id, basis) DO UPDATE SET fee_minor=EXCLUDED.fee_minor,
        payout_minor=EXCLUDED.payout_minor, parts=EXCLUDED.parts, settled_at=EXCLUDED.settled_at,
        source_id=EXCLUDED.source_id, synced_at=now()"""),
                 {"id": uuid4(), "org": row.organization_id, "s": source_id, "o": row.id, "basis": basis,
                  "fee": sum(parts.values()), "payout": payout, "parts": json.dumps(parts), "settled": settled_at})


CUSTOMER_FIELDS = {name: name for name in ("external_id", "display_name", "province", "segment")}
PRODUCT_FIELDS = {name: name for name in ("external_id", "name", "code")}


def effective_mapping(source):
    """The stored mapping, completed with the fields a canonical connector fills today."""
    current = CANONICAL_MAPPINGS.get(source["kind"], {}).get(source["entity"])
    return source["mapping"] if current is None else source["mapping"] | current


def _lookup(conn, table, external_id, cache):
    """Row id of a referenced product, customer or order. cache["kind"] is the writing source's kind:
    rows of that kind come first, and for SAME_KIND_LOOKUP kinds only those."""
    if external_id is None:
        return None
    key = (table, external_id)
    if key not in cache:
        kind = cache.get("kind")
        only = "AND d.kind = :kind" if kind in SAME_KIND_LOOKUP else ""
        cache[key] = conn.scalar(text(f"""SELECT t.id FROM {table} t JOIN data_sources d ON d.id = t.source_id
          WHERE t.external_id=:x {only} ORDER BY (d.kind = :kind) DESC, t.synced_at DESC LIMIT 1"""),
                                 {"x": external_id, "kind": kind})
    return cache[key]


def _upsert(conn, table, org, source_id, values):
    columns = ["id", "organization_id", "source_id"] + list(values) + ["synced_at"]
    params = {"id": uuid4(), "organization_id": org, "source_id": source_id, **values}
    updates = ", ".join(f"{c}=EXCLUDED.{c}" for c in list(values) + ["synced_at"] if c != "external_id")
    conn.execute(text(f"""INSERT INTO {table}({", ".join(columns)})
      VALUES ({", ".join("CAST(:extra AS jsonb)" if c == "extra" else ":" + c for c in columns[:-1])}, now())
      ON CONFLICT (organization_id, source_id, external_id) DO UPDATE SET {updates}"""), params)


def write_row(conn, org, source_id, entity, v, cache):
    """Insert or update one canonical row; returns a skip code or None."""
    if entity == "products":
        _upsert(conn, "biz_products", org, source_id, {k: v.get(k) for k in ("external_id", "code", "name", "category", "unit", "status")}
                | {"price_minor": v.get("price"), "cost_minor": v.get("cost")})
    elif entity == "customers":
        _upsert(conn, "biz_customers", org, source_id, {k: v.get(k) for k in ("external_id", "code", "display_name", "segment", "province")}
                | {"phone_hash": v.get("phone"), "tax_hash": v.get("tax_code")})
    elif entity == "orders":
        _upsert(conn, "biz_orders", org, source_id, {"external_id": v["external_id"],
                "customer_id": _lookup(conn, "biz_customers", v.get("customer_external_id"), cache),
                "ordered_at": v["ordered_at"], "status": v.get("status"), "total_minor": v["total"],
                "discount_minor": v.get("discount") or 0, "channel": v.get("channel"),
                "extra": json.dumps({k: v[k] for k in ("campaign", "one_ref", "seller") if v.get(k)})})
    elif entity == "quotes":
        status = (v.get("status") or "").lower()
        _upsert(conn, "biz_quotes", org, source_id, {"external_id": v["external_id"],
                "customer_id": _lookup(conn, "biz_customers", v.get("customer_external_id"), cache),
                "number": v.get("number"), "quoted_at": v["quoted_at"],
                "status": status if status in QUOTE_STATUSES else None, "total_minor": v["total"],
                "one_ref": v.get("one_ref")})
    elif entity == "order_lines":
        order = _lookup(conn, "biz_orders", v["order_external_id"], cache)
        if order is None:
            return "unknown_order"
        _upsert(conn, "biz_order_lines", org, source_id, {"external_id": v["external_id"], "order_id": order,
                "product_id": _lookup(conn, "biz_products", v.get("product_external_id"), cache),
                "quantity": v["quantity"], "unit_price_minor": v["unit_price"], "line_total_minor": v["line_total"]})
    elif entity == "inventory":
        _upsert(conn, "biz_inventory", org, source_id, {"external_id": v["external_id"],
                "product_id": _lookup(conn, "biz_products", v.get("product_external_id"), cache),
                "warehouse": v.get("warehouse"), "quantity": v["quantity"], "reserved": v.get("reserved"),
                "min_level": v.get("min_level"),
                "snapshot_at": v.get("snapshot_at") or datetime.now(VN)})
    elif entity == "search_terms":
        if v["clicks"] > 2**31 - 1 or v["impressions"] > 2**31 - 1 or v["position"] > 999999:
            return "bad_number"
        _upsert(conn, "biz_search_terms", org, source_id, {"external_id": v["external_id"], "day": v["date"],
                "query": v["query"], "page": v["page"], "clicks": v["clicks"], "impressions": v["impressions"],
                "position": v["position"]})
    elif entity == "post_metrics":
        counts = [v.get(k) for k in ("reactions", "comments", "shares", "views", "clicks")]
        if any(c is not None and c > 2**31 - 1 for c in counts):
            return "bad_number"
        _upsert(conn, "biz_post_metrics", org, source_id, {"external_id": v["external_id"], "posted_at": v["posted_at"],
                "reactions": v["reactions"], "comments": v["comments"], "shares": v["shares"],
                "views": v.get("views"), "clicks": v.get("clicks")})
    elif entity == "reviews":
        if v["reviewed_at"] is None:
            return "bad_date"
        replied = v["replied"]
        _upsert(conn, "biz_reviews", org, source_id, {"external_id": v["external_id"], "reviewed_at": v["reviewed_at"],
                "rating": v["rating"], "comment": v.get("comment"), "replied": replied,
                "replied_at": v.get("replied_at") if replied else None,
                "reply_state": v.get("reply_state") if replied else None})
    elif entity == "conversations":
        if v["last_customer_at"] is None:
            return "bad_date"
        _upsert(conn, "biz_conversations", org, source_id, {k: v.get(k) for k in (
                "external_id", "customer_ref", "last_customer_at", "last_page_at", "message")})
    elif entity == "receipts":
        status, source_type = (v.get("status") or "").lower(), (v.get("source_type") or "").lower()
        _upsert(conn, "biz_receipts", org, source_id, {"external_id": v["external_id"],
                "customer_id": _lookup(conn, "biz_customers", v.get("customer_external_id"), cache),
                "number": (v.get("number") or "")[:40] or None, "received_on": v["date"], "amount_minor": v["amount"],
                "status": status if status in RECEIPT_STATUSES else None, "method": v.get("method"),
                "source_type": source_type if source_type in RECEIPT_SOURCES else None,
                "source_external_id": v.get("source_external_id"), "decided_at": v.get("decided_at")})
    elif entity == "service_tickets":
        status = (v.get("status") or "").lower()
        _upsert(conn, "biz_service_tickets", org, source_id, {"external_id": v["external_id"],
                "customer_id": _lookup(conn, "biz_customers", v.get("customer_external_id"), cache),
                "number": (v.get("number") or "")[:40] or None, "kind": v.get("kind"), "opened_at": v["opened_at"],
                "status": status if status in TICKET_STATUSES else None, "priced_at": v.get("priced_at"),
                "completed_at": v.get("completed_at"), "total_minor": v.get("total"), "vat_minor": v.get("vat_total"),
                "receivable_minor": v.get("receivable")})
    elif entity == "ink_calls":
        result = (v.get("result") or "").lower()
        _upsert(conn, "biz_ink_calls", org, source_id, {"external_id": v["external_id"],
                "customer_id": _lookup(conn, "biz_customers", v.get("customer_external_id"), cache),
                "called_at": v["called_at"], "result": result if result in INK_RESULTS else None})
    elif entity == "contracts":
        status = (v.get("status") or "").lower()
        _upsert(conn, "biz_contracts", org, source_id, {"external_id": v["external_id"],
                "customer_id": _lookup(conn, "biz_customers", v.get("customer_external_id"), cache),
                "number": (v.get("number") or "")[:40] or None,
                "status": status if status in CONTRACT_STATUSES else None, "signed_on": v.get("signed_on"),
                "apply_until": v.get("apply_until"), "valid_until": v.get("valid_until"), "stopped_at": v.get("stopped_at")})
    elif entity == "pl_months":
        if v["month"].strftime("%Y-%m") != v["external_id"]:
            return "bad_date"
        _upsert(conn, "biz_pl_months", org, source_id, {
            "external_id": v["external_id"], "month": v["month"], "revenue_minor": v["revenue"],
            "cost_minor": v.get("cost"), "gross_minor": v["gross"], "payroll_minor": v.get("payroll"),
            "expenses_minor": v.get("expenses"), "other_minor": v.get("other"),
            "before_owner_minor": v.get("before_owner"), "owner_salary_minor": v.get("owner_salary"),
            "net_minor": v["net"], "cash_net_minor": v.get("cash_net"), "as_of": v.get("as_of")})
    elif entity == "equipment":
        _upsert(conn, "biz_equipment", org, source_id, {"external_id": v["external_id"],
                "customer_id": _lookup(conn, "biz_customers", v.get("customer_external_id"), cache),
                "product_id": _lookup(conn, "biz_products", v.get("product_external_id"), cache),
                "model_name": v.get("model_name"), "warranty_until": v.get("warranty_until"),
                "support_until": v.get("support_until"), "active": v.get("active") is not False})
    elif entity == "receivables":
        _upsert(conn, "biz_receivables", org, source_id, {"external_id": v["external_id"],
                "customer_id": _lookup(conn, "biz_customers", v.get("customer_external_id"), cache),
                "amount_minor": v["amount"], "paid_minor": v.get("paid") or 0, "due_date": v.get("due_date"),
                "status": v.get("status"), **_document(v)})
    return None


def write_lines(conn, org, source_id, order_external_id, lines, cache, counts):
    """ONE-048: the lines of one KiotViet invoice or Sapo order, written with it; lines no longer on it go."""
    # This source's own order (another source of the organization may use the same invoice id).
    order = conn.scalar(text("SELECT id FROM biz_orders WHERE source_id=:s AND external_id=:x"),
                        {"s": source_id, "x": order_external_id})
    kept = []
    for line in lines if isinstance(lines, list) else []:
        try:
            values = map_row("order_lines", data_sources.KIOTVIET_LINE_MAPPING, line if isinstance(line, dict) else {})
            if values["order_external_id"] != order_external_id:
                raise ValueError("bad_value")
            _upsert(conn, "biz_order_lines", org, source_id, {"external_id": values["external_id"], "order_id": order,
                    "product_id": _lookup(conn, "biz_products", values.get("product_external_id"), cache),
                    "quantity": values["quantity"], "unit_price_minor": values["unit_price"],
                    "line_total_minor": values["line_total"]})
            kept.append(values["external_id"])
        except ValueError as exc:
            code = "line_" + (str(exc) if re.fullmatch(r"[a-z_]{1,30}", str(exc)) else "bad_value")
            counts["reasons"][code] = counts["reasons"].get(code, 0) + 1
    conn.execute(text("""DELETE FROM biz_order_lines WHERE source_id=:s AND order_id=:o AND external_id <> ALL(:kept)"""),
                 {"s": source_id, "o": order, "kept": kept})


# ---------------------------------------------------------------- purchasing (ONE-226)

PURCHASE_STATUSES = ("draft", "ordered", "partial", "received", "cancelled")


def _reason(counts, exc, prefix):
    code = prefix + (str(exc) if re.fullmatch(r"[a-z_]{1,25}", str(exc)) else "bad_value")
    counts["reasons"][code] = counts["reasons"].get(code, 0) + 1


def _supplier_name(value):
    """A supplier may be a person: e-mail addresses and phone numbers in the name are masked before storing."""
    masked, _hits = model_input._clean_text(clean_text(value, 300) or "")
    return masked.strip()[:300] or None


def _required(value):
    if value is None:
        raise ValueError("missing_required")
    return value


def write_service_lines(conn, org, source_id, ticket_external_id, lines, cache, counts):
    """The goods used on one service ticket, written with it; lines no longer on it go."""
    ticket = conn.scalar(text("SELECT id FROM biz_service_tickets WHERE source_id=:s AND external_id=:x"),
                         {"s": source_id, "x": ticket_external_id})
    kept = []
    for line in lines if isinstance(lines, list) else []:
        try:
            external_id = _required(clean_text(line.get("external_id"), 200))
            product = clean_text(line.get("product_external_id"), 200)
            _upsert(conn, "biz_service_lines", org, source_id, {"external_id": external_id, "ticket_id": ticket,
                    "product_id": _lookup(conn, "biz_products", product, cache),
                    "quantity": _required(parse_quantity(line.get("quantity")))})
            kept.append(external_id)
        except ValueError as exc:
            _reason(counts, exc, "line_")
    conn.execute(text("DELETE FROM biz_service_lines WHERE source_id=:s AND ticket_id=:t AND external_id <> ALL(:kept)"),
                 {"s": source_id, "t": ticket, "kept": kept})


def _write_purchase(conn, org, source_id, row, cache, counts):
    external_id = _required(clean_text(row.get("external_id"), 200))
    status = row.get("status")
    _upsert(conn, "biz_purchase_orders", org, source_id, {
        "external_id": external_id, "number": (clean_text(row.get("number"), 200) or "")[:40] or None,
        "supplier_ref": clean_text(row.get("supplier_ref"), 200), "supplier_name": _supplier_name(row.get("supplier_name")),
        "status": status if status in PURCHASE_STATUSES else None, "ordered_on": parse_date(row.get("ordered_on")),
        "expected_on": parse_date(row.get("expected_on")), "first_receipt_on": parse_date(row.get("first_receipt_on")),
        "source_created_at": row.get("created_at"), "total_minor": parse_minor(row.get("total"))})
    order = conn.scalar(text("SELECT id FROM biz_purchase_orders WHERE source_id=:s AND external_id=:x"),
                        {"s": source_id, "x": external_id})
    kept = []
    for line in row.get("lines") or []:
        try:
            line_id = _required(clean_text(line.get("external_id"), 200))
            product = clean_text(line.get("product_external_id"), 200)
            _upsert(conn, "biz_purchase_lines", org, source_id, {"external_id": line_id, "purchase_id": order,
                    "product_id": _lookup(conn, "biz_products", product, cache),
                    "quantity": _required(parse_quantity(line.get("quantity"))),
                    "received": parse_quantity(line.get("received")) or 0, "unit_cost_minor": parse_minor(line.get("unit_cost"))})
            kept.append(line_id)
        except ValueError as exc:
            _reason(counts, exc, "purchase_line_")
    conn.execute(text("DELETE FROM biz_purchase_lines WHERE source_id=:s AND purchase_id=:o AND external_id <> ALL(:kept)"),
                 {"s": source_id, "o": order, "kept": kept})
    return external_id


def _write_payable(conn, org, source_id, row, _cache, _counts):
    external_id = _required(clean_text(row.get("external_id"), 200))
    _upsert(conn, "biz_payables", org, source_id, {"external_id": external_id,
            "supplier_name": _supplier_name(row.get("supplier_name")),
            "remaining_minor": _required(parse_signed_minor(row.get("remaining")))})
    return external_id


def _flag(value):
    return value if isinstance(value, bool) else None


def _write_job(conn, org, source_id, row, cache, _counts):
    external_id = _required(clean_text(row.get("external_id"), 200))
    quote_no = row.get("quote_no")
    _upsert(conn, "biz_service_jobs", org, source_id, {
        "external_id": external_id, "number": (clean_text(row.get("number"), 200) or "")[:40] or None,
        "customer_id": _lookup(conn, "biz_customers", clean_text(row.get("customer_external_id"), 200), cache),
        "kind": (clean_text(row.get("kind"), 200) or "")[:40] or None, "stage": row["stage"],
        "waiting_since": row.get("waiting_since"), "due_at": row.get("due_at"), "opened_at": row.get("opened_at"),
        "quote_no": quote_no if isinstance(quote_no, int) and 0 <= quote_no < 10_000 else None,
        "quote_minor": parse_minor(row.get("quote_total")), "quote_valid_until": parse_date(row.get("quote_valid_until")),
        "quote_opened": _flag(row.get("quote_opened")), "approved": row.get("approved") is True,
        "repaired": _flag(row.get("repaired"))})
    return external_id


EXTRA = {"purchases": ("biz_purchase_orders", _write_purchase), "payables": ("biz_payables", _write_payable),
         "jobs": ("biz_service_jobs", _write_job)}


def write_extra(conn, org, source_id, extra, cache, counts):
    """The rows read with the entity. A part that could not be read keeps what ONE holds; a complete read removes the
    rows the app no longer lists, unless most of it was unusable, and is stamped in data_sources.parts_synced_at."""
    for name, rows in extra.items():
        table, write = EXTRA[name]
        if rows is None:
            counts["reasons"][f"{name}_unread"] = 1
            continue
        seen, bad = [], 0
        for row in rows:
            try:
                with conn.begin_nested():
                    seen.append(write(conn, org, source_id, row, cache, counts))
            except ValueError as exc:
                bad += 1
                _reason(counts, exc, f"{name}_")
        # No open ticket at all is a normal day; no supplier or purchase order at all is not.
        if (seen or (name == "jobs" and not rows)) and bad <= len(seen):
            conn.execute(text(f"DELETE FROM {table} WHERE source_id=:s AND external_id <> ALL(:seen)"),
                         {"s": source_id, "seen": seen})
        elif rows or conn.scalar(text(f"SELECT EXISTS (SELECT 1 FROM {table} WHERE source_id=:s)"), {"s": source_id}):
            continue  # not trusted: the rows ONE holds are still those of the read before
        conn.execute(text("""UPDATE data_sources SET parts_synced_at = parts_synced_at || jsonb_build_object(CAST(:part AS text), now())
          WHERE id=:s"""), {"s": source_id, "part": name})


# ---------------------------------------------------------------- compare mode (ONE-123)

COMPARE_SAMPLES = 10
# Per entity: biz table, the canonical fields compared, the SQL giving them for the primary rows, and the figure summed.
# Order status is compared as "cancelled or not": the database view kept the app's own codes, the API standard ones.
_CUSTOMER = "(SELECT cu.external_id FROM biz_customers cu WHERE cu.id = t.customer_id)"
COMPARE = {
    "products": ("biz_products", {"name": "t.name", "price": "t.price_minor", "cost": "t.cost_minor", "status": "t.status"}, None),
    "customers": ("biz_customers", {"display_name": "t.display_name", "phone": "t.phone_hash", "tax_code": "t.tax_hash"}, None),
    "orders": ("biz_orders", {"total": "t.total_minor", "customer_external_id": _CUSTOMER, "one_ref": "t.extra->>'one_ref'",
                              "cancelled": "(t.status = 'cancelled')"}, "total"),
    "order_lines": ("biz_order_lines", {"quantity": "t.quantity", "line_total": "t.line_total_minor",
                                        "order_external_id": "(SELECT o.external_id FROM biz_orders o WHERE o.id = t.order_id)"},
                    "line_total"),
    "inventory": ("biz_inventory", {"quantity": "t.quantity"}, "quantity"),
    "receivables": ("biz_receivables", {"amount": "t.amount_minor", "paid": "t.paid_minor",
                                        "customer_external_id": _CUSTOMER}, "owed"),
    "quotes": ("biz_quotes", {"total": "t.total_minor", "status": "t.status", "one_ref": "t.one_ref",
                              "customer_external_id": _CUSTOMER}, "total"),
    "receipts": ("biz_receipts", {"amount": "t.amount_minor", "status": "t.status"}, "amount"),
    "service_tickets": ("biz_service_tickets", {"total": "t.total_minor", "status": "t.status"}, "total"),
}


def compare_mode(source):
    return source["kind"] == "thanhduc_api" and (source.get("config") or {}).get("mode", "compare") == "compare"


def _comparable(entity, field, value):
    if isinstance(value, memoryview):
        value = bytes(value)
    if entity == "orders" and field == "cancelled":
        return bool(value)
    if isinstance(value, Decimal):
        return value.normalize()
    return value


def _figure(entity, values):
    key = COMPARE[entity][2]
    if key is None:
        return Decimal(0)
    if key == "owed":
        return Decimal((values.get("amount") or 0) - (values.get("paid") or 0))
    return Decimal(values.get(key) or 0)


def _primary(conn, source, entity):
    """{external_id: {field: value}} of this entity in the organization's primary sources (live, not in compare
    mode, not this source); None when there is no such source. Order lines come from order_lines or orders sources."""
    table, fields, _ = COMPARE[entity]
    entities = ["order_lines", "orders"] if entity == "order_lines" else [entity]
    sources = conn.execute(text("""SELECT id FROM data_sources WHERE deleted_at IS NULL AND id <> :s AND entity = ANY(:e)
      AND NOT (kind = 'thanhduc_api' AND coalesce(config->>'mode', 'compare') = 'compare')"""),
                           {"s": source["id"], "e": entities}).scalars().all()
    if not sources:
        return None
    columns = ", ".join(f"{sql} AS {name}" for name, sql in fields.items())
    rows = conn.execute(text(f"SELECT t.external_id, {columns} FROM {table} t WHERE t.source_id = ANY(:ids)"),
                        {"ids": list(sources)}).mappings().all()
    out = {}
    for r in rows:
        values = {name: r[name] for name in fields}
        if entity == "orders":
            values["cancelled"] = bool(values["cancelled"])
        out[r["external_id"]] = values
    return out


def _compare_one(conn, org, source, run_id, entity, api):
    fields = COMPARE[entity][1]
    primary = _primary(conn, source, entity)
    only_api = sorted(set(api) - set(primary or {})) if primary is not None else []
    only_primary = sorted(set(primary) - set(api)) if primary is not None else []
    mismatched, by_field = [], {}
    for external_id in sorted(set(api) & set(primary or {})):
        differs = [f for f in fields if _comparable(entity, f, api[external_id].get(f))
                   != _comparable(entity, f, primary[external_id].get(f))]
        if differs:
            mismatched.append(external_id)
            for f in differs:
                by_field[f] = by_field.get(f, 0) + 1
    api_sum = sum((_figure(entity, v) for v in api.values()), Decimal(0))
    primary_sum = sum((_figure(entity, v) for v in primary.values()), Decimal(0)) if primary is not None else None
    samples = {"only_api": only_api[:COMPARE_SAMPLES], "only_primary": only_primary[:COMPARE_SAMPLES],
               "mismatched": mismatched[:COMPARE_SAMPLES], "fields": by_field}
    conn.execute(text("""INSERT INTO source_comparisons(id, organization_id, source_id, sync_run_id, entity, api_rows,
        primary_rows, only_api, only_primary, mismatched, api_sum, primary_sum, samples)
      VALUES (:id, :org, :s, :run, :entity, :api_rows, :primary_rows, :only_api, :only_primary, :mismatched, :api_sum,
        :primary_sum, CAST(:samples AS jsonb))"""),
                 {"id": uuid4(), "org": org, "s": source["id"], "run": run_id, "entity": entity, "api_rows": len(api),
                  "primary_rows": None if primary is None else len(primary), "only_api": len(only_api),
                  "only_primary": len(only_primary), "mismatched": len(mismatched), "api_sum": api_sum,
                  "primary_sum": primary_sum, "samples": _json(samples)})


def compare(conn, org, source, run_id, rows, mapping, counts):
    """Map the read like a normal run, then record how it differs from the primary source(s) of the entity: rows only
    on one side, rows whose compared fields differ (names of fields only, never values) and the summed figure."""
    entity = source["entity"]
    api, lines = {}, {}
    for row in rows:
        try:
            values = map_row(entity, mapping, row if isinstance(row, dict) else {}, org)
            if values["external_id"] in api:
                raise ValueError("duplicate_external_id")
            api[values["external_id"]] = values
            if entity == "orders":
                for line in row.get("lines") or []:
                    try:
                        lv = map_row("order_lines", data_sources.KIOTVIET_LINE_MAPPING, line if isinstance(line, dict) else {})
                        lines[lv["external_id"]] = lv
                    except ValueError as exc:
                        code = "line_" + (str(exc) if re.fullmatch(r"[a-z_]{1,30}", str(exc)) else "bad_value")
                        counts["reasons"][code] = counts["reasons"].get(code, 0) + 1
        except ValueError as exc:
            code = str(exc) if re.fullmatch(r"[a-z_]{1,40}", str(exc)) else "bad_value"
            counts["skipped"] += 1
            counts["reasons"][code] = counts["reasons"].get(code, 0) + 1
    if entity == "orders":
        for v in api.values():
            v["cancelled"] = (v.get("status") or "") == "cancelled"
    _compare_one(conn, org, source, run_id, entity, api)
    if entity == "orders":
        _compare_one(conn, org, source, run_id, "order_lines", lines)


# ---------------------------------------------------------------- runs

def claim(engine, org, source_id, worker_id):
    """Queue a scheduled run if due, then lease the open run. Returns the run id or None."""
    with tenant_transaction(engine, TenantContext(org)) as c:
        source = c.execute(text("SELECT status, schedule_minutes FROM data_sources WHERE id=:id AND deleted_at IS NULL FOR UPDATE"),
                           {"id": source_id}).mappings().first()
        if source is None or source["status"] not in ("pending_verification", "active", "failed"):
            return None
        open_run = c.execute(text("SELECT id, status, lease_expires_at FROM sync_runs WHERE source_id=:id AND status IN ('queued','running')"),
                             {"id": source_id}).mappings().first()
        if open_run is None:
            recent = c.scalar(text("""SELECT EXISTS(SELECT 1 FROM sync_runs WHERE source_id=:id
              AND created_at > now() - make_interval(mins => :m))"""), {"id": source_id, "m": source["schedule_minutes"]})
            if source["status"] != "active" or recent:
                return None
            run_id = uuid4()
            c.execute(text("INSERT INTO sync_runs(id,organization_id,source_id,trigger) VALUES (:id,:org,:s,'schedule')"),
                      {"id": run_id, "org": org, "s": source_id})
        else:
            run_id = open_run["id"]
        claimed = c.execute(text("""UPDATE sync_runs SET status='running', lease_owner=:w, lease_expires_at=now() + :lease,
            started_at=now(), rows_received=0, rows_written=0, rows_skipped=0, skip_reasons='{}', error_code=NULL
          WHERE id=:id AND (status='queued' OR (status='running' AND lease_expires_at <= now())) RETURNING id"""),
          {"w": worker_id, "lease": LEASE, "id": run_id}).scalar()
        return claimed


def _finish(c, org, run_id, worker_id, status, error_code=None, counts=None):
    counts = counts or {}
    done = c.execute(text("""UPDATE sync_runs SET status=:status, finished_at=now(), error_code=:err, lease_expires_at=NULL,
        rows_received=:rr, rows_written=:rw, rows_skipped=:rs, skip_reasons=CAST(:reasons AS jsonb)
      WHERE id=:id AND status='running' AND lease_owner=:w RETURNING source_id"""),
      {"status": status, "err": error_code, "rr": counts.get("received", 0), "rw": counts.get("written", 0),
       "rs": counts.get("skipped", 0), "reasons": _json(counts.get("reasons", {})), "id": run_id, "w": worker_id}).scalar()
    return done


def _json(value):
    return json.dumps(value, sort_keys=True)


def fail(engine, org, run_id, worker_id, code, source_status=None):
    with tenant_transaction(engine, TenantContext(org)) as c:
        source_id = _finish(c, org, run_id, worker_id, "failed", code)
        if source_id is None:
            return
        if source_status:
            c.execute(text("UPDATE data_sources SET status=:st, updated_at=now() WHERE id=:id AND deleted_at IS NULL"),
                      {"st": source_status, "id": source_id})
        audit.record(c, org, "source.verify_failed" if code == "verify_failed" else "sync.failed", actor_type="system",
                     target_type="data_source", target_id=source_id, metadata={"sync_run_id": str(run_id), "error_code": code})


def _bind(engine, org, source_id):
    """Mark the source verified; the unique index lets only one organization hold a spreadsheet."""
    try:
        with tenant_transaction(engine, TenantContext(org)) as c:
            c.execute(text("UPDATE data_sources SET verified_at=now(), updated_at=now() WHERE id=:id AND verified_at IS NULL"),
                      {"id": source_id})
    except IntegrityError as exc:
        if getattr(exc.orig, "sqlstate", None) == "23505":
            return False
        raise
    return True


def execute(engine, org, run_id, worker_id, connectors=None, private_key=None):
    """Read, verify, map and write one claimed run. Returns the final status."""
    connectors = CONNECTORS if connectors is None else connectors
    with tenant_transaction(engine, TenantContext(org)) as c:
        source = c.execute(text(f"""SELECT {SOURCE_COLUMNS} FROM data_sources
          WHERE id=(SELECT source_id FROM sync_runs WHERE id=:run)"""), {"run": run_id}).mappings().one()
        source = dict(source)
        if source["kind"] in SELF_VERIFIED:
            stored = c.execute(text("SELECT format, content FROM source_files WHERE source_id=:id"), {"id": source["id"]}).mappings().first()
            source["file"] = dict(stored) if stored else None
    try:
        secret = None
        if source["secret_ciphertext"] is not None:
            key = private_key if private_key is not None else os.environ.get("ONE_SECRETS_PRIVATE_KEY")
            try:
                secret = secret_box.open_sealed(key, source["secret_ciphertext"], org, source["id"], source["secret_key_id"])
            except secret_box.SecretError as exc:
                raise SyncFailed("secret_error") from exc
        connector = connectors.get(source["kind"])
        if connector is None:
            raise SyncFailed("kind_disabled")
        data = connector({k: v for k, v in source.items() if k != "secret_ciphertext"}, secret)
        if not isinstance(data, SourceData):
            raise SyncFailed("connector_error")
        if source["kind"] not in SELF_VERIFIED and (
                data.verify_value is None or str(data.verify_value).strip() != source["verify_code"]):
            raise SyncFailed("verify_failed")
        if len(data.rows) > MAX_ROWS:
            raise SyncFailed("too_many_rows")
    except SyncFailed as exc:
        fail(engine, org, run_id, worker_id, exc.code,
             source_status="failed" if exc.code == "verify_failed" and source["status"] == "active" else None)
        return "failed"
    except Exception:
        log.exception("connector error for run %s", run_id)
        fail(engine, org, run_id, worker_id, "connector_error")
        return "failed"

    if source["verified_at"] is None and not _bind(engine, org, source["id"]):
        # Another organization proved control of this spreadsheet first. Same error as a wrong
        # code, so a failed verification never tells whether the sheet is used elsewhere.
        fail(engine, org, run_id, worker_id, "verify_failed")
        return "failed"

    counts = {"received": len(data.rows), "written": 0, "skipped": 0, "reasons": {}}
    with tenant_transaction(engine, TenantContext(org)) as c:
        live = c.execute(text("SELECT deleted_at FROM data_sources WHERE id=:id FOR UPDATE"), {"id": source["id"]}).scalar_one_or_none()
        owner = c.scalar(text("SELECT lease_owner FROM sync_runs WHERE id=:id AND status='running'"), {"id": run_id})
        if owner != worker_id:
            return "lost"
        if live is not None:
            _finish(c, org, run_id, worker_id, "cancelled", "source_deleted")
            return "cancelled"
        seen, cache = set(), {"kind": source["kind"]}
        mapping = effective_mapping(source)
        if compare_mode(source):
            # ONE-123: read and compare with the primary source of the entity; nothing is written to biz_*.
            compare(c, org, source, run_id, data.rows, mapping, counts)
            _finish(c, org, run_id, worker_id, "succeeded", counts=counts)
            c.execute(text("""UPDATE data_sources SET status='active',
              last_synced_at=now(), updated_at=now() WHERE id=:id"""), {"id": source["id"]})
            audit.record(c, org, "sync.compared", actor_type="system", target_type="data_source", target_id=source["id"],
                         metadata={"sync_run_id": str(run_id), "rows_received": counts["received"],
                                   "rows_skipped": counts["skipped"]})
            return "succeeded"
        for row in data.rows:
            code = None
            try:
                if isinstance(row, dict) and "_error" in row:
                    raise ValueError(row["_error"])
                values = map_row(source["entity"], mapping, row if isinstance(row, dict) else {}, org)
                if values["external_id"] in seen:
                    code = "duplicate_external_id"
                else:
                    seen.add(values["external_id"])
                    if is_marketplace(source):
                        write_marketplace_refs(c, org, source["id"], row, cache)
                    code = write_row(c, org, source["id"], source["entity"], values, cache)
                    if code is None and carries_lines(source):
                        write_lines(c, org, source["id"], values["external_id"], row.get("lines"), cache, counts)
                    if code is None and source["entity"] == "service_tickets" and "lines" in row:
                        write_service_lines(c, org, source["id"], values["external_id"], row["lines"], cache, counts)
                    if code is None and is_marketplace(source):
                        write_recipient(c, org, source["id"], values["external_id"], row.get("recipient"), counts)
                        write_fees(c, source["id"], values["external_id"], row.get("fees"), "estimate")
            except ValueError as exc:
                code = str(exc) if re.fullmatch(r"[a-z_]{1,40}", str(exc)) else "bad_value"
                # A row still present but with a bad cell keeps its previous good version.
                with contextlib.suppress(ValueError, KeyError, AttributeError):
                    raw_id = clean_text(row.get(source["mapping"]["external_id"]), TEXT_LIMITS["external_id"])
                    if raw_id:
                        seen.add(raw_id)
            if code:
                counts["skipped"] += 1
                counts["reasons"][code] = counts["reasons"].get(code, 0) + 1
            else:
                counts["written"] += 1
        write_extra(c, org, source["id"], data.extra, cache, counts)
        # Rows are removed only after a mostly valid read: an empty, wholly or largely broken file is
        # more likely a wrong file than a shop that sold everything (review ONE-035 L1).
        trusted = counts["written"] > 0 and counts["skipped"] <= counts["written"]
        if (source["kind"] in SHOP_KINDS or is_marketplace(source)) and source["entity"] == "orders":
            # ONE-048: each read covers the last 90 days of orders; older orders stay.
            # ONE-166: a marketplace export covers the dates the owner chose; orders of earlier files stay.
            removed = 0
        elif source["entity"] == "post_metrics":
            # ONE-050 PR2: each read covers the last 90 days; older posts keep their last figures.
            removed = 0
        elif source["entity"] == "reviews":
            # ONE-055: a review the reviewer deleted goes, but only after a complete read (fewer than the cap).
            removed = (remove_missing(c, "reviews", source["id"], seen)
                       if trusted and counts["received"] < google_reviews.MAX_REVIEWS else 0)
        elif source["entity"] == "conversations":
            # ONE-066: each read covers the last 7 days; a conversation goes 30 days after the customer last wrote.
            removed = c.execute(text("""DELETE FROM biz_conversations WHERE source_id=:s
              AND last_customer_at < now() - make_interval(days => :d)"""),
                                {"s": source["id"], "d": CONVERSATION_KEEP_DAYS}).rowcount
        elif source["entity"] == "pl_months":
            # ONE-205: each read covers the last PL_MONTHS months; older months stay as last read.
            removed = 0
        elif source["entity"] == "search_terms":
            # ONE-047: each read covers recent days only; older days stay until 16 months old.
            removed = c.execute(text("DELETE FROM biz_search_terms WHERE source_id=:s AND day < CURRENT_DATE - :d"),
                                {"s": source["id"], "d": SEARCH_TERMS_DAYS}).rowcount
        else:
            removed = remove_missing(c, source["entity"], source["id"], seen) if trusted else 0
        _finish(c, org, run_id, worker_id, "succeeded", counts=counts)
        c.execute(text("""UPDATE data_sources SET status='active',
          last_synced_at=now(), updated_at=now() WHERE id=:id"""), {"id": source["id"]})
        audit.record(c, org, "sync.completed", actor_type="system", target_type="data_source", target_id=source["id"],
                     metadata={"sync_run_id": str(run_id), "rows_received": counts["received"],
                               "rows_written": counts["written"], "rows_skipped": counts["skipped"], "rows_removed": removed})
    return "succeeded"


ENTITY_TABLES = {"products": "biz_products", "customers": "biz_customers", "orders": "biz_orders",
                 "order_lines": "biz_order_lines", "inventory": "biz_inventory", "receivables": "biz_receivables",
                 "search_terms": "biz_search_terms", "post_metrics": "biz_post_metrics",
                 "reviews": "biz_reviews", "conversations": "biz_conversations", "quotes": "biz_quotes",
                 "receipts": "biz_receipts", "service_tickets": "biz_service_tickets",
                 "ink_calls": "biz_ink_calls", "contracts": "biz_contracts", "equipment": "biz_equipment", "pl_months": "biz_pl_months"}
# Rows of other tables (any source) that point at a canonical row; they lose the link when it goes.
REFERENCES = {"biz_products": (("biz_order_lines", "product_id"), ("biz_inventory", "product_id"), ("biz_equipment", "product_id"),
                               ("biz_purchase_lines", "product_id"), ("biz_service_lines", "product_id")),
              "biz_customers": (("biz_orders", "customer_id"), ("biz_receivables", "customer_id"), ("biz_quotes", "customer_id"),
                                ("biz_receipts", "customer_id"), ("biz_service_tickets", "customer_id"),
                                ("biz_ink_calls", "customer_id"), ("biz_contracts", "customer_id"), ("biz_equipment", "customer_id"),
                                ("biz_service_jobs", "customer_id"))}


def remove_missing(conn, entity, source_id, seen):
    """The source is the truth: drop this source's rows whose external id was not in this read."""
    table = ENTITY_TABLES[entity]
    p = {"s": source_id, "seen": sorted(seen)}
    gone = f"SELECT id FROM {table} WHERE source_id=:s AND external_id <> ALL(:seen)"
    for child, column in REFERENCES.get(table, ()):
        conn.execute(text(f"UPDATE {child} SET {column}=NULL WHERE {column} IN ({gone})"), p)
    if table == "biz_orders":
        conn.execute(text(f"DELETE FROM biz_order_lines WHERE order_id IN ({gone})"), p)
    return conn.execute(text(f"DELETE FROM {table} WHERE source_id=:s AND external_id <> ALL(:seen)"), p).rowcount


def purge(engine, org):
    """Delete rows of sources deleted more than 30 days ago; references from other sources become NULL."""
    with tenant_transaction(engine, TenantContext(org)) as c:
        ids = c.execute(text("SELECT id FROM data_sources WHERE deleted_at < now() - interval '30 days'")).scalars().all()
        if not ids:
            return 0
        p = {"ids": list(ids)}
        for table, column, parent in (("biz_order_lines", "product_id", "biz_products"), ("biz_inventory", "product_id", "biz_products"),
                                      ("biz_orders", "customer_id", "biz_customers"), ("biz_receivables", "customer_id", "biz_customers"),
                                      ("biz_quotes", "customer_id", "biz_customers"),
                                      ("biz_receipts", "customer_id", "biz_customers"),
                                      ("biz_service_tickets", "customer_id", "biz_customers"),
                                      ("biz_ink_calls", "customer_id", "biz_customers"),
                                      ("biz_contracts", "customer_id", "biz_customers"),
                                      ("biz_equipment", "customer_id", "biz_customers"),
                                      ("biz_service_jobs", "customer_id", "biz_customers"),
                                      ("biz_equipment", "product_id", "biz_products"),
                                      ("biz_purchase_lines", "product_id", "biz_products"),
                                      ("biz_service_lines", "product_id", "biz_products")):
            c.execute(text(f"""UPDATE {table} SET {column}=NULL WHERE source_id <> ALL(:ids)
              AND {column} IN (SELECT id FROM {parent} WHERE source_id = ANY(:ids))"""), p)
        total = c.execute(text("""DELETE FROM biz_order_lines WHERE source_id = ANY(:ids)
          OR order_id IN (SELECT id FROM biz_orders WHERE source_id = ANY(:ids))"""), p).rowcount
        c.execute(text("DELETE FROM source_comparisons WHERE source_id = ANY(:ids)"), p)
        for table in ("biz_service_jobs", "biz_purchase_orders", "biz_payables", "biz_pl_months", "biz_ink_calls", "biz_contracts", "biz_equipment", "biz_receipts", "biz_service_tickets", "biz_quotes", "biz_inventory", "biz_receivables", "biz_orders", "biz_customers", "biz_products", "biz_search_terms",
                      "biz_post_metrics", "biz_reviews", "biz_conversations"):
            total += c.execute(text(f"DELETE FROM {table} WHERE source_id = ANY(:ids)"), p).rowcount
        if total:
            audit.record(c, org, "sync.purged", actor_type="system", target_type="organization", target_id=org,
                         metadata={"sources": len(ids), "rows": total})
        return total


def process_due(engine, worker_id, connectors=None, private_key=None):
    """One pass over every due source; returns {status: count}."""
    results = {}
    with engine.connect() as c:
        due = c.execute(text("SELECT organization_id, source_id FROM sync_due()")).all()
    for org, source_id in due:
        run_id = claim(engine, org, source_id, worker_id)
        if run_id is None:
            continue
        status = execute(engine, org, run_id, worker_id, connectors, private_key)
        results[status] = results.get(status, 0) + 1
    return results


def purge_due(engine):
    with engine.connect() as c:
        orgs = c.execute(text("SELECT organization_id FROM sync_purge_due()")).scalars().all()
    return sum(purge(engine, org) for org in orgs)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEV_DISPATCH_GITHUB_TOKEN"):
        if os.environ.get(name):
            log.error("refusing to start: %s must not be set in the sync service", name)
            return 2
    url = os.environ.get("SYNC_DATABASE_URL")
    if not url:
        log.error("SYNC_DATABASE_URL is not set")
        return 2
    try:
        account = sheets.load_service_account()
        log.info("google sheets: %s", f"enabled for {account['email']}" if account else "disabled (no ONE_GOOGLE_SA_KEY_B64)")
        log.info("search console: %s", "enabled (same service account)" if account else "disabled")
    except sheets.SheetsError:
        log.error("google sheets: ONE_GOOGLE_SA_KEY_B64 is not a valid service account key; those sources will fail")
    engine = create_engine(pg_source.sync_database_url(url), pool_pre_ping=True, hide_parameters=True)
    worker_id, poll = uuid4(), int(os.environ.get("SYNC_POLL_SECONDS", "30"))
    last_purge = 0.0
    while True:
        try:
            results = process_due(engine, worker_id)
            if results:
                log.info("sync pass %s", results)
            if time.monotonic() - last_purge > 3600:
                purged = purge_due(engine)
                last_purge = time.monotonic()
                if purged:
                    log.info("purged %s rows of deleted sources", purged)
        except Exception:
            log.exception("sync pass failed")
        time.sleep(poll)


if __name__ == "__main__":
    # The container runs `python sync.py`, so this module is __main__. Connectors import SourceData and
    # SyncFailed with `from sync import ...`, which would load a second copy whose classes fail the
    # isinstance/except checks above (every connector run ended as connector_error). One module only.
    sys.modules["sync"] = sys.modules[__name__]
    sys.exit(main())

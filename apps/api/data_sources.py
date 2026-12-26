"""Data source registration (ONE-034 PR1, ADR-0003 D3, D5).

A source fills one canonical entity (biz_* table) from one place at a customer's provider. Adding
a customer means adding rows here and a column mapping, never code. Secrets are sealed with the
public key (secret_box) and never read back by the API: one_app has no SELECT on the ciphertext.
"""
import os
import re
import secrets as pysecrets
from typing import Any, Literal

import facebook_insights
import facebook_messenger
import google_reviews
import gsc
import kiotviet
import marketplace_files
import pg_source
import sapo
import secret_box
import thanhduc_api
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

KINDS = ("google_sheets", "xlsx_upload", "gsc", "kiotviet", "sapo", "facebook_page", "google_business", "facebook_messenger", "postgres_ro", "thanhduc_api", "fake")
ENTITIES = ("products", "customers", "orders", "order_lines", "inventory", "receivables", "search_terms", "post_metrics", "reviews", "conversations", "quotes",
            "receipts", "service_tickets", "ink_calls", "contracts", "equipment", "pl_months")
# ONE-154: filled only by the app API source (mode primary: no older source to compare with).
# ONE-205: pl_months, the app's own monthly profit and loss (ADR-0009 chỗ 2).
APP_ONLY_ENTITIES = ("ink_calls", "contracts", "equipment", "pl_months")
# ONE-123: 30 (was 20) so a business can run its API sources next to the database sources they replace.
MAX_SOURCES_PER_ORG = 30
MANUAL_SYNCS_PER_HOUR = 6
# Canonical fields a source column may fill, per entity; required ones must be mapped.
# No email or street address field exists (ADR-0003 point 1), so they cannot be mapped. ONE-099: a customer's
# phone and tax code may be mapped only to be hashed for matching inquiries (match_keys); the numbers are dropped.
FIELDS = {
    "products": ({"external_id", "name"}, {"code", "category", "unit", "price", "cost", "status"}),
    "customers": ({"external_id", "display_name"}, {"code", "segment", "province", "phone", "tax_code"}),
    # ONE-050: "campaign" takes a note or code column; only a campaign code found in it is kept.
    # ONE-119: "one_ref" is the code of the ONE inquiry the order came from ("ONE-" + 8 hex), kept in extra.
    # ONE-120: "seller" is the code of the person who sold, as the sales software knows them (staff_profiles.seller_code).
    "orders": ({"external_id", "ordered_at", "total"}, {"customer_external_id", "status", "discount", "channel", "campaign",
                                                       "one_ref", "seller"}),
    "order_lines": ({"external_id", "order_external_id", "quantity", "unit_price", "line_total"}, {"product_external_id"}),
    "inventory": ({"external_id", "quantity"}, {"product_external_id", "warehouse", "snapshot_at", "reserved", "min_level"}),
    # ONE-152: source_type/source_external_id name the document owed, as receipts name it.
    "receivables": ({"external_id", "amount"}, {"customer_external_id", "paid", "due_date", "status", "source_type",
                                                "source_external_id"}),
    # ONE-047: filled by the Search Console connector itself (identity mapping), never by a spreadsheet.
    "search_terms": ({"external_id", "date", "query", "page", "clicks", "impressions", "position"}, set()),
    # ONE-050 PR2: filled by the Facebook Page connector itself (identity mapping), never by a spreadsheet.
    "post_metrics": ({"external_id", "posted_at", "reactions", "comments", "shares"}, {"views", "clicks"}),
    # ONE-055: filled by the Google Business Profile connector itself (identity mapping), never by a spreadsheet.
    "reviews": ({"external_id", "reviewed_at", "rating", "replied"}, {"comment", "replied_at", "reply_state"}),
    # ONE-066: filled by the Messenger connector itself (identity mapping), never by a spreadsheet.
    "conversations": ({"external_id", "customer_ref", "last_customer_at"}, {"last_page_at", "message"}),
    # ONE-119: quotes made in the business's own sales software, with the code of the ONE inquiry they answer.
    "quotes": ({"external_id", "quoted_at", "total"}, {"customer_external_id", "number", "status", "one_ref"}),
    # ONE-123: payments the business recorded against an order, a service ticket or an opening debt (Báo thu).
    "receipts": ({"external_id", "date", "amount"}, {"number", "customer_external_id", "status", "method", "source_type",
                                                     "source_external_id", "decided_at"}),
    # ONE-123: repair/service tickets that carry money (priced or owed).
    "service_tickets": ({"external_id", "opened_at"}, {"number", "customer_external_id", "kind", "status", "priced_at",
                                                       "completed_at", "total", "vat_total", "receivable"}),
    # ONE-154: ink calls staff recorded, periodic ink contracts and printers at customers (app API only).
    "ink_calls": ({"external_id", "called_at"}, {"customer_external_id", "result"}),
    "contracts": ({"external_id"}, {"number", "customer_external_id", "status", "signed_on", "apply_until", "valid_until",
                                    "stopped_at"}),
    "equipment": ({"external_id"}, {"customer_external_id", "product_external_id", "model_name", "warranty_until",
                                    "support_until", "active"}),
    # ONE-205: one month of the app's P&L (external_id "YYYY-MM"); profit lines may be negative.
    "pl_months": ({"external_id", "month", "revenue", "gross", "net"}, {"cost", "payroll", "expenses", "other",
                                                                        "before_owner", "owner_salary", "cash_net", "as_of"}),
}
# The GSC connector produces canonical names directly; the API stores this mapping for it.
GSC_MAPPING = {name: name for name in FIELDS["search_terms"][0]}
FACEBOOK_MAPPING = {name: name for name in FIELDS["post_metrics"][0] | FIELDS["post_metrics"][1]}
REVIEWS_MAPPING = {name: name for name in FIELDS["reviews"][0] | FIELDS["reviews"][1]}
MESSENGER_MAPPING = {name: name for name in FIELDS["conversations"][0] | FIELDS["conversations"][1]}
# ONE-048: the KiotViet connector also produces canonical names; these are the fields it fills.
KIOTVIET_FIELDS = {
    "products": ("external_id", "name", "code", "category", "unit", "price", "status"),
    "inventory": ("external_id", "quantity", "product_external_id", "warehouse", "snapshot_at"),
    "customers": ("external_id", "display_name", "code", "phone", "tax_code"),
    "orders": ("external_id", "ordered_at", "total", "customer_external_id", "status", "discount", "channel", "campaign"),
    "receivables": ("external_id", "amount", "customer_external_id", "status"),
}
KIOTVIET_MAPPING = {entity: {name: name for name in names} for entity, names in KIOTVIET_FIELDS.items()}
# ONE-048 PR2: Sapo (variants as products, no customer debt in its API, so no receivables).
SAPO_FIELDS = {
    "products": ("external_id", "name", "code", "category", "price"),
    "inventory": ("external_id", "quantity", "product_external_id", "warehouse", "snapshot_at"),
    "customers": ("external_id", "display_name", "phone"),
    "orders": ("external_id", "ordered_at", "total", "customer_external_id", "status", "discount", "channel", "campaign"),
}
SAPO_MAPPING = {entity: {name: name for name in names} for entity, names in SAPO_FIELDS.items()}

# ONE-067: a read-only PostgreSQL source reads view one_export.<entity> whose columns carry the canonical
# names, so its mapping is every canonical field of the entity (missing columns stay empty).
POSTGRES_MAPPING = {entity: {name: name for name in FIELDS[entity][0] | FIELDS[entity][1]} for entity in pg_source.ENTITIES}


# ONE-123: the app API source (thanhduc_api.py) fills canonical names for these fields; orders carry their lines.
THANHDUC_API_FIELDS = {
    "products": ("external_id", "name", "code", "category", "unit", "price", "cost", "status"),
    "customers": ("external_id", "display_name", "code", "segment", "phone", "tax_code"),
    "orders": ("external_id", "ordered_at", "total", "customer_external_id", "status", "discount", "channel", "campaign",
               "one_ref", "seller"),
    "inventory": ("external_id", "quantity", "product_external_id", "warehouse", "snapshot_at", "reserved", "min_level"),
    "receivables": ("external_id", "amount", "customer_external_id", "paid", "due_date", "status", "source_type",
                    "source_external_id"),
    "quotes": ("external_id", "quoted_at", "total", "customer_external_id", "number", "status", "one_ref"),
    "receipts": tuple(sorted(FIELDS["receipts"][0] | FIELDS["receipts"][1])),
    "service_tickets": tuple(sorted(FIELDS["service_tickets"][0] | FIELDS["service_tickets"][1])),
    **{entity: tuple(sorted(FIELDS[entity][0] | FIELDS[entity][1])) for entity in APP_ONLY_ENTITIES},
}
THANHDUC_API_MAPPING = {entity: {name: name for name in names} for entity, names in THANHDUC_API_FIELDS.items()}


# ONE-166: an Excel/CSV order export of Shopee or TikTok Shop (config.template); the reader fills canonical names,
# so the owner maps no column. Orders carry their lines, products and buyer (sync.py).
MARKETPLACE_MAPPING = {name: name for name in ("external_id", "ordered_at", "total", "customer_external_id", "status",
                                               "discount", "channel")}


def _without_campaign(mapping):
    """The mapping as stored before ONE-050 (no campaign field)."""
    return {k: v for k, v in mapping.items() if k != "campaign"}


# Order lines of a KiotViet invoice or Sapo order come with the order (sync writes them under the same source).
KIOTVIET_LINE_MAPPING = {name: name for name in ("external_id", "order_external_id", "quantity", "unit_price",
                                                  "line_total", "product_external_id")}
SPREADSHEET_ID = re.compile(r"^[A-Za-z0-9_-]{20,100}$")
HEADER = re.compile(r"^[^\x00-\x1f\x7f  ]{1,100}$")
# Columns of data_sources the API reads (never secret_ciphertext; one_app cannot select it anyway).
VIEW_COLUMNS = ("id, kind, entity, name, source_ref, config, mapping, schedule_minutes, status, verify_code, "
                "secret_key_id, created_at, updated_at, verified_at, last_synced_at, "
                # ONE-035: metadata of the uploaded file (never its content) and the latest run.
                "(SELECT jsonb_build_object('format', f.format, 'size_bytes', f.size_bytes, 'uploaded_at', f.uploaded_at) "
                "FROM source_files f WHERE f.source_id = data_sources.id) AS file, "
                "(SELECT jsonb_build_object('status', r.status, 'error_code', r.error_code, 'rows_received', r.rows_received, "
                "'rows_written', r.rows_written, 'rows_skipped', r.rows_skipped, 'created_at', r.created_at, "
                "'finished_at', r.finished_at) FROM sync_runs r WHERE r.source_id = data_sources.id "
                "ORDER BY r.created_at DESC, r.id DESC LIMIT 1) AS last_run")


def fake_allowed():
    return os.environ.get("ONE_ALLOW_FAKE_SOURCES") == "1"


def new_verify_code():
    """Random, unguessable code the owner places in the source to prove it belongs to this org."""
    return "ONE-" + pysecrets.token_urlsafe(24)


class SourceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal[KINDS]
    entity: Literal[ENTITIES]
    name: str = Field(min_length=1, max_length=200)
    source_ref: str | None = Field(default=None, max_length=200)
    config: dict[str, Any] = Field(default_factory=dict)
    mapping: dict[str, str] = Field(default_factory=dict)
    schedule_minutes: int = Field(default=60, strict=True, ge=15, le=1440)
    secret: str | None = Field(default=None, min_length=1, max_length=4096, repr=False)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value):
        value = " ".join(value.split())
        if not value or not HEADER.match(value):
            raise ValueError("invalid name")
        return value

    @field_validator("secret")
    @classmethod
    def check_secret(cls, value):
        return _check_secret(value)

    @model_validator(mode="after")
    def check_kind(self):
        # ONE-047: Search Console fills search terms only, and search terms come only from it (or fake).
        if self.entity in APP_ONLY_ENTITIES and self.kind not in ("thanhduc_api", "fake"):
            raise ValueError("ink_calls, contracts, equipment and pl_months come only from the app API (thanhduc_api)")
        if (self.kind == "gsc") != (self.entity == "search_terms") and self.kind != "fake":
            raise ValueError("gsc sources fill search_terms, and only gsc does")
        if self.kind == "gsc":
            prop = gsc.normalise_property(self.source_ref)
            if prop is None:
                raise ValueError("gsc needs a Search Console property (https://site/ or sc-domain:site)")
            if self.secret is not None or self.config or self.mapping not in ({}, GSC_MAPPING):
                raise ValueError("gsc uses the ONE service account and takes no secret, config or mapping")
            self.source_ref, self.mapping = prop, dict(GSC_MAPPING)
            return self
        # ONE-050 PR2: the Facebook Page read source fills post metrics only, and only it does (or fake).
        if (self.kind == "facebook_page") != (self.entity == "post_metrics") and self.kind != "fake":
            raise ValueError("facebook_page sources fill post_metrics, and only facebook_page does")
        if self.kind == "facebook_page":
            page_id = facebook_insights.check_page_id(self.config.get("page_id"))
            if page_id is None or set(self.config) != {"page_id"}:
                raise ValueError("facebook_page needs config.page_id (digits) and nothing else")
            if self.source_ref is not None or self.mapping not in ({}, FACEBOOK_MAPPING):
                raise ValueError("facebook_page takes no source_ref or mapping")
            if self.secret is None or not facebook_insights.TOKEN.fullmatch(self.secret):
                raise ValueError("facebook_page needs the Page access token as secret")
            self.config, self.mapping = {"page_id": page_id}, dict(FACEBOOK_MAPPING)
            return self
        # ONE-066: the Messenger read source fills conversations only, and only it does (or fake).
        if (self.kind == "facebook_messenger") != (self.entity == "conversations") and self.kind != "fake":
            raise ValueError("facebook_messenger sources fill conversations, and only facebook_messenger does")
        if self.kind == "facebook_messenger":
            page_id = facebook_messenger.check_page_id(self.config.get("page_id"))
            if page_id is None or set(self.config) != {"page_id"}:
                raise ValueError("facebook_messenger needs config.page_id (digits) and nothing else")
            if self.source_ref is not None or self.mapping not in ({}, MESSENGER_MAPPING):
                raise ValueError("facebook_messenger takes no source_ref or mapping")
            if self.secret is None or not facebook_messenger.TOKEN.fullmatch(self.secret):
                raise ValueError("facebook_messenger needs the Page access token as secret")
            self.config, self.mapping = {"page_id": page_id}, dict(MESSENGER_MAPPING)
            return self
        # ONE-055: the Business Profile source fills reviews only, and only it does (or fake).
        if (self.kind == "google_business") != (self.entity == "reviews") and self.kind != "fake":
            raise ValueError("google_business sources fill reviews, and only google_business does")
        if self.kind == "google_business":
            location = google_reviews.check_location(self.source_ref)
            if location is None:
                raise ValueError("google_business needs source_ref accounts/<id>/locations/<id>")
            if self.config or self.mapping not in ({}, REVIEWS_MAPPING):
                raise ValueError("google_business takes no config or mapping")
            if self.secret is None or google_reviews.parse_secret(self.secret) is None:
                raise ValueError("google_business needs the OAuth secret {client_id, client_secret, refresh_token}")
            self.source_ref, self.mapping = location, dict(REVIEWS_MAPPING)
            return self
        if self.kind == "kiotviet":
            if self.entity not in KIOTVIET_MAPPING:
                raise ValueError("kiotviet fills products, inventory, customers, orders (with lines) or receivables")
            retailer = kiotviet.check_retailer(self.config.get("retailer"))
            if retailer is None or set(self.config) != {"retailer"}:
                raise ValueError("kiotviet needs config.retailer (the shop name) and nothing else")
            if self.source_ref is not None or self.mapping not in ({}, KIOTVIET_MAPPING[self.entity], _without_campaign(KIOTVIET_MAPPING[self.entity])):
                raise ValueError("kiotviet takes no source_ref or mapping")
            if self.secret is None or not kiotviet.CREDENTIALS.fullmatch(self.secret):
                raise ValueError("kiotviet needs the secret client_id:client_secret")
            self.config, self.mapping = {"retailer": retailer}, dict(KIOTVIET_MAPPING[self.entity])
            return self
        if self.kind == "sapo":
            if self.entity not in SAPO_MAPPING:
                raise ValueError("sapo fills products, inventory, customers or orders (with lines)")
            store = sapo.check_store(self.config.get("store"))
            if store is None or set(self.config) != {"store"}:
                raise ValueError("sapo needs config.store (the store's mysapo.net name) and nothing else")
            if self.source_ref is not None or self.mapping not in ({}, SAPO_MAPPING[self.entity], _without_campaign(SAPO_MAPPING[self.entity])):
                raise ValueError("sapo takes no source_ref or mapping")
            if self.secret is None or not sapo.CREDENTIALS.fullmatch(self.secret):
                raise ValueError("sapo needs the secret api_key:api_secret")
            self.config, self.mapping = {"store": store}, dict(SAPO_MAPPING[self.entity])
            return self
        if self.kind == "postgres_ro":
            if self.entity not in POSTGRES_MAPPING:
                raise ValueError("postgres_ro fills products, customers, orders, order_lines, inventory, receivables or quotes")
            host, port = pg_source.check_host(self.config.get("host")), pg_source.check_port(self.config.get("port"))
            database = pg_source.check_database(self.config.get("database"))
            if None in (host, port, database) or set(self.config) != {"host", "port", "database"} or host in pg_source.RESERVED:
                raise ValueError("postgres_ro needs config.host, config.port and config.database and nothing else")
            if self.source_ref is not None or self.mapping not in ({}, POSTGRES_MAPPING[self.entity]):
                raise ValueError("postgres_ro takes no source_ref or mapping")
            if self.secret is None or not pg_source.CREDENTIALS.fullmatch(self.secret):
                raise ValueError("postgres_ro needs the secret role:password")
            self.config = {"host": host, "port": port, "database": database}
            self.mapping = dict(POSTGRES_MAPPING[self.entity])
            return self
        if self.kind == "thanhduc_api":
            if self.entity not in THANHDUC_API_MAPPING:
                raise ValueError("thanhduc_api fills " + ", ".join(THANHDUC_API_MAPPING))
            host, port = pg_source.check_host(self.config.get("host")), pg_source.check_port(self.config.get("port"))
            mode = thanhduc_api.check_mode(self.config.get("mode", "compare"))
            if None in (host, port, mode) or not set(self.config) <= {"host", "port", "mode"} or host in pg_source.RESERVED:
                raise ValueError("thanhduc_api needs config.host and config.port, and config.mode compare or primary")
            if self.source_ref is not None or self.mapping not in ({}, THANHDUC_API_MAPPING[self.entity]):
                raise ValueError("thanhduc_api takes no source_ref or mapping")
            if self.secret is None or not thanhduc_api.KEY.fullmatch(self.secret):
                raise ValueError("thanhduc_api needs the app key tdai_... as secret")
            if self.entity in APP_ONLY_ENTITIES and mode != "primary":
                raise ValueError("ink_calls, contracts, equipment and pl_months have no older source to compare: use mode primary")
            self.config = {"host": host, "port": port, "mode": mode}
            self.mapping = dict(THANHDUC_API_MAPPING[self.entity])
            return self
        if self.kind == "xlsx_upload" and "template" in self.config:
            if self.config.get("template") not in marketplace_files.TEMPLATES or set(self.config) != {"template"}:
                raise ValueError("config.template must be shopee_orders or tiktok_orders, and nothing else")
            if self.entity != "orders" or self.source_ref is not None or self.secret is not None \
                    or self.mapping not in ({}, MARKETPLACE_MAPPING):
                raise ValueError("a marketplace order file fills orders and takes no source_ref, secret or mapping")
            self.mapping = dict(MARKETPLACE_MAPPING)
            return self
        required, optional = FIELDS[self.entity]
        keys = set(self.mapping)
        if not required <= keys or not keys <= required | optional:
            raise ValueError("mapping must cover the required fields and only known fields")
        if not all(isinstance(v, str) and HEADER.match(v) for v in self.mapping.values()):
            raise ValueError("invalid column name in mapping")
        if self.kind == "google_sheets":
            if not self.source_ref or not SPREADSHEET_ID.match(self.source_ref):
                raise ValueError("google_sheets needs a spreadsheet id")
            if set(self.config) - {"sheet", "header_row"}:
                raise ValueError("unknown config key")
            sheet = self.config.get("sheet")
            if not isinstance(sheet, str) or not HEADER.match(sheet) or sheet == "ONE_VERIFY":
                raise ValueError("config.sheet is required")
            row = self.config.get("header_row", 1)
            if type(row) is not int or not 1 <= row <= 20:
                raise ValueError("config.header_row must be 1 to 20")
            if self.secret is not None:
                raise ValueError("google_sheets uses the ONE service account, no secret")
        elif self.kind == "xlsx_upload":
            if self.source_ref is not None or self.secret is not None or set(self.config) - {"sheet"}:
                raise ValueError("xlsx_upload takes only config.sheet")
            sheet = self.config.get("sheet")
            if sheet is not None and (not isinstance(sheet, str) or not HEADER.match(sheet)):
                raise ValueError("invalid config.sheet")
        elif self.config:
            raise ValueError("fake takes no config")
        return self


def _check_secret(value):
    if value is not None:
        try:
            secret_box.check_secret(value)
        except secret_box.SecretRejected as exc:
            raise ValueError(str(exc)) from None
    return value


class SecretSet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    secret: str = Field(min_length=1, max_length=4096, repr=False)

    @field_validator("secret")
    @classmethod
    def check_secret(cls, value):
        return _check_secret(value)


class AppKeySet(SecretSet):
    """ONE-208: one new app key for every source that reads the same app gate."""
    host: str = Field(min_length=1, max_length=253)
    port: int = Field(strict=True, ge=1, le=65535)


def view(row):
    data = dict(row)
    data["has_secret"] = data.pop("secret_key_id") is not None
    return data

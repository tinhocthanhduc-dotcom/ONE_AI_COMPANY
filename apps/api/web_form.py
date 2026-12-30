"""Requests from the business's own website become inquiries (ONE-118, DATA-CONTRACT §88).

The owner connects the site's inquiry feed once (POST /org/channels/web-form): its https address and a key the
site generated. The key is sealed with the channel public key; only the worker, which holds ONE_CHANNEL_PRIVATE_KEY,
opens it. Every PULL_EVERY seconds the worker reads the feed of each connected organization:

  GET <feed_url>?since=<ISO 8601 UTC>   Authorization: Bearer <key>   ->   {"items": [ ... ]}

(the key also goes in X-ONE-Key, for web servers that drop the Authorization header before PHP sees it).

Each item is a quote request or an order sent on the site in the last LOOKBACK (fields in ITEM_FIELDS; see the
contract). A new item (by its id) becomes an inquiry with source "website" and the time the customer sent it, so
the five-minute answering case starts at once and is given to the least loaded sales person. An item without a
valid phone number or tax code, or with a bad id or time, is skipped (counted, never stored). Free text is masked
like typed inquiries. Nothing is ever written to the site; the read goes only to the feed's host over https
(egress guard, no redirects), with the key in the header.

ONE-242 (Founder 30/12/2026, the apps work without ONE): when a department app reads the same feed and answers those
customers itself (app_inquiries.website_claimed), the inquiry is recorded without an answering case, so nobody gets
the same customer twice. If the app has not taken a request CLAIM_WAIT after ONE recorded it (app off, or its feed
switched off), the next pass opens the case here as before.
"""
import json
import logging
import os
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import app_inquiries
import audit
import egress
import httpx
import inquiries
import one_leads
import secret_box
from sqlalchemy import text

LOGGER = logging.getLogger("one.web_form")
CHANNEL = "web_form"
PULL_EVERY = 60  # seconds between two reads of each feed
LOOKBACK = timedelta(hours=48)
FUTURE_SLACK = timedelta(minutes=5)
TIMEOUT_SECONDS = 15.0
MAX_BYTES = 1_000_000
MAX_ITEMS = 200  # items read per pass; a longer feed is cut, the rest waits for the next pass
MAX_PER_HOUR = 30  # inquiries (and 5-minute cases) opened per organization per hour
MAX_URL = 300
CLAIM_WAIT = timedelta(minutes=10)
KEY = re.compile(r"[A-Za-z0-9_.~+/=-]{24,200}")
ITEM_ID = re.compile(r"[a-z0-9][a-z0-9:_-]{0,59}")
PATH = re.compile(r"(/[A-Za-z0-9._~%-]+)*/?")
KINDS = ("quote", "order")
ITEM_FIELDS = {"id", "kind", "received_at", "name", "phone", "tax_code", "product", "quantity", "area", "note",
               "campaign_code", "utm_source", "page", "order_number", "order_total"}


class ConfigError(ValueError):
    """The feed address or key is not acceptable."""


class PullFailed(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def enabled(env=None):
    env = os.environ if env is None else env
    return env.get("WEB_FORM_ENABLED", "1") == "1"


def check_feed(feed_url, key=None):
    """Normalised (feed_url, host), or ConfigError: https on 443, public host name, no credentials, query or
    fragment. With `key`, the key must look like a generated token (no spaces, 24 to 200 characters)."""
    if not isinstance(feed_url, str) or len(feed_url.strip()) > MAX_URL:
        raise ConfigError("feed_url")
    parts = urlsplit(feed_url.strip())
    host = (parts.hostname or "").lower().rstrip(".")
    try:
        port = parts.port
    except ValueError:
        raise ConfigError("feed_url") from None
    if parts.scheme != "https" or port not in (None, 443) or parts.username or parts.password or "@" in parts.netloc:
        raise ConfigError("feed_url")
    if parts.query or parts.fragment or not PATH.fullmatch(parts.path or "/"):
        raise ConfigError("feed_url")
    if not host or "." not in host or not re.fullmatch(r"[a-z0-9.-]{3,253}", host):
        raise ConfigError("feed_url")
    try:
        egress.public_ip(host)
    except ValueError:
        pass
    else:
        raise ConfigError("feed_url")  # literal IP address
    if key is not None and (not isinstance(key, str) or not KEY.fullmatch(key)):
        raise ConfigError("key")
    return f"https://{host}{parts.path or '/'}", host


def _time(value, now):
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    moment = moment.astimezone(UTC)
    if not now - LOOKBACK - FUTURE_SLACK <= moment <= now + FUTURE_SLACK:
        return None
    return moment


def _text(value, limit):
    return one_leads.clean(value, limit) if isinstance(value, str) else ""


def _money(value):
    if type(value) is int and 0 <= value < 10**13:
        return value
    return None


def item_values(item, now):
    """Cleaned values of one feed item, or (None, skip reason). Masked free text, normalised phone / tax code."""
    if not isinstance(item, dict) or not set(item) <= ITEM_FIELDS:
        return None, "bad_item"
    ident, kind = item.get("id"), item.get("kind")
    if not isinstance(ident, str) or not ITEM_ID.fullmatch(ident) or kind not in KINDS:
        return None, "bad_item"
    received = _time(item.get("received_at"), now)
    if received is None:
        return None, "bad_time"
    try:
        number = inquiries.phone(item.get("phone") if isinstance(item.get("phone"), str) else None)
    except inquiries.Invalid:
        number = None
    try:
        code = inquiries.tax_code(item.get("tax_code") if isinstance(item.get("tax_code"), str) else None)
    except inquiries.Invalid:
        code = None
    if number is None and code is None:
        return None, "no_contact"
    try:
        campaign = inquiries.campaign_code(item.get("campaign_code") if isinstance(item.get("campaign_code"), str)
                                           else None)
    except inquiries.Invalid:
        campaign = None
    name, name_hits = one_leads.mask(item.get("name") if isinstance(item.get("name"), str) else "", 200)
    product = _text(item.get("product"), 200)
    quantity = item.get("quantity") if type(item.get("quantity")) is int and 0 < item.get("quantity") < 100000 else None
    area, note = _text(item.get("area"), 100), item.get("note") if isinstance(item.get("note"), str) else ""
    order_number = _text(item.get("order_number"), 40)
    total = _money(item.get("order_total"))
    parts = []
    if kind == "order":
        parts.append(f"Đơn đặt trên web{' #' + order_number if order_number else ''}")
        if total is not None:
            parts.append(f"tổng {total:,}đ".replace(",", "."))
    else:
        parts.append("Yêu cầu báo giá trên web")
    if product:
        parts.append(f"{product}{f' × {quantity}' if quantity else ''}")
    if area:
        parts.append(f"khu vực {area}")
    if note:
        parts.append(note)
    need, need_hits = one_leads.mask(" · ".join(parts), 1000)
    page = _text(item.get("page"), 300)
    path = urlsplit(page).path if page.startswith("https://") else ""
    detail = "Đơn web" if kind == "order" else ("Landing" if campaign else "Form báo giá")
    utm = _text(item.get("utm_source"), 30)
    detail = one_leads.clean(f"{detail}{' · ' + utm if utm else ''}{' · ' + path if path and path != '/' else ''}", 100)
    return {"ext_ref": f"web:{ident}", "kind": kind, "received_at": received, "name": name or "Khách web",
            "phone": number, "tax_code": code, "campaign_code": campaign, "need": need, "source_detail": detail,
            "masked": name_hits + need_hits}, None


def read_feed(client, feed_url, key, now):
    """Items of the feed (list of dicts), or PullFailed with a code."""
    since = (now - LOOKBACK).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        with client.stream("GET", feed_url, params={"since": since},
                           headers={"Authorization": f"Bearer {key}", "X-ONE-Key": key, "Accept": "application/json"}) as r:
            if r.status_code in (401, 403):
                raise PullFailed("unauthorized")
            if r.status_code == 404:
                raise PullFailed("not_found")
            if r.status_code != 200:
                raise PullFailed("http_error")
            body = b""
            for chunk in r.iter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    raise PullFailed("too_large")
    except egress.EgressError:
        raise PullFailed("blocked_address") from None
    except httpx.HTTPError as exc:
        raise PullFailed("blocked_address" if "egress refused" in str(exc) else "connect_failed") from None
    try:
        data = json.loads(body)
    except ValueError:
        raise PullFailed("bad_response") from None
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise PullFailed("bad_response")
    if len(data["items"]) > MAX_ITEMS:
        LOGGER.info("web form feed returned %d items, reading the first %d", len(data["items"]), MAX_ITEMS)
    return data["items"][:MAX_ITEMS]


def _status(conn, org, now, *, error=None, created=0):
    conn.execute(text("""INSERT INTO web_form_status(organization_id, checked_at, ok_at, error_code, last_created,
        total_created, hour_start, hour_created)
      VALUES (:org, :now, CASE WHEN CAST(:err AS text) IS NULL THEN CAST(:now AS timestamptz) END, :err, :n, :n,
        CASE WHEN :n > 0 THEN CAST(:now AS timestamptz) END, :n)
      ON CONFLICT (organization_id) DO UPDATE SET checked_at = EXCLUDED.checked_at,
        ok_at = coalesce(EXCLUDED.ok_at, web_form_status.ok_at), error_code = EXCLUDED.error_code,
        last_created = EXCLUDED.last_created, total_created = web_form_status.total_created + EXCLUDED.last_created,
        hour_start = CASE WHEN web_form_status.hour_start > CAST(:now AS timestamptz) - interval '1 hour'
          THEN web_form_status.hour_start ELSE EXCLUDED.hour_start END,
        hour_created = CASE WHEN web_form_status.hour_start > CAST(:now AS timestamptz) - interval '1 hour'
          THEN web_form_status.hour_created + EXCLUDED.hour_created ELSE EXCLUDED.hour_created END"""),
                 {"org": org, "now": now, "err": error, "n": created})


def _room(conn, now):
    """Inquiries this organization may still open from the web in the current hour."""
    used = conn.scalar(text("""SELECT CASE WHEN hour_start > CAST(:now AS timestamptz) - interval '1 hour'
        THEN hour_created ELSE 0 END FROM web_form_status"""), {"now": now}) or 0
    return max(MAX_PER_HOUR - used, 0)


def connection(conn, org, private_key):
    """(feed_url, host, key, owner who connected it), None when not connected, PullFailed when unusable."""
    row = conn.execute(text("SELECT * FROM web_form_secret()")).mappings().first()
    if row is None:
        return None
    try:
        key = secret_box.open_sealed(private_key, row["secret_ciphertext"], org, row["connection_id"],
                                     row["secret_key_id"])
        feed_url, host = check_feed(row["config"].get("feed_url"), key)
    except (secret_box.SecretError, ConfigError, AttributeError):
        raise PullFailed("secret_unavailable") from None
    return feed_url, host, key, row["created_by"]


def record(conn, org, items, created_by, now):
    """Record the new items as inquiries, oldest first, at most the hour's room.

    Returns (created, skipped by reason); items over the hourly cap count as skipped "hourly_cap" and are read
    again on a later pass while they stay in the feed."""
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('web_form:' || :org, 0))"), {"org": str(org)})
    created, skipped = 0, {}
    ready = []
    for item in items:
        values, reason = item_values(item, now)
        if values is None:
            skipped[reason] = skipped.get(reason, 0) + 1
        else:
            ready.append(values)
    room = _room(conn, now)
    with_case = not app_inquiries.website_claimed(conn)
    for values in sorted(ready, key=lambda v: v["received_at"]):
        if conn.scalar(text("SELECT EXISTS(SELECT 1 FROM inquiries WHERE ext_ref = :ref)"), {"ref": values["ext_ref"]}):
            continue
        if created >= room:
            skipped["hourly_cap"] = skipped.get("hourly_cap", 0) + 1
            continue
        inquiry_id, _case, _at = inquiries.create(
            conn, org, created_by, name=values["name"], phone=values["phone"], tax_code=values["tax_code"],
            source="website", source_detail=values["source_detail"], need=values["need"],
            campaign_code=values["campaign_code"], received_at=values["received_at"], ext_ref=values["ext_ref"],
            with_case=with_case)
        audit.record(conn, org, "inquiry.create", actor_type="system", target_type="inquiry", target_id=inquiry_id,
                     metadata={"source": "website", "via": CHANNEL, "kind": values["kind"],
                               "has_phone": values["phone"] is not None, "has_tax_code": values["tax_code"] is not None,
                               "campaign_code": values["campaign_code"], "masked_values": values["masked"]})
        created += 1
    return created, skipped


def open_unclaimed(conn, org, created_by):
    """Open the answering case of recent website requests no app has taken after CLAIM_WAIT. Returns how many.
    A "new" inquiry never changed stage, so its stage_at is the moment ONE recorded it."""
    rows = conn.execute(text("""SELECT i.id, i.name FROM inquiries i
      WHERE i.source = 'website' AND i.ext_ref LIKE 'web:%' AND i.stage = 'new'
        AND i.stage_at BETWEEN now() - make_interval(secs => :back) AND now() - make_interval(secs => :wait)
        AND NOT EXISTS (SELECT 1 FROM app_inquiries a WHERE a.inquiry_id = i.id)
        AND NOT EXISTS (SELECT 1 FROM cases c WHERE c.process_key = :p AND c.subject_type = :s
          AND c.subject_ref = i.id::text)
      ORDER BY i.stage_at LIMIT :limit"""),
      {"back": LOOKBACK.total_seconds(), "wait": CLAIM_WAIT.total_seconds(), "p": inquiries.PROCESS_KEY,
       "s": inquiries.SUBJECT, "limit": MAX_PER_HOUR}).all()
    for inquiry_id, name in rows:
        inquiries.open_case(conn, org, inquiry_id, name, datetime.now(UTC), created_by)
    return len(rows)


def pull(engine, org, private_key, *, client_factory=None, now=None):
    """Read one organization's feed and record its new requests. Returns the number of inquiries opened."""
    from tenant import TenantContext, tenant_transaction

    now = now or datetime.now(UTC)
    with tenant_transaction(engine, TenantContext(org)) as conn:
        try:
            found = connection(conn, org, private_key)
        except PullFailed as failed:
            _status(conn, org, now, error=failed.code)
            return 0
        if found is not None:
            open_unclaimed(conn, org, found[3])  # before the read: a broken feed must not hold it back
    if found is None:
        return 0
    feed_url, host, key, created_by = found
    factory = client_factory or (lambda h: egress.guarded_client({h}, timeout=TIMEOUT_SECONDS))
    try:
        with factory(host) as client:
            items = read_feed(client, feed_url, key, now)
    except PullFailed as failed:
        with tenant_transaction(engine, TenantContext(org)) as conn:
            _status(conn, org, now, error=failed.code)
        return 0
    with tenant_transaction(engine, TenantContext(org)) as conn:
        created, skipped = record(conn, org, items, created_by, now)
        _status(conn, org, now, created=created, error="hourly_cap" if skipped.get("hourly_cap") else None)
    if skipped:
        LOGGER.info("web form items skipped for organization %s: %s", org, skipped)
    return created


def due_organizations(engine):
    with engine.connect() as conn:
        return conn.execute(text("SELECT organization_id FROM web_form_organizations()")).scalars().all()

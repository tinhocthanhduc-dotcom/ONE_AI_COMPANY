"""ONE-113: read-only inquiry feed for the business's own marketing software (DATA-CONTRACT §78, Founder 11/12/2026).

Thành Đức records every inquiry in ONE only; its marketing app ("Dịch vụ SEO", which runs campaigns with codes the
customer reads out) reads this feed every hour to credit campaigns and to attribute orders. The feed is:
- off (404) unless the operator sets INQUIRY_FEED_ORG_ID (the one organization it serves) and INQUIRY_FEED_KEY
  (32-256 printable characters) in the server environment; the key travels as "Authorization: Bearer <key>";
- read-only and narrow: id, when, source, campaign code, stage and the first order's id in the synced sales data.
  Never the name, phone, tax code, need, customer name or amount;
- limited per address, refusals audited (bounded), every successful read audited with the row count only.
ONE-114: a connected app (Cài đặt › App kết nối) with scope inquiries.read may use its own key instead; its
organization comes from the key. The environment key stays for servers set up before.
Nothing here sends anything: the other software pulls.
"""
import hmac
import logging
import os
import re
from datetime import UTC, datetime
from uuid import UUID

import audit
import connected_apps
from client_ip import client_ip
from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

router = APIRouter()
LOGGER = logging.getLogger("one.inquiry_feed")
PER_IP_MINUTE = 30
REFUSED_AUDIT_PER_MINUTE = 10
DEFAULT_LIMIT = 200
MAX_LIMIT = 500
KEY_RE = re.compile(r"[\x21-\x7e]{32,256}")
CHANGED = "GREATEST(i.received_at, i.updated_at, coalesce(i.matched_at, i.received_at))"


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _main():
    import main  # imported late: main includes this router
    return main


def config(env=None):
    """(organization id, key) when the feed is enabled, else None."""
    env = os.environ if env is None else env
    raw_org, key = env.get("INQUIRY_FEED_ORG_ID", "").strip(), env.get("INQUIRY_FEED_KEY", "")
    if not raw_org or not KEY_RE.fullmatch(key):
        return None
    try:
        return UUID(raw_org), key
    except ValueError:
        return None


def check_key(header, key):
    scheme, _, given = (header or "").partition(" ")
    if scheme.lower() != "bearer" or not given:
        return False
    return hmac.compare_digest(given.encode(), key.encode())


def parse_cursor(since, after):
    """(since, after) from the query: an aware ISO time (default: the beginning) and the last id seen."""
    if since is None or since == "":
        start = datetime(2000, 1, 1, tzinfo=UTC)
    else:
        try:
            start = datetime.fromisoformat(since)
        except ValueError:
            raise HTTPException(422, "since") from None
        if start.tzinfo is None:
            raise HTTPException(422, "since")
    if after is None or after == "":
        return start, UUID(int=0)
    try:
        return start, UUID(after)
    except ValueError:
        raise HTTPException(422, "after") from None


def read(conn, since, after, limit):
    rows = conn.execute(text(f"""SELECT i.id, i.received_at, {CHANGED} AS changed_at, i.source, i.campaign_code,
        i.stage, i.customer_was_new, o.external_id AS order_external_id, o.ordered_at AS order_at,
        ds.kind AS order_source_kind
      FROM inquiries i
      LEFT JOIN biz_orders o ON o.organization_id = i.organization_id AND o.id = i.first_order_id
      LEFT JOIN data_sources ds ON ds.organization_id = o.organization_id AND ds.id = o.source_id
      WHERE ({CHANGED}, i.id) > (:since, :after)
      ORDER BY {CHANGED}, i.id LIMIT :limit"""), {"since": since, "after": after, "limit": limit}).mappings().all()
    out = []
    for r in rows:
        first = None
        if r["order_external_id"] is not None:
            first = {"external_id": r["order_external_id"], "ordered_at": r["order_at"].isoformat(),
                     "source_kind": r["order_source_kind"], "customer_was_new": r["customer_was_new"]}
        out.append({"id": str(r["id"]), "received_at": r["received_at"].isoformat(),
                    "changed_at": r["changed_at"].isoformat(), "source": r["source"],
                    "campaign_code": r["campaign_code"], "stage": r["stage"], "first_order": first})
    return out


def _refused(org, ip, reason):
    allowed = _main().allowed
    if allowed(("inquiry-feed-refused-audit",), REFUSED_AUDIT_PER_MINUTE):
        with tenant_transaction(_main().engine(), TenantContext(org)) as c:
            audit.record(c, org, "inquiry_feed.refused", actor_type="system", metadata={"reason": reason})
    LOGGER.info("inquiry feed refused")
    raise HTTPException(401, "Unauthorized")


@router.get("/feeds/inquiries")
@access("public")
def inquiry_feed(request: Request, since: str | None = None, after: str | None = None, limit: int = DEFAULT_LIMIT):
    header = request.headers.get("authorization", "")
    app = None
    if connected_apps.KEY_RE.fullmatch(header.partition(" ")[2].strip()):
        # ONE-114: a connected app's own key (scope inquiries.read) names its organization.
        ip = client_ip(request) or "unknown"
        if not _main().allowed(("inquiry-feed-ip", ip), PER_IP_MINUTE):
            raise HTTPException(429, "Too many requests")
        with _main().engine().connect() as c:
            app = connected_apps.lookup(c, header)
        if app is None or "inquiries.read" not in app["scopes"]:
            LOGGER.info("inquiry feed refused")
            raise HTTPException(401, "Unauthorized")
        org = app["organization_id"]
    else:
        cfg = config()
        if cfg is None:
            raise HTTPException(404, "Not found")
        org, key = cfg
        ip = client_ip(request) or "unknown"
        if not _main().allowed(("inquiry-feed-ip", ip), PER_IP_MINUTE):
            raise HTTPException(429, "Too many requests")
        if not check_key(header, key):
            _refused(org, ip, "key")
    if not 1 <= limit <= MAX_LIMIT:
        raise HTTPException(422, "limit")
    start, last = parse_cursor(since, after)
    with tenant_transaction(_main().engine(), TenantContext(org)) as c:
        rows = read(c, start, last, limit)
        audit.record(c, org, "inquiry_feed.read", actor_type="system", metadata={"rows": len(rows)},
                     **({"target_type": "connected_app", "target_id": app["app_id"]} if app else {}))
        if app is not None:
            connected_apps.touch(c, app["app_id"])
    nxt = {"since": rows[-1]["changed_at"], "after": rows[-1]["id"]} if rows else None
    return {"inquiries": rows, "next": nxt, "more": len(rows) == limit}

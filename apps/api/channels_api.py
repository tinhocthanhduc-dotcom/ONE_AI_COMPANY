"""Owner-managed connections of outbound channels (ONE-046, ADR-0006 D3).

The owner enters the WordPress site, a dedicated Author/Editor user and its application password,
or (ONE-049) the Facebook Page id and a Page access token from the customer's own Meta app, or (ONE-118) the
address and key of the website's inquiry feed (read by the worker, web_form.py).
The API seals the password with ONE_CHANNEL_PUBLIC_KEY (it cannot open it) and never returns it;
only the worker, which holds ONE_CHANNEL_PRIVATE_KEY, opens it while sending an approved action.
"""
import json
from uuid import uuid4

import audit
import outbound_brevo as bulk
import outbound_facebook as fb
import outbound_wordpress as wp
import secret_box
import web_form
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

router = APIRouter(prefix="/org/channels")
KEY_ENV = "ONE_CHANNEL_PUBLIC_KEY"


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _engine():
    from main import engine  # imported late: main includes this router
    return engine()


class WordPressConnection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    site_url: str = Field(min_length=10, max_length=wp.MAX_SITE_URL)
    username: str = Field(min_length=1, max_length=wp.MAX_USERNAME)
    app_password: str = Field(min_length=16, max_length=200, repr=False)


class FacebookConnection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page_id: str = Field(min_length=5, max_length=25)
    page_name: str = Field(default="", max_length=100)
    access_token: str = Field(min_length=40, max_length=500, repr=False)


class WebFormConnection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    feed_url: str = Field(min_length=10, max_length=web_form.MAX_URL)
    key: str = Field(min_length=24, max_length=200, repr=False)


class BrevoConnection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sender_email: str = Field(min_length=3, max_length=254)
    sender_name: str = Field(min_length=1, max_length=100)
    phone: str = Field(min_length=8, max_length=20)
    address: str = Field(min_length=1, max_length=200)
    website: str = Field(default="", max_length=200)
    api_key: str = Field(min_length=28, max_length=210, repr=False)


def view(row):
    config = row["config"] if isinstance(row["config"], dict) else {}
    return {"id": str(row["id"]), "channel": row["channel"], "site_url": config.get("site_url"),
            "username": config.get("username"), "page_id": config.get("page_id"), "page_name": config.get("page_name"),
            "sender_email": config.get("sender_email"), "sender_name": config.get("sender_name"),
            "phone": config.get("phone"), "address": config.get("address"), "website": config.get("website"),
            "feed_url": config.get("feed_url"),
            "has_secret": row["secret_key_id"] is not None,
            "created_at": row["created_at"], "updated_at": row["updated_at"]}


@router.get("")
@access("admin")
def list_channels(request: Request):
    with tenant_transaction(_engine(), TenantContext(request.state.session["organization_id"])) as c:
        rows = c.execute(text("""SELECT id,channel,config,secret_key_id,created_at,updated_at FROM channel_connections
          WHERE deleted_at IS NULL ORDER BY channel""")).mappings()
        return [view(r) for r in rows]


def _retire(c, channel):
    return c.execute(text("""UPDATE channel_connections SET status='deleted',deleted_at=now(),updated_at=now(),
        secret_ciphertext=NULL,secret_key_id=NULL WHERE channel=:channel AND deleted_at IS NULL RETURNING id"""),
        {"channel": channel}).scalars().all()


def _store(request, channel, config, secret, audit_meta):
    s = request.state.session
    org, connection_id = s["organization_id"], uuid4()
    try:
        sealed, key_id = secret_box.seal(secret_box.public_key_from_env(KEY_ENV), org, connection_id, secret)
    except secret_box.SecretError:
        raise HTTPException(503, "Secret storage not configured") from None
    with tenant_transaction(_engine(), TenantContext(org)) as c:
        c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('channels:' || :org, 0))"), {"org": str(org)})
        replaced = _retire(c, channel)
        c.execute(text("""INSERT INTO channel_connections(id,organization_id,channel,config,secret_ciphertext,secret_key_id,created_by)
          VALUES (:id,:org,:channel,CAST(:config AS jsonb),:ct,:kid,:user)"""),
          {"id": connection_id, "org": org, "channel": channel, "ct": sealed, "kid": key_id, "user": s["user_id"],
           "config": json.dumps(config, ensure_ascii=False)})
        audit.record(c, org, "channel.set", actor_id=s["user_id"], target_type="channel_connection",
                     target_id=connection_id, request=request,
                     metadata={"channel": channel, "key_id": key_id, "replaced": len(replaced)} | audit_meta)
        row = c.execute(text("SELECT id,channel,config,secret_key_id,created_at,updated_at FROM channel_connections WHERE id=:id"),
                        {"id": connection_id}).mappings().one()
    return view(row)


def _delete(request, channel):
    s = request.state.session
    org = s["organization_id"]
    with tenant_transaction(_engine(), TenantContext(org)) as c:
        c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('channels:' || :org, 0))"), {"org": str(org)})
        removed = _retire(c, channel)
        if not removed:
            raise HTTPException(404, "Not found")
        audit.record(c, org, "channel.delete", actor_id=s["user_id"], target_type="channel_connection",
                     target_id=removed[0], request=request, metadata={"channel": channel})
    return {"deleted": True}


@router.post("/wordpress", status_code=201)
@access("owner")
def set_wordpress(data: WordPressConnection, request: Request):
    try:
        site_url, host, username = wp.check_site(data.site_url, data.username)
        password = data.app_password.strip()
        secret_box.check_secret(password)
    except (wp.ConfigError, secret_box.SecretRejected):
        raise HTTPException(422, "Invalid request") from None
    return _store(request, wp.CHANNEL, {"site_url": site_url, "username": username}, password, {"host": host})


@router.delete("/wordpress")
@access("owner")
def delete_wordpress(request: Request):
    return _delete(request, wp.CHANNEL)


@router.post("/web-form", status_code=201)
@access("owner")
def set_web_form(data: WebFormConnection, request: Request):
    """ONE-118: the website's inquiry feed (https address) and the key the site generated (sealed)."""
    try:
        key = data.key.strip()
        feed_url, host = web_form.check_feed(data.feed_url, key)
        secret_box.check_secret(key)
    except (web_form.ConfigError, secret_box.SecretRejected):
        raise HTTPException(422, "Invalid request") from None
    return _store(request, web_form.CHANNEL, {"feed_url": feed_url}, key, {"host": host})


@router.delete("/web-form")
@access("owner")
def delete_web_form(request: Request):
    return _delete(request, web_form.CHANNEL)


@router.get("/web-form/status")
@access("admin")
def web_form_status(request: Request):
    """ONE-118: when the feed was last read, the error code if any, how many inquiries it opened."""
    with tenant_transaction(_engine(), TenantContext(request.state.session["organization_id"])) as c:
        row = c.execute(text("""SELECT checked_at, ok_at, error_code, last_created, total_created
          FROM web_form_status""")).mappings().first()
    return dict(row) if row else {"checked_at": None, "ok_at": None, "error_code": None, "last_created": 0,
                                  "total_created": 0}


@router.post("/facebook", status_code=201)
@access("owner")
def set_facebook(data: FacebookConnection, request: Request):
    """ONE-049: the Page id and its Page access token (sealed; only the worker opens it)."""
    name = " ".join(data.page_name.split())
    try:
        page_id, token = fb.check_connection(data.page_id, data.access_token)
        if name and not fb.PAGE_NAME.fullmatch(name):
            raise fb.ConfigError("invalid page name")
    except fb.ConfigError:
        raise HTTPException(422, "Invalid request") from None
    return _store(request, fb.CHANNEL, {"page_id": page_id, "page_name": name or None}, token, {"page_id": page_id})


@router.delete("/facebook")
@access("owner")
def delete_facebook(request: Request):
    return _delete(request, fb.CHANNEL)


@router.post("/brevo", status_code=201)
@access("owner")
def set_brevo(data: BrevoConnection, request: Request):
    """ONE-053: the organization's own Brevo account (API key sealed) and the sender identity that
    Decree 91/2020 requires in every advertising e-mail."""
    try:
        config, key = bulk.check_connection(data.model_dump(exclude={"api_key"}), data.api_key)
        secret_box.check_secret(key)
    except (bulk.ConfigError, secret_box.SecretRejected):
        raise HTTPException(422, "Invalid Brevo connection") from None
    return _store(request, bulk.CHANNEL, config, key, {})


@router.delete("/brevo")
@access("owner")
def delete_brevo(request: Request):
    return _delete(request, bulk.CHANNEL)

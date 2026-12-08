"""Owner-managed connections of outbound channels (ONE-046, ADR-0006 D3).

The owner enters the WordPress site, a dedicated Author/Editor user and its application password.
The API seals the password with ONE_CHANNEL_PUBLIC_KEY (it cannot open it) and never returns it;
only the worker, which holds ONE_CHANNEL_PRIVATE_KEY, opens it while sending an approved action.
"""
import json
from uuid import uuid4

import audit
import outbound_wordpress as wp
import secret_box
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


def view(row):
    config = row["config"] if isinstance(row["config"], dict) else {}
    return {"id": str(row["id"]), "channel": row["channel"], "site_url": config.get("site_url"),
            "username": config.get("username"), "has_secret": row["secret_key_id"] is not None,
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


@router.post("/wordpress", status_code=201)
@access("owner")
def set_wordpress(data: WordPressConnection, request: Request):
    s = request.state.session
    org, connection_id = s["organization_id"], uuid4()
    try:
        site_url, host, username = wp.check_site(data.site_url, data.username)
        password = data.app_password.strip()
        secret_box.check_secret(password)
    except (wp.ConfigError, secret_box.SecretRejected):
        raise HTTPException(422, "Invalid request") from None
    try:
        sealed, key_id = secret_box.seal(secret_box.public_key_from_env(KEY_ENV), org, connection_id, password)
    except secret_box.SecretError:
        raise HTTPException(503, "Secret storage not configured") from None
    with tenant_transaction(_engine(), TenantContext(org)) as c:
        c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('channels:' || :org, 0))"), {"org": str(org)})
        replaced = _retire(c, wp.CHANNEL)
        c.execute(text("""INSERT INTO channel_connections(id,organization_id,channel,config,secret_ciphertext,secret_key_id,created_by)
          VALUES (:id,:org,:channel,CAST(:config AS jsonb),:ct,:kid,:user)"""),
          {"id": connection_id, "org": org, "channel": wp.CHANNEL, "ct": sealed, "kid": key_id, "user": s["user_id"],
           "config": json.dumps({"site_url": site_url, "username": username}, ensure_ascii=False)})
        audit.record(c, org, "channel.set", actor_id=s["user_id"], target_type="channel_connection",
                     target_id=connection_id, request=request,
                     metadata={"channel": wp.CHANNEL, "host": host, "key_id": key_id, "replaced": len(replaced)})
        row = c.execute(text("SELECT id,channel,config,secret_key_id,created_at,updated_at FROM channel_connections WHERE id=:id"),
                        {"id": connection_id}).mappings().one()
    return view(row)


@router.delete("/wordpress")
@access("owner")
def delete_wordpress(request: Request):
    s = request.state.session
    org = s["organization_id"]
    with tenant_transaction(_engine(), TenantContext(org)) as c:
        c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('channels:' || :org, 0))"), {"org": str(org)})
        removed = _retire(c, wp.CHANNEL)
        if not removed:
            raise HTTPException(404, "Not found")
        audit.record(c, org, "channel.delete", actor_id=s["user_id"], target_type="channel_connection",
                     target_id=removed[0], request=request, metadata={"channel": wp.CHANNEL})
    return {"deleted": True}

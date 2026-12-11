"""HTTP routes of connected department apps (ONE-114, DATA-CONTRACT §87).

- GET /org/apps: owner; the organization's apps (never the key or its hash) with their open Việc count.
- POST /org/apps: owner; connect an app. The answer carries the key once; ONE keeps only its hash.
- POST /org/apps/{id}/revoke: owner; final. The Việc of the app's open items are cancelled.
- POST /ext/v1/tasks/sync: no session; "Authorization: Bearer <app key>" with scope tasks.write. The app sends its
  full list of waiting items; ONE opens and closes Việc to match (connected_apps.sync). Limited per address; a
  refused key is logged, not audited (it names no organization).
"""
import logging
from typing import Annotated, Literal
from uuid import UUID

import connected_apps
import processes
from client_ip import client_ip
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

router = APIRouter()
LOGGER = logging.getLogger("one.connected_apps")
PER_IP_MINUTE = 30


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _main():
    import main  # imported late: main includes this router
    return main


def _tx(org):
    return tenant_transaction(_main().engine(), TenantContext(org))


class AppCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    department: Literal[processes.DEPARTMENTS]
    base_url: str = Field(min_length=8, max_length=200)
    scopes: list[Literal[connected_apps.SCOPES]] = Field(min_length=1, max_length=len(connected_apps.SCOPES))


class AppTask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=80)
    kind: str = Field(min_length=1, max_length=30)
    title: str = Field(min_length=1, max_length=500)
    path: str = Field(min_length=1, max_length=300)
    due_at: AwareDatetime | None = None
    owner_needed: bool = False
    department: Literal[processes.DEPARTMENTS] | None = None


class TaskSync(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[AppTask] = Field(max_length=connected_apps.MAX_ITEMS)
    # ONE-115 (review DICH-VU-SEO #184 L2): false when the app had more waiting items than it could send; ONE then
    # opens and keeps but closes nothing, so a cut-off item is never closed by mistake.
    complete: bool = True


def _app(r):
    out = dict(r)
    out["id"] = str(out["id"])
    out["department_name"] = processes.DEPARTMENT_NAMES.get(out["department"], out["department"])
    return out


@router.get("/org/apps")
@access("owner")
def list_apps(request: Request):
    with _tx(request.state.session["organization_id"]) as c:
        rows = c.execute(text("""SELECT a.id, a.name, a.department, a.base_url, a.key_hint, a.scopes, a.status,
            a.created_at, a.revoked_at, a.last_used_at,
            (SELECT count(*) FROM app_tasks t WHERE t.app_id = a.id AND t.status = 'open') AS open_tasks
          FROM connected_apps a ORDER BY (a.status = 'active') DESC, a.created_at DESC, a.id LIMIT 100""")).mappings()
        apps = [_app(r) for r in rows]
    return {"apps": apps, "scopes": list(connected_apps.SCOPES),
            "departments": [{"key": k, "name": v} for k, v in processes.DEPARTMENT_NAMES.items()]}


@router.post("/org/apps", status_code=201)
@access("owner")
def create_app(data: AppCreate, request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        try:
            app_id, key = connected_apps.connect(c, s["organization_id"], name=data.name, department=data.department,
                                                 url=data.base_url, scopes=data.scopes, user_id=s["user_id"])
        except connected_apps.Invalid as error:
            raise HTTPException(422, str(error)) from None
    return {"id": str(app_id), "key": key}


@router.post("/org/apps/{app_id}/revoke")
@access("owner")
def revoke_app(app_id: UUID, request: Request):
    s = request.state.session
    with _tx(s["organization_id"]) as c:
        if not connected_apps.revoke(c, s["organization_id"], app_id, user_id=s["user_id"]):
            raise HTTPException(404, "Not found")
    return {"id": str(app_id), "status": "revoked"}


def authenticate(request, scope, bucket):
    """The active app for the request's key with `scope`, else 401 (429 past the per-address limit)."""
    ip = client_ip(request) or "unknown"
    if not _main().allowed((bucket, ip), PER_IP_MINUTE):
        raise HTTPException(429, "Too many requests")
    with _main().engine().connect() as c:
        app = connected_apps.lookup(c, request.headers.get("authorization", ""))
    if app is None or scope not in app["scopes"]:
        LOGGER.info("connected app refused")
        raise HTTPException(401, "Unauthorized")
    return app


def _tasks_app(request: Request):
    # A dependency: the key is checked before the body is read and validated.
    return authenticate(request, "tasks.write", "app-tasks-ip")


async def _task_sync(request: Request, app: Annotated[dict, Depends(_tasks_app)]):
    """Read and validate the body only after the key passed (review #247 L2: a bad key with broken JSON is 401)."""
    try:
        return TaskSync.model_validate_json(await request.body())
    except ValidationError:
        raise HTTPException(422, "Invalid request") from None


@router.post("/ext/v1/tasks/sync")
@access("public")
def sync_tasks(app: Annotated[dict, Depends(_tasks_app)], data: Annotated[TaskSync, Depends(_task_sync)]):
    org = app["organization_id"]
    items = [i.model_dump() for i in data.items]
    with _tx(org) as c:
        try:
            counts = connected_apps.sync(c, org, app, items, complete=data.complete)
        except connected_apps.Invalid as error:
            raise HTTPException(422, str(error)) from None
    return counts

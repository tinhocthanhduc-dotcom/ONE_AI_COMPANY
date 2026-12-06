import hashlib
import json
import logging
import os
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import UTC
from functools import lru_cache
from typing import Any
from uuid import UUID, uuid4

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from starlette.routing import Match
from task_states import TRANSITIONS
from tenant import TenantContext, tenant_transaction

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
logger = logging.getLogger("one.security")
task_logger = logging.getLogger("one.tasks")
if not task_logger.handlers:
    task_logger.addHandler(logging.StreamHandler())
task_logger.setLevel(logging.INFO)
task_logger.propagate = False
hasher = PasswordHasher()
DUMMY_HASH = hasher.hash("synthetic-invalid-password")
ROLES = {"viewer": 0, "operator": 1, "admin": 2, "owner": 3}
MAX_BODY = 65536
_buckets = defaultdict(deque)
_rate_lock = threading.Lock()


@app.exception_handler(RequestValidationError)
async def invalid_request(_request, _exc):
    # Validation errors must never reflect submitted passwords or other PII.
    return JSONResponse({"detail": "Invalid request"}, status_code=422)


@lru_cache(maxsize=1)
def database_engine(url: str):
    return create_engine(url, connect_args={"connect_timeout": 3}, pool_pre_ping=True)


def engine():
    return database_engine(os.environ["DATABASE_URL"])


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def allowed(key, limit, period=60):
    now = time.monotonic()
    with _rate_lock:
        # Bound stale keys as well as per-key storage.
        for k in list(_buckets):
            q = _buckets[k]
            while q and q[0] <= now - period:
                q.popleft()
            if not q:
                del _buckets[k]
        if key not in _buckets and len(_buckets) >= 10000:
            # Evict the least recently used key instead of denying everyone new,
            # so a flood of random keys cannot lock out legitimate users.
            oldest = min(_buckets, key=lambda k: _buckets[k][-1])
            del _buckets[oldest]
        q = _buckets[key]
        if len(q) >= limit:
            return False
        q.append(now)
        return True


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).digest()


@app.middleware("http")
async def security(request: Request, call_next):
    request.state.request_id = str(uuid4())
    endpoint = None
    for route in app.router.routes:
        match, _ = route.matches(request.scope)
        if match == Match.FULL:
            endpoint = getattr(route, "endpoint", None)
            break
    required = getattr(endpoint, "required_role", None)
    if required is None:
        logger.info("authorization_denied")
        return JSONResponse({"detail": "Forbidden"}, status_code=403)
    if required != "public":
        authorization = request.headers.get("authorization", "")
        if authorization:
            scheme, _, token = authorization.partition(" ")
            if scheme.lower() != "bearer" or not token or " " in token:
                return JSONResponse({"detail": "Unauthorized"}, status_code=401)
        else:
            token = request.cookies.get("one_session", "")
        if not token or len(token) > 256:
            return JSONResponse({"detail": "Unauthorized"}, status_code=401)
        with engine().connect() as c:
            session = c.execute(text("SELECT * FROM auth_session_lookup(:hash)"), {"hash": digest(token)}).mappings().first()
        if session is None:
            return JSONResponse({"detail": "Unauthorized"}, status_code=401)
        if not allowed(("session", str(session["session_id"])), 120):
            return JSONResponse({"detail": "Too many requests"}, status_code=429)
        if not session["membership_active"] or session["role"] not in ROLES or ROLES[session["role"]] < ROLES[required]:
            logger.info("authorization_denied")
            return JSONResponse({"detail": "Forbidden"}, status_code=403)
        if session["organization_status"] == "suspended" and request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path not in ("/auth/logout", "/auth/switch-org"):
            logger.info("authorization_denied")
            return JSONResponse({"detail": "Forbidden"}, status_code=403)
        request.state.session = session
        with engine().begin() as c:
            c.execute(text("UPDATE sessions SET last_seen_at=now() WHERE id=:id"), {"id": session["session_id"]})
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.request_id
    return response


class BodyLimit:
    """Reject request bodies over MAX_BODY before they reach routing or validation."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.inner(scope, receive, send)
        declared = dict(scope.get("headers") or []).get(b"content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > MAX_BODY):
            return await JSONResponse({"detail": "Request too large"}, status_code=413)(scope, receive, send)
        messages, size = [], 0
        while True:
            message = await receive()
            messages.append(message)
            if message["type"] != "http.request":
                break
            size += len(message.get("body", b""))
            if size > MAX_BODY:
                return await JSONResponse({"detail": "Request too large"}, status_code=413)(scope, receive, send)
            if not message.get("more_body", False):
                break

        async def replay():
            if messages:
                return messages.pop(0)
            return await receive()

        return await self.inner(scope, replay, send)


class Login(BaseModel):
    email: str = Field(min_length=1, max_length=320)
    password: str = Field(min_length=1, max_length=1024)


class Switch(BaseModel):
    organization_id: UUID


class Unit(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class MembershipUpdate(BaseModel):
    role: str | None = None
    status: str | None = None


@app.get("/health")
@access("public")
def health():
    return {"status": "ok"}


@app.get("/health/ready")
@access("public")
def ready():
    try:
        with engine().connect() as connection:
            role = connection.execute(text("SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")).one()
            if role != ("one_app", False, False):
                raise ValueError("unexpected database role")
            connection.execute(text("SELECT 1"))
        return {"status": "ok"}
    except (SQLAlchemyError, KeyError, ValueError):
        return JSONResponse(status_code=503, content={"status": "unavailable"})


@app.post("/auth/login")
@access("public")
def login(data: Login, request: Request, response: Response):
    ip = request.client.host if request.client else "unknown"
    email_key = digest(data.email.strip().lower()).hex()
    if not allowed(("login-ip", ip), 30) or not allowed(("login-email", email_key), 10):
        raise HTTPException(429, "Too many requests")
    with engine().connect() as c:
        row = c.execute(text("SELECT * FROM auth_login_lookup(:email)"), {"email": data.email.strip()}).mappings().first()
    try:
        valid = hasher.verify(row["password_hash"] if row else DUMMY_HASH, data.password)
    except (VerificationError, InvalidHashError):
        valid = False
    if row is None or not valid:
        logger.info("login_failed")
        raise HTTPException(401, "Invalid credentials")
    token = secrets.token_urlsafe(32)
    duration = int(os.environ.get("SESSION_HOURS", "12"))
    if not 1 <= duration <= 168:
        raise ValueError("invalid SESSION_HOURS")
    with engine().begin() as c:
        c.execute(text("INSERT INTO sessions(id,user_id,active_organization_id,token_hash,expires_at) VALUES (:id,:user,:org,:hash,now()+(:hours * interval '1 hour'))"), {"id": uuid4(), "user": row["user_id"], "org": row["organization_id"], "hash": digest(token), "hours": duration})
    response.set_cookie("one_session", token, httponly=True, secure=True, samesite="lax", max_age=duration * 3600)
    logger.info("login_success")
    return {"status": "ok"}


@app.post("/auth/logout")
@access("viewer")
def logout(request: Request, response: Response):
    with engine().begin() as c:
        c.execute(text("UPDATE sessions SET revoked_at=now() WHERE id=:id"), {"id": request.state.session["session_id"]})
    response.delete_cookie("one_session", secure=True, httponly=True, samesite="lax")
    return {"status": "ok"}


@app.post("/auth/switch-org")
@access("viewer")
def switch_org(data: Switch, request: Request):
    s = request.state.session
    with tenant_transaction(engine(), TenantContext(data.organization_id)) as c:
        member = c.scalar(text("SELECT EXISTS (SELECT 1 FROM memberships m JOIN organizations o ON o.id=m.organization_id WHERE m.user_id=:u AND m.status='active' AND m.deleted_at IS NULL AND o.deleted_at IS NULL)"), {"u": s["user_id"]})
        if not member:
            raise HTTPException(403, "Forbidden")
        c.execute(text("UPDATE sessions SET active_organization_id=:org WHERE id=:id"), {"org": data.organization_id, "id": s["session_id"]})
    return {"status": "ok"}


@app.get("/me")
@access("viewer")
def me(request: Request):
    s = request.state.session
    return {"user_id": str(s["user_id"]), "organization_id": str(s["organization_id"]), "role": s["role"]}


@app.get("/org/business-units")
@access("viewer")
def list_units(request: Request):
    with tenant_transaction(engine(), TenantContext(request.state.session["organization_id"])) as c:
        return [dict(row) for row in c.execute(text("SELECT id, name, status FROM business_units WHERE deleted_at IS NULL ORDER BY name")).mappings()]


@app.post("/org/business-units", status_code=201)
@access("admin")
def create_unit(data: Unit, request: Request):
    org = request.state.session["organization_id"]
    unit = uuid4()
    with tenant_transaction(engine(), TenantContext(org)) as c:
        c.execute(text("INSERT INTO business_units(id, organization_id, name, status) VALUES (:id,:org,:name,'active')"), {"id": unit, "org": org, "name": data.name})
    return {"id": str(unit), "name": data.name, "status": "active"}


@app.patch("/org/memberships/{membership_id}")
@access("admin")
def update_membership(membership_id: UUID, data: MembershipUpdate, request: Request):
    if data.role not in (*ROLES, None) or data.status not in ("active", "suspended", None) or (data.role is None and data.status is None):
        raise HTTPException(422, "Invalid membership update")
    s = request.state.session
    org = s["organization_id"]
    with tenant_transaction(engine(), TenantContext(org)) as c:
        # Every application membership mutation takes the same per-tenant lock.
        c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:org, 0))"), {"org": str(org)})
        actor = c.execute(text("SELECT role, status FROM memberships WHERE user_id=:user AND deleted_at IS NULL FOR UPDATE"), {"user": s["user_id"]}).mappings().first()
        target = c.execute(text("SELECT id,user_id,role,status FROM memberships WHERE id=:id AND deleted_at IS NULL FOR UPDATE"), {"id": membership_id}).mappings().first()
        if target is None:
            raise HTTPException(404, "Not found")
        if actor is None or actor["status"] != "active" or actor["role"] not in ("admin", "owner"):
            raise HTTPException(403, "Forbidden")
        role = data.role or target["role"]
        status = data.status or target["status"]
        if actor["role"] != "owner" and (role == "owner" or target["role"] == "owner"):
            raise HTTPException(403, "Forbidden")
        if target["role"] == "owner" and target["status"] == "active" and (role != "owner" or status != "active"):
            owners = c.scalar(text("SELECT count(*) FROM memberships WHERE role='owner' AND status='active' AND deleted_at IS NULL"))
            if owners <= 1:
                raise HTTPException(409, "Last owner")
        if target["user_id"] == s["user_id"] and role != target["role"]:
            raise HTTPException(403, "Forbidden")
        c.execute(text("UPDATE memberships SET role=:role,status=:status,updated_at=now() WHERE id=:id"), {"role": role, "status": status, "id": membership_id})
    logger.info("membership_changed")
    return {"id": str(membership_id), "role": role, "status": status}


class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    input: Any
    business_unit_id: UUID | None = None
    assignee_type: str = "user"
    assignee_id: UUID | None = None
    priority: int = 0
    due_at: AwareDatetime | None = None


class TaskTransition(BaseModel):
    to: str
    expected_version: int = Field(ge=1)


def task_view(row):
    return {key: value for key, value in row.items() if key != "request_hash"}


def task_log(request, task_id, old, new):
    task_logger.info(json.dumps({"event": "task_transition", "task_id": str(task_id),
                                "from": old, "to": new,
                                "actor": str(request.state.session["user_id"]),
                                "request_id": request.state.request_id}))


@app.post("/org/tasks")
@access("operator")
def create_task(data: TaskCreate, request: Request, response: Response,
                idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128)):
    if data.assignee_type not in ("user", "agent") or (data.assignee_type == "agent" and data.assignee_id is not None):
        raise HTTPException(422, "Invalid assignee type")
    if data.due_at is not None:
        data = data.model_copy(update={"due_at": data.due_at.astimezone(UTC)})
    payload = data.model_dump(mode="json")
    try:
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        raise HTTPException(422, "Invalid input") from None
    request_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    if len(json.dumps(payload["input"], ensure_ascii=False).encode()) > 32768:
        raise HTTPException(413, "Input too large")
    s = request.state.session
    params = {**payload, "id": uuid4(), "org": s["organization_id"], "user": s["user_id"],
              "key": idempotency_key, "request_hash": request_hash, "input": json.dumps(payload["input"], ensure_ascii=False)}
    with tenant_transaction(engine(), TenantContext(s["organization_id"])) as c:
        if data.business_unit_id is not None and not c.scalar(text("SELECT EXISTS (SELECT 1 FROM business_units WHERE id=:id AND deleted_at IS NULL)"), {"id": data.business_unit_id}):
            raise HTTPException(422, "Invalid business unit")
        if data.assignee_type == "user" and data.assignee_id is not None and not c.scalar(text("SELECT EXISTS (SELECT 1 FROM memberships WHERE user_id=:id AND status='active' AND deleted_at IS NULL)"), {"id": data.assignee_id}):
            raise HTTPException(422, "Invalid assignee")
        row = c.execute(text("""INSERT INTO tasks(id,organization_id,business_unit_id,title,input,assignee_type,assignee_id,created_by,idempotency_key,request_hash,priority,due_at)
          VALUES (:id,:org,:business_unit_id,:title,CAST(:input AS jsonb),:assignee_type,:assignee_id,:user,:key,:request_hash,:priority,:due_at)
          ON CONFLICT (organization_id,idempotency_key) DO NOTHING RETURNING *"""), params).mappings().first()
        if row is None:
            row = c.execute(text("SELECT * FROM tasks WHERE organization_id=:org AND idempotency_key=:key"), params).mappings().one()
            if row["request_hash"] != request_hash:
                raise HTTPException(409, "Idempotency key conflict")
            response.status_code = 200
        else:
            response.status_code = 201
        return task_view(row)


@app.get("/org/tasks")
@access("viewer")
def list_tasks(request: Request, state: str | None = None, limit: int = 50, offset: int = 0):
    if not 1 <= limit <= 100 or offset < 0 or (state is not None and state not in TRANSITIONS):
        raise HTTPException(422, "Invalid filter")
    with tenant_transaction(engine(), TenantContext(request.state.session["organization_id"])) as c:
        return [task_view(row) for row in c.execute(text("SELECT * FROM tasks WHERE (:state IS NULL OR state=:state) ORDER BY created_at,id LIMIT :limit OFFSET :offset"), {"state": state, "limit": limit, "offset": offset}).mappings()]


@app.get("/org/tasks/{task_id}")
@access("viewer")
def get_task(task_id: UUID, request: Request):
    with tenant_transaction(engine(), TenantContext(request.state.session["organization_id"])) as c:
        row = c.execute(text("SELECT * FROM tasks WHERE id=:id"), {"id": task_id}).mappings().first()
        if row is None:
            raise HTTPException(404, "Not found")
        return task_view(row)


@app.post("/org/tasks/{task_id}/transition")
@access("operator")
def transition_task(task_id: UUID, data: TaskTransition, request: Request):
    with tenant_transaction(engine(), TenantContext(request.state.session["organization_id"])) as c:
        row = c.execute(text("SELECT * FROM tasks WHERE id=:id FOR UPDATE"), {"id": task_id}).mappings().first()
        if row is None:
            raise HTTPException(404, "Not found")
        old = row["state"]
        if row["version"] != data.expected_version or data.to not in TRANSITIONS[old] or (old == "running" and data.to == "ready"):
            raise HTTPException(409, "Invalid transition or version")
        row = c.execute(text("UPDATE tasks SET state=:state,version=version+1,updated_at=now() WHERE id=:id RETURNING *"), {"state": data.to, "id": task_id}).mappings().one()
        if old == "ready" and data.to == "running":
            c.execute(text("""INSERT INTO task_runs(id,organization_id,task_id,attempt,worker_id,status)
              SELECT :id,:org,:task,coalesce(max(attempt),0)+1,:worker,'running' FROM task_runs WHERE task_id=:task"""),
              {"id": uuid4(), "org": request.state.session["organization_id"], "task": task_id, "worker": request.state.session["user_id"]})
        if old == "running":
            c.execute(text("UPDATE task_runs SET status=:status,finished_at=now() WHERE task_id=:id AND status='running'"), {"status": "failed" if data.to in ("failed", "blocked") else "done", "id": task_id})
    task_log(request, task_id, old, data.to)
    return task_view(row)


@app.post("/org/tasks/{task_id}/claim")
@access("operator")
def claim_task(task_id: UUID, request: Request):
    s = request.state.session
    with tenant_transaction(engine(), TenantContext(s["organization_id"])) as c:
        row = c.execute(text("UPDATE tasks SET state='running',version=version+1,updated_at=now() WHERE id=:id AND state='ready' RETURNING *"), {"id": task_id}).mappings().first()
        if row is None:
            if not c.scalar(text("SELECT EXISTS(SELECT 1 FROM tasks WHERE id=:id)"), {"id": task_id}):
                raise HTTPException(404, "Not found")
            raise HTTPException(409, "Task not ready")
        c.execute(text("""INSERT INTO task_runs(id,organization_id,task_id,attempt,worker_id,status)
          SELECT :id,:org,:task,coalesce(max(attempt),0)+1,:worker,'running' FROM task_runs WHERE task_id=:task"""),
          {"id": uuid4(), "org": s["organization_id"], "task": task_id, "worker": s["user_id"]})
    task_log(request, task_id, "ready", "running")
    return task_view(row)


# Outermost: applied after all routes and the security middleware are registered.
app.add_middleware(BodyLimit)

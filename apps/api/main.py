import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import UTC, date
from functools import lru_cache
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

import action_plans
import ads_api
import agent_staff_api
import ask_api
import audit
import autonomy
import autonomy_api
import bank_feed_api
import biz_metrics
import briefs_api
import business_profile
import cases_api
import ceo_agent
import channels_api
import command_center
import connected_apps_api
import consents_api
import content_plan
import contracts_api
import cost_report
import data_sources
import dev_dispatch
import effect
import effect_week
import einvoice_api
import facebook_insights
import facebook_messenger
import file_reader
import google_reviews
import inquiries_api
import inquiry_feed
import kiotviet
import kpis
import kpis_api
import ledger
import ledger_api
import menu
import model_catalog
import money_cards
import morning
import new_customer_fee_api
import one_leads_api
import order_recipients
import outbound_api
import owner_requests
import plans
import profit_api
import prospects_api
import repairs_api
import request_plan
import restock_api
import revenue_trend
import review_asks_api
import sales_pages
import sales_push
import sapo
import scheduler
import schedules_api
import secret_box
import send_switches_api
import staff_api
import start_api
import stock_api
import support_api
import system_health
import team_board
import thanhduc_api
import weekly_board
import work_check
from approvals import (
    OUTBOUND_CHANNELS,
    ChannelHeld,
    create_approval,
    current_policy,
    is_valid,
    json_size_ok,
)
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from client_ip import client_ip
from fastapi import FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError, SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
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
# ONE-035: the only routes that take a larger body are an owner's Excel/CSV upload (ONE-231: also from the start page).
UPLOAD_PATH = re.compile(r"^/org/(data-sources/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/upload|start/file/[a-z_]{1,20})$")
_buckets = defaultdict(deque)
_rate_lock = threading.Lock()


@app.exception_handler(RequestValidationError)
async def invalid_request(_request, _exc):
    # Validation errors must never reflect submitted passwords or other PII.
    return JSONResponse({"detail": "Invalid request"}, status_code=422)


@app.exception_handler(plans.PlanLimit)
async def plan_full(_request, exc):
    # ONE-232: 402 so that the web can say it is the plan, not a wrong input.
    return JSONResponse({"detail": f"Plan limit: {exc.what}"}, status_code=402)


@app.exception_handler(ChannelHeld)
async def channel_held_by_app(_request, _exc):
    # ONE-203 (ADR-0009 D2.3): the organization's connected app posts on this channel; give it a brief instead.
    return JSONResponse({"detail": "App holds this channel"}, status_code=409)


@lru_cache(maxsize=1)
def database_engine(url: str):
    return create_engine(url, connect_args={"connect_timeout": 3}, pool_pre_ping=True, hide_parameters=True)


def engine():
    return database_engine(os.environ["DATABASE_URL"])


def auth_engine():
    """ONE-108: the login route's own connection (role one_auth), the only one that reads password hashes and issues
    sessions. None when AUTH_DATABASE_URL is not set: login then answers 503 instead of falling back to one_app."""
    url = os.environ.get("AUTH_DATABASE_URL", "")
    return database_engine(url) if url else None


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


def audit_denial(request, session, reason):
    """Record a 403 in its own transaction; any business transaction has already rolled back."""
    logger.info("authorization_denied")
    # Route template, never the raw path: path segments can carry user-supplied secrets.
    with tenant_transaction(engine(), TenantContext(session["organization_id"])) as c:
        audit.record(c, session["organization_id"], "authz.denied", actor_id=session["user_id"],
                     request=request, metadata={"method": request.method, "route": getattr(request.state, "route", None), "reason": reason})


def deny(request, session, reason):
    audit_denial(request, session, reason)
    return JSONResponse({"detail": "Forbidden"}, status_code=403)


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    # 403s raised inside endpoints (self-approval, membership rules, org switch) are audited
    # here, after the endpoint's tenant transaction has rolled back.
    session = getattr(request.state, "session", None)
    if exc.status_code == 403 and session is not None:
        audit_denial(request, session, str(exc.detail)[:100])
    return await http_exception_handler(request, exc)


@app.middleware("http")
async def security(request: Request, call_next):
    request.state.request_id = str(uuid4())
    endpoint = None
    request.state.route = None
    for route in app.router.routes:
        match, _ = route.matches(request.scope)
        if match == Match.FULL:
            endpoint = getattr(route, "endpoint", None)
            request.state.route = getattr(route, "path", None)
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
            return deny(request, session, "role")
        if session["organization_status"] == "suspended" and request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path not in ("/auth/logout", "/auth/switch-org", "/auth/password"):
            return deny(request, session, "organization_suspended")
        request.state.session = session
        # ONE-108: the session's token hash, for the functions that act as this session (staff, logout, switch).
        request.state.session_hash = digest(token)
        with engine().begin() as c:
            c.execute(text("SELECT session_touch(:hash)"), {"hash": request.state.session_hash})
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
        limit = (file_reader.MAX_FILE_BYTES if scope.get("method") == "POST" and UPLOAD_PATH.match(scope.get("path", ""))
                 else MAX_BODY)
        declared = dict(scope.get("headers") or []).get(b"content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > limit):
            return await JSONResponse({"detail": "Request too large"}, status_code=413)(scope, receive, send)
        messages, size = [], 0
        while True:
            message = await receive()
            messages.append(message)
            if message["type"] != "http.request":
                break
            size += len(message.get("body", b""))
            if size > limit:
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
    ip = client_ip(request) or "unknown"
    email_key = digest(data.email.strip().lower()).hex()
    if not allowed(("login-ip", ip), 30) or not allowed(("login-email", email_key), 10):
        raise HTTPException(429, "Too many requests")
    auth = auth_engine()
    if auth is None:
        logger.error("login_not_configured")
        raise HTTPException(503, "Login unavailable")
    with auth.connect() as c:
        row = c.execute(text("SELECT * FROM auth_login_lookup(:email)"), {"email": data.email.strip()}).mappings().first()
    try:
        valid = hasher.verify(row["password_hash"] if row else DUMMY_HASH, data.password)
    except (VerificationError, InvalidHashError):
        valid = False
    if row is None or not valid:
        logger.info("login_failed")
        if row is not None:
            with tenant_transaction(engine(), TenantContext(row["organization_id"])) as c:
                audit.record(c, row["organization_id"], "auth.login_failed", actor_id=row["user_id"],
                             target_type="user", target_id=row["user_id"], request=request)
        raise HTTPException(401, "Invalid credentials")
    token = secrets.token_urlsafe(32)
    duration = int(os.environ.get("SESSION_HOURS", "12"))
    if not 1 <= duration <= 168:
        raise ValueError("invalid SESSION_HOURS")
    with auth.begin() as c:
        c.execute(text("SELECT session_issue(:hash, :user, :org, :hours)"),
                  {"user": row["user_id"], "org": row["organization_id"], "hash": digest(token), "hours": duration})
    with tenant_transaction(engine(), TenantContext(row["organization_id"])) as c:
        audit.record(c, row["organization_id"], "auth.login", actor_id=row["user_id"],
                     target_type="user", target_id=row["user_id"], request=request)
    response.set_cookie("one_session", token, httponly=True, secure=True, samesite="lax", max_age=duration * 3600)
    logger.info("login_success")
    return {"status": "ok"}


@app.post("/auth/logout")
@access("viewer")
def logout(request: Request, response: Response):
    s = request.state.session
    with tenant_transaction(engine(), TenantContext(s["organization_id"])) as c:
        c.execute(text("SELECT session_revoke(:hash)"), {"hash": request.state.session_hash})
        audit.record(c, s["organization_id"], "auth.logout", actor_id=s["user_id"], request=request)
    response.delete_cookie("one_session", secure=True, httponly=True, samesite="lax")
    return {"status": "ok"}


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str = Field(min_length=1, max_length=1024)
    new_password: str = Field(min_length=12, max_length=1024)


@app.post("/auth/password")
@access("viewer")
def change_password(data: PasswordChange, request: Request):
    """ONE-175 (ADR-0008 PR 3d): the signed-in person changes their own password. Hashes are read and written through
    one_auth only (auth_password_lookup / auth_password_change, migration 100); every other session of the person ends,
    this one stays. Allowed in a suspended organization too (the person may belong elsewhere)."""
    s = request.state.session
    if not allowed(("password-change", str(s["user_id"])), 5, 3600):
        raise HTTPException(429, "Too many requests")
    if data.new_password == data.current_password:
        raise HTTPException(422, "Invalid request")
    auth = auth_engine()
    if auth is None:
        logger.error("login_not_configured")
        raise HTTPException(503, "Password change unavailable")
    with auth.connect() as c:
        row = c.execute(text("SELECT * FROM auth_password_lookup(:hash)"), {"hash": request.state.session_hash}).mappings().first()
    try:
        valid = row is not None and hasher.verify(row["password_hash"], data.current_password)
    except (VerificationError, InvalidHashError):
        valid = False
    if not valid:
        logger.info("password_change_failed")
        with tenant_transaction(engine(), TenantContext(s["organization_id"])) as c:
            audit.record(c, s["organization_id"], "auth.password_change_failed", actor_id=s["user_id"],
                         target_type="user", target_id=s["user_id"], request=request)
        raise HTTPException(400, "Wrong password")
    try:
        with auth.begin() as c:
            c.execute(text("SELECT auth_password_change(:hash, :old, :new)"),
                      {"hash": request.state.session_hash, "old": row["password_hash"], "new": hasher.hash(data.new_password)})
    except DBAPIError as exc:
        if "password:changed" in str(exc.orig):
            raise HTTPException(409, "Conflict") from None
        raise
    logger.info("password_changed")
    return {"status": "ok"}


@app.post("/auth/switch-org")
@access("viewer")
def switch_org(data: Switch, request: Request):
    s = request.state.session
    with tenant_transaction(engine(), TenantContext(data.organization_id)) as c:
        member = c.scalar(text("SELECT EXISTS (SELECT 1 FROM memberships m JOIN organizations o ON o.id=m.organization_id WHERE m.user_id=:u AND m.status='active' AND m.deleted_at IS NULL AND o.deleted_at IS NULL)"), {"u": s["user_id"]})
        if not member:
            raise HTTPException(403, "Forbidden")
        if not c.scalar(text("SELECT session_switch_org(:hash, :org)"), {"hash": request.state.session_hash, "org": data.organization_id}):
            raise HTTPException(403, "Forbidden")
        audit.record(c, data.organization_id, "auth.switch_org", actor_id=s["user_id"], request=request,
                     metadata={"from_organization_id": str(s["organization_id"])})
    return {"status": "ok"}


@app.get("/me")
@access("viewer")
def me(request: Request):
    s = request.state.session
    # ledger: this organization is ONE itself (ONE-038), so the web shows the ledger menu.
    # sales_model (ONE-166): "marketplace" when the business sells only on Shopee / TikTok Shop (the web hides pages).
    with tenant_transaction(engine(), TenantContext(s["organization_id"])) as c:
        model = business_profile.sales_model(c)
        # unused (ONE-230): pages with nothing on them yet; the web folds them away.
        unused = menu.unused(c) if s["role"] in ("owner", "admin") else []
        not_in_plan = plans.hidden(c)  # ONE-232: pages of channels the plan does not include
    return {"user_id": str(s["user_id"]), "organization_id": str(s["organization_id"]), "role": s["role"],
            "ledger": s["organization_id"] == ledger.house_org_id(), "sales_model": model, "unused": unused,
            "not_in_plan": not_in_plan}


@app.get("/org/plan")
@access("admin")
def get_plan(request: Request):
    """The organization's plan with what is used of it; {"plan": null} when nothing limits it (ONE-232)."""
    with tenant_transaction(engine(), TenantContext(request.state.session["organization_id"])) as c:
        return {"plan": plans.view(c)}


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
        audit.record(c, org, "business_unit.create", actor_id=request.state.session["user_id"],
                     target_type="business_unit", target_id=unit, request=request)
    return {"id": str(unit), "name": data.name, "status": "active"}


AGENT_ROLES = ("research", "ceo", "finance", "auditor", "sales", "marketing", "operations", "strategy", "product", "engineering", "customer_care")
MAX_AGENTS_PER_ORG = 50


class AgentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role_key: Literal[AGENT_ROLES]


class AgentStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["active", "suspended"]


class AgentModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_key: Literal[model_catalog.MODEL_KEYS]


def agent_view(row):
    return {"id": str(row["id"]), "role_key": row["role_key"], "status": row["status"],
            "model_key": row["model_key"],
            "business_unit_id": str(row["business_unit_id"]) if row["business_unit_id"] else None,
            "created_at": row["created_at"].isoformat()}


@app.get("/org/agents")
@access("viewer")
def list_agents(request: Request, limit: int = 200, offset: int = 0):
    if not 1 <= limit <= 200 or not 0 <= offset <= 100000:
        raise HTTPException(422, "Invalid filter")
    with tenant_transaction(engine(), TenantContext(request.state.session["organization_id"])) as c:
        return [agent_view(r) for r in c.execute(text("SELECT * FROM agents ORDER BY created_at,id LIMIT :limit OFFSET :offset"),
                                                 {"limit": limit, "offset": offset}).mappings()]


@app.post("/org/agents", status_code=201)
@access("admin")
def create_agent(data: AgentCreate, request: Request):
    s = request.state.session
    with tenant_transaction(engine(), TenantContext(s["organization_id"])) as c:
        # Serialize creations per tenant so concurrent requests cannot pass the cap together.
        c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('agents:' || :org, 0))"), {"org": str(s["organization_id"])})
        if c.scalar(text("SELECT count(*) FROM agents")) >= MAX_AGENTS_PER_ORG:
            raise HTTPException(409, "Agent limit reached")
        row = c.execute(text("INSERT INTO agents(id,organization_id,role_key,status) VALUES (:id,:org,:role,'active') RETURNING *"),
                        {"id": uuid4(), "org": s["organization_id"], "role": data.role_key}).mappings().one()
        plans.check(c, "agents")
        audit.record(c, s["organization_id"], "agent.create", actor_id=s["user_id"], target_type="agent",
                     target_id=row["id"], request=request, metadata={"role_key": data.role_key})
    return agent_view(row)


@app.post("/org/agents/{agent_id}/status")
@access("admin")
def set_agent_status(agent_id: UUID, data: AgentStatus, request: Request):
    s = request.state.session
    with tenant_transaction(engine(), TenantContext(s["organization_id"])) as c:
        row = c.execute(text("SELECT * FROM agents WHERE id=:id FOR UPDATE"), {"id": agent_id}).mappings().first()
        if row is None:
            raise HTTPException(404, "Not found")
        if row["status"] != data.status:
            row = c.execute(text("UPDATE agents SET status=:status WHERE id=:id RETURNING *"),
                            {"status": data.status, "id": agent_id}).mappings().one()
            if data.status == "active":
                plans.check(c, "agents")
            audit.record(c, s["organization_id"], "agent.status", actor_id=s["user_id"], target_type="agent",
                         target_id=agent_id, request=request, metadata={"status": data.status})
    return agent_view(row)


@app.get("/org/model-catalog")
@access("viewer")
def model_catalog_list(request: Request):
    # Prices only; whether real models are switched on is worker configuration and is not exposed.
    return model_catalog.public_catalog()


@app.post("/org/agents/{agent_id}/model")
@access("owner")
def set_agent_model(agent_id: UUID, data: AgentModel, request: Request):
    # Owner only: choosing a real model spends money once the worker has keys and a budget.
    s = request.state.session
    with tenant_transaction(engine(), TenantContext(s["organization_id"])) as c:
        row = c.execute(text("SELECT * FROM agents WHERE id=:id FOR UPDATE"), {"id": agent_id}).mappings().first()
        if row is None:
            raise HTTPException(404, "Not found")
        if row["model_key"] != data.model_key:
            previous = row["model_key"]
            row = c.execute(text("UPDATE agents SET model_key=:key WHERE id=:id RETURNING *"),
                            {"key": data.model_key, "id": agent_id}).mappings().one()
            audit.record(c, s["organization_id"], "agent.model", actor_id=s["user_id"], target_type="agent",
                         target_id=agent_id, request=request, metadata={"from": previous, "to": data.model_key})
    return agent_view(row)


@app.patch("/org/memberships/{membership_id}")
@access("admin")
def update_membership(membership_id: UUID, data: MembershipUpdate, request: Request):
    if data.role not in (*ROLES, None) or data.status not in ("active", "suspended", None) or (data.role is None and data.status is None):
        raise HTTPException(422, "Invalid membership update")
    s = request.state.session
    org = s["organization_id"]
    with tenant_transaction(engine(), TenantContext(org)) as c:
        # ONE-108 (review #351 M1): one_app cannot write memberships; the function checks the caller's session and the
        # rules (admin/owner only, only an owner touches owners, never one's own role, never the last owner).
        try:
            with c.begin_nested():
                row = c.execute(text("SELECT * FROM membership_update(:actor, :id, :role, :status)"),
                                {"actor": request.state.session_hash, "id": membership_id, "role": data.role,
                                 "status": data.status}).mappings().one()
        except DBAPIError as exc:
            reason = next((r for r in ("not_found", "forbidden", "last_owner", "invalid")
                           if f"membership:{r}" in str(getattr(exc, "orig", exc))), None)
            if reason is None:
                raise
            raise HTTPException({"not_found": 404, "forbidden": 403, "last_owner": 409, "invalid": 422}[reason],
                                {"not_found": "Not found", "forbidden": "Forbidden", "last_owner": "Last owner",
                                 "invalid": "Invalid membership update"}[reason]) from None
        role, status = row["new_role"], row["new_status"]
        if status == "active" and row["old_status"] != "active":
            plans.check(c, "users")
        audit.record(c, org, "membership.update", actor_id=s["user_id"], target_type="membership",
                     target_id=membership_id, request=request,
                     metadata={"role": [row["old_role"], role], "status": [row["old_status"], status]})
    logger.info("membership_changed")
    return {"id": str(membership_id), "role": role, "status": status}


class TaskCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=500)
    input: Any
    business_unit_id: UUID | None = None
    assignee_type: str = "user"
    assignee_id: UUID | None = None
    agent_id: UUID | None = None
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


# Sales reads customer names (level R) and its drafts name customers; Operations shows cost prices and stock
# value; Strategy and Product read sales, margin and the books, Engineering the audit log and cost (ONE-041):
# admin+ like cost and control data. Marketing reads no customer or cost data; it uses best-selling product
# names only for an admin+ creator (ONE-041), and such reports are admin+ too.
# Customer Care (ONE-054) reads customer messages: admin+.
ADMIN_ONLY_AGENT_ROLES = frozenset({"finance", "auditor", "sales", "operations", "strategy", "product", "engineering",
                                    "customer_care"})
# ONE-083: the CEO's summary of the daily brief is read from the brief (sales, debt, case figures): admin+ like /org/briefs.
ADMIN_ONLY_REPORT_KINDS = ("finance", "audit", "sales", "operations", "strategy", "product", "engineering", "customer_care",
                           "ceo_brief", "request_plan", "work_check")


@app.post("/org/tasks")
@access("operator")
def create_task(data: TaskCreate, request: Request, response: Response,
                idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128)):
    # ONE-039: keys of scheduled tasks are the scheduler's alone, so no one can take a schedule's slot ahead of it.
    # ONE-211: keys of agent work and its checks belong to agent_work.py.
    # ONE-189: keys of request plan tasks are the request API's alone (the run checks the key).
    if idempotency_key.startswith((scheduler.KEY_PREFIX, request_plan.KEY_PREFIX, work_check.KEY_PREFIX)):
        raise HTTPException(422, "Invalid idempotency key")
    if (data.assignee_type not in ("user", "agent") or (data.assignee_type == "agent" and data.assignee_id is not None)
        or (data.assignee_type == "agent") != (data.agent_id is not None)):
        raise HTTPException(422, "Invalid assignee type")
    if data.due_at is not None:
        data = data.model_copy(update={"due_at": data.due_at.astimezone(UTC)})
    payload = data.model_dump(mode="json")
    # Preserve idempotency hashes for pre-008 requests without an agent.
    if payload["agent_id"] is None:
        payload.pop("agent_id")
    try:
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        raise HTTPException(422, "Invalid input") from None
    request_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    if len(json.dumps(payload["input"], ensure_ascii=False).encode()) > 32768:
        raise HTTPException(413, "Input too large")
    s = request.state.session
    params = {**payload, "agent_id": payload.get("agent_id"), "id": uuid4(), "org": s["organization_id"], "user": s["user_id"],
              "key": idempotency_key, "request_hash": request_hash, "input": json.dumps(payload["input"], ensure_ascii=False)}
    with tenant_transaction(engine(), TenantContext(s["organization_id"])) as c:
        if data.business_unit_id is not None and not c.scalar(text("SELECT EXISTS (SELECT 1 FROM business_units WHERE id=:id AND deleted_at IS NULL)"), {"id": data.business_unit_id}):
            raise HTTPException(422, "Invalid business unit")
        if data.agent_id is not None:
            agent_role = c.scalar(text("SELECT role_key FROM agents WHERE id=:id AND status='active'"), {"id": data.agent_id})
            if agent_role is None:
                raise HTTPException(422, "Invalid agent")
            # Finance and Auditor read cost and control data, Sales reads customer names: admin+ only (§17–19).
            if agent_role in ADMIN_ONLY_AGENT_ROLES and ROLES[s["role"]] < ROLES["admin"]:
                raise HTTPException(403, "Forbidden")
            # ONE-083: a CEO brief summary reads the daily brief, which is admin+ (/org/briefs).
            if agent_role == "ceo" and "brief" in payload["input"] and ROLES[s["role"]] < ROLES["admin"]:
                raise HTTPException(403, "Forbidden")
            # ONE-189: a request plan task is made by /org/requests only.
            if agent_role == "ceo" and "request_id" in payload["input"]:
                raise HTTPException(422, "Invalid input")
        if data.assignee_type == "user" and data.assignee_id is not None and not c.scalar(text("SELECT EXISTS (SELECT 1 FROM memberships WHERE user_id=:id AND status='active' AND deleted_at IS NULL)"), {"id": data.assignee_id}):
            raise HTTPException(422, "Invalid assignee")
        row = c.execute(text("""INSERT INTO tasks(id,organization_id,business_unit_id,title,input,assignee_type,assignee_id,agent_id,created_by,idempotency_key,request_hash,priority,due_at)
          VALUES (:id,:org,:business_unit_id,:title,CAST(:input AS jsonb),:assignee_type,:assignee_id,:agent_id,:user,:key,:request_hash,:priority,:due_at)
          ON CONFLICT (organization_id,idempotency_key) DO NOTHING RETURNING *"""), params).mappings().first()
        if row is None:
            row = c.execute(text("SELECT * FROM tasks WHERE organization_id=:org AND idempotency_key=:key"), params).mappings().one()
            if row["request_hash"] != request_hash:
                raise HTTPException(409, "Idempotency key conflict")
            response.status_code = 200
        else:
            response.status_code = 201
            audit.record(c, s["organization_id"], "task.create", actor_id=s["user_id"],
                         target_type="task", target_id=row["id"], request=request)
        return task_view(row)


@app.get("/org/tasks")
@access("viewer")
def list_tasks(request: Request, state: str | None = None, limit: int = 50, offset: int = 0, order: str = "asc"):
    # ONE-075: order=desc lists the newest first (home page, task list); the default keeps the old order.
    if not 1 <= limit <= 100 or offset < 0 or (state is not None and state not in TRANSITIONS) or order not in ("asc", "desc"):
        raise HTTPException(422, "Invalid filter")
    with tenant_transaction(engine(), TenantContext(request.state.session["organization_id"])) as c:
        return [task_view(row) for row in c.execute(text("SELECT * FROM tasks WHERE (CAST(:state AS text) IS NULL OR state=CAST(:state AS text)) ORDER BY " + ("created_at DESC,id DESC" if order == "desc" else "created_at,id") + " LIMIT :limit OFFSET :offset"), {"state": state, "limit": limit, "offset": offset}).mappings()]


@app.get("/org/tasks/{task_id}")
@access("viewer")
def get_task(task_id: UUID, request: Request):
    with tenant_transaction(engine(), TenantContext(request.state.session["organization_id"])) as c:
        row = c.execute(text("SELECT * FROM tasks WHERE id=:id"), {"id": task_id}).mappings().first()
        if row is None:
            raise HTTPException(404, "Not found")
        return task_view(row)


@app.get("/org/tasks/{task_id}/reports")
@access("viewer")
def list_task_reports(task_id: UUID, request: Request):
    # Finance and audit reports, and the cost of every report, carry cost and control data:
    # same audience as GET /org/cost-report and GET /org/audit-events (admin+).
    hide_restricted = ROLES[request.state.session["role"]] < ROLES["admin"]
    with tenant_transaction(engine(), TenantContext(request.state.session["organization_id"])) as c:
        if not c.scalar(text("SELECT EXISTS(SELECT 1 FROM tasks WHERE id=:id)"), {"id": task_id}):
            raise HTTPException(404, "Not found")
        return [dict(r) for r in c.execute(text("""SELECT id,task_id,task_run_id,agent_id,kind,report,
            CASE WHEN :hide THEN NULL ELSE actual_minor END AS actual_minor,created_at
          FROM agent_reports WHERE task_id=:id AND NOT (:hide AND (kind = ANY(:restricted)
            OR (kind = 'marketing' AND (coalesce(report->>'uses_sales_data', 'false') <> 'false'
                                        OR coalesce(report->>'uses_search_data', 'false') <> 'false'))))
          ORDER BY created_at,id LIMIT 100"""), {"id": task_id, "hide": hide_restricted,
                                              "restricted": list(ADMIN_ONLY_REPORT_KINDS)}).mappings()]


@app.post("/org/tasks/{task_id}/transition")
@access("operator")
def transition_task(task_id: UUID, data: TaskTransition, request: Request):
    with tenant_transaction(engine(), TenantContext(request.state.session["organization_id"])) as c:
        row = c.execute(text("SELECT * FROM tasks WHERE id=:id FOR UPDATE"), {"id": task_id}).mappings().first()
        if row is None:
            raise HTTPException(404, "Not found")
        if dev_dispatch.is_dev_task(c, task_id):
            raise HTTPException(409, "Dev tickets are managed by the dispatcher")
        old = row["state"]
        if old == "running":
            active = c.execute(text("""SELECT worker_kind,lease_expires_at>clock_timestamp() AND deadline_at>clock_timestamp() AS valid
              FROM task_runs WHERE task_id=:id AND status='running'"""), {"id": task_id}).mappings().first()
            if active is None or not active["valid"] or active["worker_kind"] == "service":
                raise HTTPException(409, "Task has no valid user lease")
        if row["version"] != data.expected_version or data.to not in TRANSITIONS[old] or (old == "running" and data.to == "ready"):
            raise HTTPException(409, "Invalid transition or version")
        if old == "ready" and data.to == "running":
            if row["assignee_type"] == "agent" and not c.scalar(text("SELECT EXISTS(SELECT 1 FROM agents WHERE id=:id AND status='active')"), {"id": row["agent_id"]}):
                raise HTTPException(409, "Agent unavailable")
            prior = c.scalar(text("SELECT coalesce(max(attempt),0) FROM task_runs WHERE task_id=:id"), {"id": task_id})
            if prior >= row["max_retries"] + 1:
                raise HTTPException(409, "Retry limit reached")
        row = c.execute(text("UPDATE tasks SET state=:state,version=version+1,updated_at=now() WHERE id=:id RETURNING *"), {"state": data.to, "id": task_id}).mappings().one()
        if old == "ready" and data.to == "running":
            c.execute(text("""INSERT INTO task_runs(id,organization_id,task_id,attempt,worker_id,worker_kind,status,agent_id,lease_expires_at,deadline_at)
              SELECT :id,:org,:task,coalesce(max(attempt),0)+1,:worker,'user','running',:agent_id,now()+interval '30 minutes',now()+interval '30 minutes' FROM task_runs WHERE task_id=:task"""),
              {"id": uuid4(), "org": request.state.session["organization_id"], "task": task_id, "worker": request.state.session["user_id"], "agent_id": row["agent_id"]})
        if old == "running":
            c.execute(text("UPDATE task_runs SET status=:status,finished_at=now() WHERE task_id=:id AND status='running'"), {"status": "failed" if data.to in ("failed", "blocked") else "done", "id": task_id})
        audit.record(c, request.state.session["organization_id"], "task.transition",
                     actor_id=request.state.session["user_id"], target_type="task", target_id=task_id,
                     request=request, metadata={"from": old, "to": data.to})
    task_log(request, task_id, old, data.to)
    return task_view(row)


@app.post("/org/tasks/{task_id}/claim")
@access("operator")
def claim_task(task_id: UUID, request: Request):
    s = request.state.session
    with tenant_transaction(engine(), TenantContext(s["organization_id"])) as c:
        if dev_dispatch.is_dev_task(c, task_id):
            raise HTTPException(409, "Dev tickets are managed by the dispatcher")
        row = c.execute(text("UPDATE tasks SET state='running',version=version+1,updated_at=now() WHERE id=:id AND state='ready' AND (assignee_type='user' OR (agent_id IS NOT NULL AND EXISTS(SELECT 1 FROM agents WHERE id=tasks.agent_id AND status='active'))) AND (SELECT coalesce(max(attempt),0) FROM task_runs WHERE task_id=tasks.id)<max_retries+1 RETURNING *"), {"id": task_id}).mappings().first()
        if row is None:
            if not c.scalar(text("SELECT EXISTS(SELECT 1 FROM tasks WHERE id=:id)"), {"id": task_id}):
                raise HTTPException(404, "Not found")
            raise HTTPException(409, "Task not ready")
        c.execute(text("""INSERT INTO task_runs(id,organization_id,task_id,attempt,worker_id,worker_kind,status,agent_id,lease_expires_at,deadline_at)
          SELECT :id,:org,:task,coalesce(max(attempt),0)+1,:worker,'user','running',:agent_id,now()+interval '30 minutes',now()+interval '30 minutes' FROM task_runs WHERE task_id=:task"""),
          {"id": uuid4(), "org": s["organization_id"], "task": task_id, "worker": s["user_id"], "agent_id": row["agent_id"]})
        audit.record(c, s["organization_id"], "task.claim", actor_id=s["user_id"], target_type="task",
                     target_id=task_id, request=request, metadata={"from": "ready", "to": "running"})
    task_log(request, task_id, "ready", "running")
    return task_view(row)


class PolicyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document: dict[str, Any]


# Approvals only the system may request: a user-made payload must never reach their side effects.
# Every outbound.* type is reserved too (ONE-061, ADR-0005 D1): an outbound approval starts only from an
# agent draft via POST /org/outbound/prepare (admin+) or the model gateway, never from POST /org/approvals.
SYSTEM_ACTION_TYPES = frozenset({ceo_agent.ACTION_TYPE, dev_dispatch.ACTION_TYPE, *OUTBOUND_CHANNELS})
SYSTEM_ACTION_PREFIXES = ("outbound.", "autonomy.")


def is_system_action_type(action_type: str) -> bool:
    return action_type in SYSTEM_ACTION_TYPES or action_type.startswith(SYSTEM_ACTION_PREFIXES)


class ApprovalCreate(BaseModel):
    # requested_by is never accepted from the client (NC-005-08).
    model_config = ConfigDict(extra="forbid")
    task_id: UUID
    action_type: str = Field(min_length=1, max_length=100, pattern=r"^[a-z][a-z0-9_.]*$")
    action_payload: dict[str, Any]
    ttl_hours: int = Field(default=72, ge=1, le=720)


class ApprovalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: str = Field(pattern=r"^(approved|rejected)$")


class ApprovalCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action_type: str = Field(min_length=1, max_length=100)
    action_payload: dict[str, Any]


@app.post("/org/policy-versions", status_code=201)
@access("owner")
def create_policy_version(data: PolicyCreate, request: Request):
    if not json_size_ok(data.document):
        raise HTTPException(413, "Policy too large")
    s = request.state.session
    with tenant_transaction(engine(), TenantContext(s["organization_id"])) as c:
        c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('policy:' || :org, 0))"), {"org": str(s["organization_id"])})
        row = c.execute(text("""INSERT INTO policy_versions(id,organization_id,version,document,created_by)
          SELECT :id,:org,coalesce(max(version),0)+1,CAST(:doc AS jsonb),:user FROM policy_versions RETURNING id,version,created_at"""),
          {"id": uuid4(), "org": s["organization_id"], "doc": json.dumps(data.document, ensure_ascii=False), "user": s["user_id"]}).mappings().one()
        audit.record(c, s["organization_id"], "policy.create", actor_id=s["user_id"], target_type="policy_version",
                     target_id=row["id"], request=request, metadata={"version": row["version"]})
    return dict(row)


@app.get("/org/policy-versions/current")
@access("viewer")
def get_current_policy(request: Request):
    with tenant_transaction(engine(), TenantContext(request.state.session["organization_id"])) as c:
        row = c.execute(text("SELECT id,version,document,created_by,created_at FROM policy_versions ORDER BY version DESC LIMIT 1")).mappings().first()
    if row is None:
        raise HTTPException(404, "Not found")
    return dict(row)


class ProfileCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document: business_profile.ProfileDocument


@app.post("/org/business-profile", status_code=201)
@access("owner")
def create_business_profile(data: ProfileCreate, request: Request):
    s = request.state.session
    document = data.document.model_dump()
    with tenant_transaction(engine(), TenantContext(s["organization_id"])) as c:
        c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('profile:' || :org, 0))"), {"org": str(s["organization_id"])})
        row = c.execute(text("""INSERT INTO business_profiles(id,organization_id,version,document,created_by)
          SELECT :id,:org,coalesce(max(version),0)+1,CAST(:doc AS jsonb),:user FROM business_profiles RETURNING id,version,created_at"""),
          {"id": uuid4(), "org": s["organization_id"], "doc": json.dumps(document, ensure_ascii=False), "user": s["user_id"]}).mappings().one()
        audit.record(c, s["organization_id"], "business_profile.create", actor_id=s["user_id"], target_type="business_profile",
                     target_id=row["id"], request=request, metadata={"version": row["version"]})
    return dict(row)


@app.get("/org/business-profile/current")
@access("viewer")
def get_business_profile(request: Request):
    with tenant_transaction(engine(), TenantContext(request.state.session["organization_id"])) as c:
        row = business_profile.current(c)
    if row is None:
        raise HTTPException(404, "Not found")
    return dict(row)


def _source_or_404(c, source_id, lock=False):
    row = c.execute(text(f"SELECT {data_sources.VIEW_COLUMNS} FROM data_sources WHERE id=:id AND deleted_at IS NULL"
                         + (" FOR UPDATE" if lock else "")), {"id": source_id}).mappings().first()
    if row is None:
        raise HTTPException(404, "Not found")
    return row


@app.post("/org/data-sources", status_code=201)
@access("owner")
def create_data_source(data: data_sources.SourceCreate, request: Request):
    if data.kind == "fake" and not data_sources.fake_allowed():
        raise HTTPException(422, "Source kind not available")
    with tenant_transaction(engine(), TenantContext(request.state.session["organization_id"])) as c:
        lock_sources(c, request)
        return data_sources.view(add_source(c, request, data))


def lock_sources(c, request):
    """One change to an organization's list of sources at a time."""
    c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('sources:' || :org, 0))"),
              {"org": str(request.state.session["organization_id"])})


def add_source(c, request, data):
    """Insert one checked source; its secret is sealed for the sync service alone. Call after lock_sources."""
    s = request.state.session
    org, source_id = s["organization_id"], uuid4()
    sealed = key_id = None
    if data.secret is not None:
        try:
            sealed, key_id = secret_box.seal(secret_box.public_key_from_env(), org, source_id, data.secret)
        except secret_box.SecretError:
            raise HTTPException(503, "Secret storage not configured") from None
    if c.scalar(text("SELECT count(*) FROM data_sources WHERE deleted_at IS NULL")) >= data_sources.MAX_SOURCES_PER_ORG:
        raise HTTPException(409, "Source limit reached")
    # Only this organization's own sources are visible here (RLS), so this reveals nothing
    # about other organizations; cross-organization binding is decided at verification.
    if data.source_ref is not None and c.scalar(text(
            "SELECT 1 FROM data_sources WHERE kind=:kind AND source_ref=:ref AND deleted_at IS NULL"),
            {"kind": data.kind, "ref": data.source_ref}):
        raise HTTPException(409, "Source already added")
    c.execute(text("""INSERT INTO data_sources(id,organization_id,kind,entity,name,source_ref,config,mapping,schedule_minutes,
        verify_code,secret_ciphertext,secret_key_id,created_by)
      VALUES (:id,:org,:kind,:entity,:name,:ref,CAST(:config AS jsonb),CAST(:mapping AS jsonb),:schedule,:code,:ct,:kid,:user)"""),
      {"id": source_id, "org": org, "kind": data.kind, "entity": data.entity, "name": data.name, "ref": data.source_ref,
       "config": json.dumps(data.config, ensure_ascii=False), "mapping": json.dumps(data.mapping, ensure_ascii=False),
       "schedule": data.schedule_minutes, "code": data_sources.new_verify_code(), "ct": sealed, "kid": key_id,
       "user": s["user_id"]})
    plans.check(c, "sources")
    audit.record(c, org, "source.create", actor_id=s["user_id"], target_type="data_source", target_id=source_id,
                 request=request, metadata={"kind": data.kind, "entity": data.entity, "has_secret": sealed is not None})
    return _source_or_404(c, source_id)


@app.get("/org/data-sources")
@access("admin")
def list_data_sources(request: Request):
    with tenant_transaction(engine(), TenantContext(request.state.session["organization_id"])) as c:
        rows = c.execute(text(f"SELECT {data_sources.VIEW_COLUMNS} FROM data_sources WHERE deleted_at IS NULL ORDER BY created_at,id")).mappings()
        return [data_sources.view(r) for r in rows]


@app.get("/org/data-sources/connectors")
@access("admin")
def data_source_connectors(request: Request):
    """What the web needs to guide an owner; the API never holds the service account key."""
    email = os.environ.get("ONE_GOOGLE_SA_EMAIL") or None
    if email is not None and not re.fullmatch(r"[a-z0-9-]{1,63}@[a-z0-9-]{1,63}\.iam\.gserviceaccount\.com", email):
        email = None
    return {"google_sheets": {"service_account_email": email}, "upload": {"max_bytes": file_reader.MAX_FILE_BYTES},
            # ONE-047: same service account, added as a Restricted user of the Search Console property.
            "gsc": {"service_account_email": email, "verify_path": "/one-verify.txt", "verify_meta": "one-verify"},
            # ONE-048: the shop's own API key; ONE only reads (GET), but the key itself has full access.
            "kiotviet": {"entities": list(data_sources.KIOTVIET_FIELDS), "order_days": kiotviet.ORDER_DAYS},
            # ONE-048 PR2: a Sapo private app with read-only access to products, orders and customers.
            "sapo": {"entities": list(data_sources.SAPO_FIELDS), "order_days": sapo.ORDER_DAYS, "domain": sapo.DOMAIN},
            # ONE-050 PR2: the Page's own token, read only (posts, reactions, comments, shares, views).
            "facebook_page": {"post_days": facebook_insights.POST_DAYS, "metrics": list(facebook_insights.METRICS)},
            # ONE-055: the customer's own approved OAuth client + a manager's refresh token; read only.
            "google_business": {"scope": google_reviews.SCOPE, "max_reviews": google_reviews.MAX_REVIEWS},
            # ONE-123: the business app's own read-only data API on the server's private network (key tdai_...).
            "thanhduc_api": {"entities": list(data_sources.THANHDUC_API_FIELDS), "modes": list(thanhduc_api.MODES)},
            # ONE-066: the Page's own token with pages_messaging; read only (replies go out via owner approval).
            "facebook_messenger": {"conversation_days": facebook_messenger.CONVERSATION_DAYS,
                                   "max_conversations": facebook_messenger.MAX_CONVERSATIONS,
                                   "window_hours": int(facebook_messenger.WINDOW.total_seconds() // 3600)}}


@app.get("/org/data-sources/{source_id}")
@access("admin")
def get_data_source(source_id: UUID, request: Request):
    with tenant_transaction(engine(), TenantContext(request.state.session["organization_id"])) as c:
        return data_sources.view(_source_or_404(c, source_id))


@app.post("/org/data-sources/{source_id}/secret")
@access("owner")
def set_data_source_secret(source_id: UUID, data: data_sources.SecretSet, request: Request):
    s = request.state.session
    org = s["organization_id"]
    try:
        sealed, key_id = secret_box.seal(secret_box.public_key_from_env(), org, source_id, data.secret)
    except secret_box.SecretError:
        raise HTTPException(503, "Secret storage not configured") from None
    with tenant_transaction(engine(), TenantContext(org)) as c:
        row = _source_or_404(c, source_id, lock=True)
        if row["kind"] in ("google_sheets", "xlsx_upload", "gsc"):
            raise HTTPException(422, "Source kind takes no secret")
        if row["kind"] == "kiotviet" and not kiotviet.CREDENTIALS.fullmatch(data.secret):
            raise HTTPException(422, "KiotViet secret must be client_id:client_secret")
        if row["kind"] == "sapo" and not sapo.CREDENTIALS.fullmatch(data.secret):
            raise HTTPException(422, "Sapo secret must be api_key:api_secret")
        if row["kind"] == "facebook_page" and not facebook_insights.TOKEN.fullmatch(data.secret):
            raise HTTPException(422, "Facebook secret must be a Page access token")
        if row["kind"] == "facebook_messenger" and not facebook_messenger.TOKEN.fullmatch(data.secret):
            raise HTTPException(422, "Messenger secret must be a Page access token")
        if row["kind"] == "thanhduc_api" and not thanhduc_api.KEY.fullmatch(data.secret):
            raise HTTPException(422, "App API secret must be the app key tdai_...")
        if row["kind"] == "google_business" and google_reviews.parse_secret(data.secret) is None:
            raise HTTPException(422, "Google Business secret must be {client_id, client_secret, refresh_token}")
        c.execute(text("UPDATE data_sources SET secret_ciphertext=:ct, secret_key_id=:kid, updated_at=now() WHERE id=:id"),
                  {"ct": sealed, "kid": key_id, "id": source_id})
        audit.record(c, org, "source.secret_set", actor_id=s["user_id"], target_type="data_source", target_id=source_id,
                     request=request, metadata={"key_id": key_id})
        return data_sources.view(_source_or_404(c, source_id))


@app.post("/org/data-sources/app-key")
@access("owner")
def set_app_key(data: data_sources.AppKeySet, request: Request):
    """ONE-208: replace the key of every source on one app gate and sync them now. The app keeps a single live key, so
    a new one leaves all these sources refused until each has it. All or nothing: one transaction. The API cannot reach
    the app (only the sync service is on that network), so whether the key works shows in the runs queued here."""
    if not thanhduc_api.KEY.fullmatch(data.secret):
        raise HTTPException(422, "App API secret must be the app key tdai_...")
    s = request.state.session
    org = s["organization_id"]
    with tenant_transaction(engine(), TenantContext(org)) as c:
        rows = c.execute(text("""SELECT id, status FROM data_sources WHERE kind='thanhduc_api' AND deleted_at IS NULL
          AND config->>'host' = :host AND config->>'port' = :port ORDER BY id FOR UPDATE"""),
          {"host": data.host, "port": str(data.port)}).mappings().all()
        if not rows:
            raise HTTPException(404, "Not found")
        queued = 0
        for row in rows:
            try:
                sealed, key_id = secret_box.seal(secret_box.public_key_from_env(), org, row["id"], data.secret)
            except secret_box.SecretError:
                raise HTTPException(503, "Secret storage not configured") from None
            c.execute(text("UPDATE data_sources SET secret_ciphertext=:ct, secret_key_id=:kid, updated_at=now() WHERE id=:id"),
                      {"ct": sealed, "kid": key_id, "id": row["id"]})
            # Same limits as "sync now": one open run per source, a few manual runs an hour. A source left out here
            # keeps the new key and reads with it on its schedule.
            run_id = None
            if row["status"] in ("pending_verification", "active", "failed"):
                run_id = c.scalar(text("""INSERT INTO sync_runs(id,organization_id,source_id,trigger,requested_by)
                  SELECT :id,:org,:source,'manual',:user
                  WHERE NOT EXISTS (SELECT 1 FROM sync_runs WHERE source_id=:source AND status IN ('queued','running'))
                    AND (SELECT count(*) FROM sync_runs WHERE source_id=:source AND trigger='manual'
                         AND created_at > now() - interval '1 hour') < :cap RETURNING id"""),
                  {"id": uuid4(), "org": org, "source": row["id"], "user": s["user_id"],
                   "cap": data_sources.MANUAL_SYNCS_PER_HOUR})
            queued += run_id is not None
            audit.record(c, org, "source.secret_set", actor_id=s["user_id"], target_type="data_source", target_id=row["id"],
                         request=request, metadata={"key_id": key_id, "sync_run_id": str(run_id) if run_id else None})
    return {"sources": len(rows), "queued": queued}


@app.delete("/org/data-sources/{source_id}")
@access("owner")
def delete_data_source(source_id: UUID, request: Request):
    s = request.state.session
    with tenant_transaction(engine(), TenantContext(s["organization_id"])) as c:
        _source_or_404(c, source_id, lock=True)
        # The secret and any uploaded file go at once; synced rows stay until the 30-day retention purge (ADR-0003 point 5).
        c.execute(text("""UPDATE data_sources SET status='deleted', deleted_at=now(), updated_at=now(),
          secret_ciphertext=NULL, secret_key_id=NULL WHERE id=:id"""), {"id": source_id})
        # An uploaded file is raw customer data; it goes with the source, not after 30 days.
        c.execute(text("DELETE FROM source_files WHERE source_id=:id"), {"id": source_id})
        audit.record(c, s["organization_id"], "source.delete", actor_id=s["user_id"], target_type="data_source",
                     target_id=source_id, request=request)
    return {"id": str(source_id), "status": "deleted"}


@app.post("/org/data-sources/{source_id}/sync", status_code=201)
@access("admin")
def request_sync(source_id: UUID, request: Request):
    s = request.state.session
    try:
        with tenant_transaction(engine(), TenantContext(s["organization_id"])) as c:
            row = _source_or_404(c, source_id, lock=True)
            if row["status"] not in ("pending_verification", "active", "failed"):
                raise HTTPException(409, "Source is not syncable")
            recent = c.scalar(text("""SELECT count(*) FROM sync_runs WHERE source_id=:id AND trigger='manual'
              AND created_at > now() - interval '1 hour'"""), {"id": source_id})
            if recent >= data_sources.MANUAL_SYNCS_PER_HOUR:
                raise HTTPException(429, "Too many sync requests")
            run = c.execute(text("""INSERT INTO sync_runs(id,organization_id,source_id,trigger,requested_by)
              VALUES (:id,:org,:source,'manual',:user) RETURNING id,status,created_at"""),
              {"id": uuid4(), "org": s["organization_id"], "source": source_id, "user": s["user_id"]}).mappings().one()
            audit.record(c, s["organization_id"], "sync.request", actor_id=s["user_id"], target_type="data_source",
                         target_id=source_id, request=request, metadata={"sync_run_id": str(run["id"])})
    except IntegrityError as exc:
        if exc.orig.sqlstate == "23505":
            raise HTTPException(409, "A sync is already queued or running") from None
        raise
    return dict(run)


@app.post("/org/data-sources/{source_id}/upload", status_code=201)
@access("owner")
async def upload_source_file(source_id: UUID, request: Request):
    """Store the owner's Excel/CSV file for an xlsx_upload source and queue a sync of it."""
    content = await request.body()
    try:
        file_format = file_reader.detect_format(content)
        if file_format == "xlsx":
            file_reader.check_zip(content)
    except file_reader.FileRejected as exc:
        raise HTTPException(422, f"File refused: {exc.code}") from None

    def store():
        with tenant_transaction(engine(), TenantContext(request.state.session["organization_id"])) as c:
            return store_upload(c, source_id, request, content, file_format)
    return await run_in_threadpool(store)


def store_upload(c, source_id, request, content, file_format):
    s = request.state.session
    org, digest = s["organization_id"], hashlib.sha256(content).hexdigest()
    row = _source_or_404(c, source_id, lock=True)
    if row["kind"] != "xlsx_upload":
        raise HTTPException(422, "Source kind takes no file")
    if row["status"] not in ("pending_verification", "active", "failed"):
        raise HTTPException(409, "Source is not syncable")
    recent = c.scalar(text("""SELECT count(*) FROM sync_runs WHERE source_id=:id AND trigger='manual'
      AND created_at > now() - interval '1 hour'"""), {"id": source_id})
    if recent >= data_sources.MANUAL_SYNCS_PER_HOUR:
        raise HTTPException(429, "Too many uploads")
    # Replace or insert under the source row lock (one_app may not read content, so no upsert).
    file_row = {"org": org, "id": source_id, "format": file_format, "size": len(content), "sha": digest,
                "content": content, "user": s["user_id"]}
    replaced = c.execute(text("""UPDATE source_files SET format=:format, size_bytes=:size, sha256=:sha, content=:content,
      uploaded_by=:user, uploaded_at=now() WHERE source_id=:id"""), file_row).rowcount
    if not replaced:
        c.execute(text("""INSERT INTO source_files(organization_id,source_id,format,size_bytes,sha256,content,uploaded_by)
          VALUES (:org,:id,:format,:size,:sha,:content,:user)"""), file_row)
    # A queued run will read this file; a running one already read the old file, so queue
    # another only when nothing is open (one open run per source).
    open_run = c.scalar(text("SELECT status FROM sync_runs WHERE source_id=:id AND status IN ('queued','running')"),
                        {"id": source_id})
    run_id = None
    if open_run is None:
        run_id = c.scalar(text("""INSERT INTO sync_runs(id,organization_id,source_id,trigger,requested_by)
          VALUES (:id,:org,:source,'manual',:user) RETURNING id"""),
          {"id": uuid4(), "org": org, "source": source_id, "user": s["user_id"]})
    audit.record(c, org, "source.upload", actor_id=s["user_id"], target_type="data_source", target_id=source_id,
                 request=request, metadata={"format": file_format, "size_bytes": len(content),
                                            "sync_run_id": str(run_id) if run_id else None})
    return {"source_id": str(source_id), "format": file_format, "size_bytes": len(content), "sha256": digest,
            "sync_run_id": str(run_id) if run_id else None, "sync_pending": open_run}


@app.post("/org/data-sources/{source_id}/promote")
@access("owner")
def promote_data_source(source_id: UUID, request: Request):
    """ONE-124: an app API source in compare mode becomes the primary source. The organization's database sources of
    the same entity give it their rows (same ids, so inquiries and cases keep their links) and are deleted."""
    s = request.state.session
    org = s["organization_id"]
    with tenant_transaction(engine(), TenantContext(org)) as c:
        _source_or_404(c, source_id, lock=True)
        try:
            with c.begin_nested():
                result = c.scalar(text("SELECT promote_app_source(:id)"), {"id": source_id})
        except SQLAlchemyError as exc:
            state = getattr(getattr(exc, "orig", None), "sqlstate", None)
            if state == "P0002":
                raise HTTPException(404, "Not found") from None
            if state == "P0001":
                raise HTTPException(409, "Source must be an active app API source in compare mode, without rows") from None
            raise
        for old in result["replaced_ids"]:
            audit.record(c, org, "source.delete", actor_id=s["user_id"], target_type="data_source", target_id=old,
                         request=request, metadata={"replaced_by": str(source_id)})
        audit.record(c, org, "source.promote", actor_id=s["user_id"], target_type="data_source", target_id=source_id,
                     request=request, metadata={"replaced": result["replaced"], "rows_moved": result["rows"]})
        c.execute(text("""INSERT INTO sync_runs(id,organization_id,source_id,trigger,requested_by)
          SELECT :id,:org,:source,'manual',:user WHERE NOT EXISTS (SELECT 1 FROM sync_runs
            WHERE source_id=:source AND status IN ('queued','running'))"""),
                  {"id": uuid4(), "org": org, "source": source_id, "user": s["user_id"]})
        return data_sources.view(_source_or_404(c, source_id)) | {"replaced": result["replaced"], "rows_moved": result["rows"]}


@app.get("/org/data-sources/{source_id}/comparisons")
@access("admin")
def list_source_comparisons(source_id: UUID, request: Request):
    """ONE-123: what each compare-mode read of an app API source found against the primary source (latest first)."""
    with tenant_transaction(engine(), TenantContext(request.state.session["organization_id"])) as c:
        _source_or_404(c, source_id)
        rows = c.execute(text("""SELECT sync_run_id, entity, api_rows, primary_rows, only_api, only_primary, mismatched,
            api_sum, primary_sum, samples, created_at FROM source_comparisons WHERE source_id=:id
          ORDER BY created_at DESC, entity LIMIT 100"""), {"id": source_id}).mappings()
        return [dict(r) | {"api_sum": str(r["api_sum"]), "primary_sum": None if r["primary_sum"] is None else str(r["primary_sum"])}
                for r in rows]


@app.get("/org/data-sources/{source_id}/sync-runs")
@access("admin")
def list_sync_runs(source_id: UUID, request: Request):
    with tenant_transaction(engine(), TenantContext(request.state.session["organization_id"])) as c:
        _source_or_404(c, source_id)
        rows = c.execute(text("""SELECT id,trigger,status,created_at,started_at,finished_at,rows_received,rows_written,
            rows_skipped,error_code,skip_reasons FROM sync_runs WHERE source_id=:id ORDER BY created_at DESC LIMIT 50"""),
            {"id": source_id}).mappings()
        return [dict(r) for r in rows]


@app.post("/org/approvals", status_code=201)
@access("operator")
def request_approval(data: ApprovalCreate, request: Request):
    if not json_size_ok(data.action_payload):
        raise HTTPException(413, "Payload too large")
    if is_system_action_type(data.action_type):
        raise HTTPException(403, "Action type is reserved for the system")
    s = request.state.session
    with tenant_transaction(engine(), TenantContext(s["organization_id"])) as c:
        if not c.scalar(text("SELECT EXISTS(SELECT 1 FROM tasks WHERE id=:id)"), {"id": data.task_id}):
            raise HTTPException(404, "Not found")
        row = create_approval(c, s["organization_id"], data.task_id, data.action_type, data.action_payload,
                              requested_by_type="user", requested_by=s["user_id"], ttl_hours=data.ttl_hours)
        if row is None:
            raise HTTPException(409, "No policy version")
        audit.record(c, s["organization_id"], "approval.request", actor_id=s["user_id"], target_type="approval",
                     target_id=row["id"], request=request, metadata={"action_type": data.action_type})
    return dict(row)


@app.get("/org/approvals")
@access("viewer")
def list_approvals(request: Request, status: str | None = None, limit: int = 50, offset: int = 0):
    if not 1 <= limit <= 100 or offset < 0 or status not in (None, "pending", "approved", "rejected"):
        raise HTTPException(422, "Invalid filter")
    with tenant_transaction(engine(), TenantContext(request.state.session["organization_id"])) as c:
        rows = c.execute(text("SELECT * FROM approvals WHERE (CAST(:status AS text) IS NULL OR status=:status) ORDER BY created_at,id LIMIT :limit OFFSET :offset"), {"status": status, "limit": limit, "offset": offset}).mappings()
        return [outbound_api.redact(r, request.state.session["role"]) for r in rows]


@app.get("/org/approvals/{approval_id}")
@access("viewer")
def get_approval(approval_id: UUID, request: Request):
    with tenant_transaction(engine(), TenantContext(request.state.session["organization_id"])) as c:
        row = c.execute(text("SELECT * FROM approvals WHERE id=:id"), {"id": approval_id}).mappings().first()
    if row is None:
        raise HTTPException(404, "Not found")
    return outbound_api.redact(row, request.state.session["role"])


@app.post("/org/approvals/{approval_id}/decide")
@access("admin")
def decide_approval(approval_id: UUID, data: ApprovalDecision, request: Request):
    s = request.state.session
    with tenant_transaction(engine(), TenantContext(s["organization_id"])) as c:
        row = c.execute(text("SELECT * FROM approvals WHERE id=:id FOR UPDATE"), {"id": approval_id}).mappings().first()
        if row is None:
            raise HTTPException(404, "Not found")
        if row["requested_by"] == s["user_id"]:
            raise HTTPException(403, "Cannot decide own request")
        if row["action_type"] == dev_dispatch.ACTION_TYPE and s["role"] != "owner":
            raise HTTPException(403, "Only an owner may decide dev.dispatch")
        # ONE-042 (ADR-0005): anything that leaves the system is decided by an owner.
        if row["action_type"] in OUTBOUND_CHANNELS and s["role"] != "owner":
            raise HTTPException(403, "Only an owner may decide outbound actions")
        # ONE-149 (GOVERNANCE v0.5): a rule that lets messages go out without per-message approval is the owner's.
        if row["action_type"] == autonomy.ACTION_TYPE and s["role"] != "owner":
            raise HTTPException(403, "Only an owner may decide autonomy rules")
        if row["status"] != "pending":
            raise HTTPException(409, "Already decided")
        policy = current_policy(c)
        expired = c.scalar(text("SELECT :expires <= now()"), {"expires": row["expires_at"]})
        if expired or policy is None or policy["id"] != row["policy_version_id"]:
            raise HTTPException(409, "Approval is stale")
        if data.decision == "approved" and row["action_type"] in OUTBOUND_CHANNELS:
            outbound_api.check_decision(c, s["organization_id"], row)
        if data.decision == "approved" and row["action_type"] == autonomy.ACTION_TYPE:
            try:
                autonomy.check_decision(c, row)
            except autonomy.RuleError as e:
                raise HTTPException(409, f"Autonomy rule {e.code}") from None
        row = c.execute(text("UPDATE approvals SET status=:d,decision=:d,decided_by=:user,decided_at=now() WHERE id=:id RETURNING *"),
                        {"d": data.decision, "user": s["user_id"], "id": approval_id}).mappings().one()
        if data.decision == "approved" and row["action_type"] == ceo_agent.ACTION_TYPE:
            try:
                ceo_agent.create_subtask(c, s["organization_id"], row, s["user_id"])
            except ceo_agent.ParentClosed:
                raise HTTPException(409, "Parent task is closed") from None
            except ceo_agent.NoAgentForRole:
                raise HTTPException(409, "No active agent for this role") from None
            except ValueError:
                raise HTTPException(409, "Invalid approval payload") from None
        if row["action_type"] == autonomy.ACTION_TYPE:
            try:
                autonomy.on_decision(c, s["organization_id"], row, data.decision, user_id=s["user_id"])
            except autonomy.RuleError as e:
                raise HTTPException(409, f"Autonomy rule {e.code}") from None
        if data.decision == "approved" and row["action_type"] in OUTBOUND_CHANNELS:
            c.execute(text("INSERT INTO outbound_actions(id,organization_id,approval_id,execution_key,channel) VALUES (:id,:org,:approval,:key,:channel)"),
                      {"id": uuid4(), "org": s["organization_id"], "approval": approval_id, "key": uuid4(), "channel": OUTBOUND_CHANNELS[row["action_type"]]})
        audit.record(c, s["organization_id"], "approval.decide", actor_id=s["user_id"], target_type="approval",
                     target_id=approval_id, request=request, metadata={"decision": data.decision})
    return dict(row)


@app.post("/org/approvals/{approval_id}/check")
@access("operator")
def check_approval_endpoint(approval_id: UUID, data: ApprovalCheck, request: Request):
    with tenant_transaction(engine(), TenantContext(request.state.session["organization_id"])) as c:
        row = c.execute(text("SELECT * FROM approvals WHERE id=:id"), {"id": approval_id}).mappings().first()
        if row is None:
            raise HTTPException(404, "Not found")
        return {"valid": is_valid(c, row, data.action_type, data.action_payload)}


@app.get("/org/audit-events")
@access("admin")
def list_audit_events(request: Request, limit: int = 50, offset: int = 0):
    if not 1 <= limit <= 200 or offset < 0:
        raise HTTPException(422, "Invalid filter")
    with tenant_transaction(engine(), TenantContext(request.state.session["organization_id"])) as c:
        return [dict(r) for r in c.execute(text("SELECT id,actor_type,actor_id,action,target_type,target_id,request_id,metadata,created_at FROM audit_events ORDER BY created_at DESC,id LIMIT :limit OFFSET :offset"), {"limit": limit, "offset": offset}).mappings()]


# ONE-030: same ceiling as the web form (forms.mjs MAX_BUDGET); a typo of extra zeros or a
# scripted call cannot lift a monthly limit beyond what the owner could set on the web.
MAX_BUDGET_MINOR = 1_000_000_000


class BudgetCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: str = Field(pattern=r"^(org|business_unit|agent)$")
    scope_id: UUID
    period: str = Field(pattern=r"^(day|month)$")
    period_start: date
    limit_minor: int = Field(strict=True, ge=0, le=MAX_BUDGET_MINOR)


class BudgetLimit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit_minor: int = Field(strict=True, ge=0, le=MAX_BUDGET_MINOR)


class OverrunClear(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=1, max_length=500)


@app.post("/org/budgets", status_code=201)
@access("owner")
def create_budget(data: BudgetCreate, request: Request):
    s = request.state.session
    if data.period == "month" and data.period_start.day != 1:
        raise HTTPException(422, "Invalid period start")
    try:
        with tenant_transaction(engine(), TenantContext(s["organization_id"])) as c:
            if data.scope == "org":
                valid = data.scope_id == s["organization_id"]
            else:
                table = {"agent": "agents", "business_unit": "business_units"}[data.scope]
                valid = c.scalar(text(f"SELECT EXISTS(SELECT 1 FROM {table} WHERE id=:id)"), {"id": data.scope_id})
            if not valid:
                raise HTTPException(404, "Scope not found")
            row = c.execute(text("""INSERT INTO budget_accounts(id,organization_id,scope,scope_id,period,period_start,limit_minor)
              VALUES (:id,:org,:scope,:scope_id,:period,:start,:limit) RETURNING *"""),
              {"id": uuid4(), "org": s["organization_id"], "scope": data.scope, "scope_id": data.scope_id,
               "period": data.period, "start": data.period_start, "limit": data.limit_minor}).mappings().one()
            audit.record(c, s["organization_id"], "budget.create", actor_id=s["user_id"], target_type="budget_account", target_id=row["id"], request=request)
    except IntegrityError as exc:
        if exc.orig.sqlstate == "23505":
            raise HTTPException(409, "Budget already exists") from None
        raise
    return dict(row)


@app.get("/org/budgets")
@access("admin")
def list_budgets(request: Request):
    with tenant_transaction(engine(), TenantContext(request.state.session["organization_id"])) as c:
        return [dict(row) for row in c.execute(text("SELECT * FROM budget_accounts ORDER BY scope,scope_id,period,period_start")).mappings()]


@app.get("/org/cost-report")
@access("admin")
def get_cost_report(request: Request, start: Annotated[date, Query(alias="from")], end: Annotated[date, Query(alias="to")], group_by: str = "day"):
    try:
        cost_report.validate_range(start, end, group_by)
    except ValueError:
        raise HTTPException(422, "Invalid filter") from None
    org = request.state.session["organization_id"]
    with tenant_transaction(engine(), TenantContext(org)) as c:
        return cost_report.build_report(c, org, start, end, group_by)


@app.get("/org/business-metrics")
@access("admin")
def get_business_metrics(request: Request, start: Annotated[date, Query(alias="from")], end: Annotated[date, Query(alias="to")]):
    """Sales for the period, inventory and receivables as of now (ONE-036); figures computed by code, read-only."""
    try:
        biz_metrics.validate_range(start, end)
    except ValueError:
        raise HTTPException(422, "Invalid filter") from None
    org = request.state.session["organization_id"]
    with biz_metrics.snapshot_transaction(engine(), TenantContext(org)) as c:
        return biz_metrics.build_metrics(c, org, start, end)


@app.get("/org/revenue")
@access("admin")
def get_revenue(request: Request, month: Annotated[str | None, Query()] = None):
    """ONE-095: monthly revenue up/down by customer and product, and suggested goals for next month; read-only."""
    org = request.state.session["organization_id"]
    with biz_metrics.snapshot_transaction(engine(), TenantContext(org)) as c:
        today = kpis.today_in(biz_metrics._timezone(c))
        try:
            m = kpis.parse_month(month) if month is not None else today.replace(day=1)
            kpis.check_month(m, today, write=False)
            if m > today.replace(day=1):
                raise kpis.KpiError("month")
        except kpis.KpiError:
            raise HTTPException(422, "Invalid month") from None
        return revenue_trend.build(c, org, m, today)


@app.get("/org/sales-push")
@access("admin")
def get_sales_push(request: Request, month: Annotated[str | None, Query()] = None):
    """ONE-109: win-back and upsell cases of a month and the money of the orders that closed them; read-only."""
    org = request.state.session["organization_id"]
    with biz_metrics.snapshot_transaction(engine(), TenantContext(org)) as c:
        today = kpis.today_in(biz_metrics._timezone(c))
        try:
            m = kpis.parse_month(month) if month is not None else today.replace(day=1)
            kpis.check_month(m, today, write=False)
            if m > today.replace(day=1):
                raise kpis.KpiError("month")
        except kpis.KpiError:
            raise HTTPException(422, "Invalid month") from None
        return sales_push.summary(c, m)


class EffectSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    holdout_pct: int = Field(ge=0, le=effect.MAX_PCT)


@app.get("/org/effect")
@access("admin")
def get_effect(request: Request, month: Annotated[str | None, Query()] = None):
    """ONE-155: money the ONE cases bring (old customers against the control group, new customers, debts); read-only."""
    org = request.state.session["organization_id"]
    with biz_metrics.snapshot_transaction(engine(), TenantContext(org)) as c:
        today = kpis.today_in(biz_metrics._timezone(c))
        try:
            m = kpis.parse_month(month) if month is not None else today.replace(day=1)
            kpis.check_month(m, today, write=False)
            if m > today.replace(day=1):
                raise kpis.KpiError("month")
        except kpis.KpiError:
            raise HTTPException(422, "Invalid month") from None
        return effect.report(c, m)


@app.get("/org/effect/weeks")
@access("admin")
def get_effect_weeks(request: Request):
    """ONE-224: per whole week, the sales ONE brought in, the AI cost and what is left; read-only."""
    org = request.state.session["organization_id"]
    with biz_metrics.snapshot_transaction(engine(), TenantContext(org)) as c:
        return effect_week.weeks(c, kpis.today_in(effect_week.TZ))


@app.post("/org/effect/settings")
@access("owner")
def put_effect_settings(data: EffectSettings, request: Request):
    """ONE-155: the owner sets the share of eligible old customers kept without a case (control group)."""
    s = request.state.session
    with tenant_transaction(engine(), TenantContext(s["organization_id"])) as c:
        before = effect.set_pct(c, s["organization_id"], data.holdout_pct, s["user_id"])
        audit.record(c, s["organization_id"], "effect.settings", actor_id=s["user_id"], target_type="organization",
                     target_id=s["organization_id"], request=request,
                     metadata={"holdout_pct": data.holdout_pct, "before": before})
    return {"holdout_pct": data.holdout_pct}


@app.get("/org/sales-cases")
@access("admin")
def get_sales_cases(request: Request, process: Annotated[str, Query()], month: Annotated[str | None, Query()] = None):
    """ONE-116: open quote or repurchase cases and what the month brought; read-only."""
    if process not in sales_pages.PROCESSES:
        raise HTTPException(422, "Invalid process")
    org = request.state.session["organization_id"]
    with biz_metrics.snapshot_transaction(engine(), TenantContext(org)) as c:
        tz = biz_metrics._timezone(c)
        today = kpis.today_in(tz)
        try:
            m = kpis.parse_month(month) if month is not None else today.replace(day=1)
            kpis.check_month(m, today, write=False)
            if m > today.replace(day=1):
                raise kpis.KpiError("month")
        except kpis.KpiError:
            raise HTTPException(422, "Invalid month") from None
        return sales_pages.funnel(c, sales_pages.PROCESSES[process], m, tz)


@app.get("/org/synced-quotes")
@access("admin")
def get_synced_quotes(request: Request, month: Annotated[str | None, Query()] = None):
    """ONE-128: quotes synced from the sales software in a month and whether an order followed; read-only."""
    org = request.state.session["organization_id"]
    with biz_metrics.snapshot_transaction(engine(), TenantContext(org)) as c:
        tz = biz_metrics._timezone(c)
        today = kpis.today_in(tz)
        try:
            m = kpis.parse_month(month) if month is not None else today.replace(day=1)
            kpis.check_month(m, today, write=False)
            if m > today.replace(day=1):
                raise kpis.KpiError("month")
        except kpis.KpiError:
            raise HTTPException(422, "Invalid month") from None
        return sales_pages.synced_quotes(c, m, tz)


@app.get("/org/orders")
@access("admin")
def get_orders(request: Request, days: Annotated[int, Query()] = 30,
               customer: Annotated[str, Query(max_length=100)] = ""):
    """ONE-116: latest synced orders and the totals of the window; read-only."""
    if days not in sales_pages.ORDER_DAYS:
        raise HTTPException(422, "Invalid days")
    org = request.state.session["organization_id"]
    with biz_metrics.snapshot_transaction(engine(), TenantContext(org)) as c:
        return sales_pages.orders(c, days, customer.strip(), biz_metrics._timezone(c))


@app.get("/org/orders/{order_id}/recipient")
@access("owner")
def get_order_recipient(order_id: UUID, request: Request):
    """ONE-167: who received one marketplace order (name, phone, address as the export showed them). Opened one at a
    time for the owner, audited and capped per day; never listed in bulk and never given to a model
    (order_recipients.py)."""
    s = request.state.session
    with tenant_transaction(engine(), TenantContext(s["organization_id"])) as c:
        if order_recipients.views_left(c, s["user_id"]) <= 0:
            raise HTTPException(429, "Too many recipient views")
        try:
            code, body = order_recipients.open_one(c, s["organization_id"], order_id)
        except order_recipients.NotFound:
            raise HTTPException(404, "Not found") from None
        except order_recipients.Unavailable:
            raise HTTPException(503, "Recipient key not configured") from None
        audit.record(c, s["organization_id"], "order.recipient_view", actor_id=s["user_id"], target_type="biz_order",
                     target_id=order_id, request=request)
    return {"order_id": str(order_id), "code": sales_pages.sales_agent._display(code, 60), **body}


@app.delete("/org/orders/{order_id}/recipient")
@access("owner")
def erase_order_recipient(order_id: UUID, request: Request):
    """ONE-167: the owner erases the recipient of an order (the person asked, or it is no longer needed)."""
    s = request.state.session
    with tenant_transaction(engine(), TenantContext(s["organization_id"])) as c:
        try:
            order_recipients.erase(c, order_id)
        except order_recipients.NotFound:
            raise HTTPException(404, "Not found") from None
        audit.record(c, s["organization_id"], "order.recipient_erase", actor_id=s["user_id"], target_type="biz_order",
                     target_id=order_id, request=request)
    return {"order_id": str(order_id), "status": "erased"}


@app.get("/org/board/weekly")
@access("admin")
def get_weekly_board(request: Request, week_end: Annotated[date | None, Query()] = None):
    """ONE-056: one page of the last seven days for the owner; code-computed, read-only, Auditor-checked."""
    try:
        weekly_board.week_window(week_end)
    except ValueError:
        raise HTTPException(422, "Invalid week") from None
    org = request.state.session["organization_id"]
    with biz_metrics.snapshot_transaction(engine(), TenantContext(org)) as c:
        return weekly_board.build_board(c, org, week_end)


@app.patch("/org/budgets/{budget_id}")
@access("owner")
def update_budget(budget_id: UUID, data: BudgetLimit, request: Request):
    s = request.state.session
    with tenant_transaction(engine(), TenantContext(s["organization_id"])) as c:
        c.execute(text("SELECT set_config('app.user_id', :user, true)"), {"user": str(s["user_id"])})
        row = c.execute(text("UPDATE budget_accounts SET limit_minor=:limit,updated_at=now() WHERE id=:id RETURNING *"), {"id": budget_id, "limit": data.limit_minor}).mappings().first()
        if row is None:
            raise HTTPException(404, "Not found")
        audit.record(c, s["organization_id"], "budget.limit", actor_id=s["user_id"], target_type="budget_account", target_id=budget_id, request=request, metadata={"limit_minor": data.limit_minor})
    return dict(row)


@app.post("/org/budgets/{budget_id}/clear-overrun")
@access("owner")
def clear_budget_overrun(budget_id: UUID, data: OverrunClear, request: Request):
    if not data.reason.strip():
        raise HTTPException(422, "Reason required")
    s = request.state.session
    with tenant_transaction(engine(), TenantContext(s["organization_id"])) as c:
        c.execute(text("SELECT set_config('app.user_id', :user, true)"), {"user": str(s["user_id"])})
        row = c.execute(text("UPDATE budget_accounts SET overrun_at=NULL,updated_at=now() WHERE id=:id RETURNING *"), {"id": budget_id}).mappings().first()
        if row is None:
            raise HTTPException(404, "Not found")
        audit.record(c, s["organization_id"], "budget.clear_overrun", actor_id=s["user_id"], target_type="budget_account", target_id=budget_id, request=request, metadata={"reason": data.reason})
    return dict(row)


@app.middleware("http")
async def contain_errors(request: Request, call_next):
    """Outermost app middleware: unexpected errors never reach the client or server logs with their message.

    Exception text from DB drivers or providers can contain DSNs, passwords or tokens, so only
    the exception type and request id are logged, and the client gets a generic 500.
    """
    try:
        return await call_next(request)
    except Exception as exc:  # noqa: BLE001
        request_id = getattr(request.state, "request_id", None) or str(uuid4())
        logger.error("unhandled_error type=%s request_id=%s", type(exc).__name__, request_id)
        return JSONResponse({"detail": "Internal error", "request_id": request_id}, status_code=500,
                            headers={"X-Request-ID": request_id})


# ONE's own ledger (ONE-038). Its routes carry the same access marker; they are added as plain routes
# (not include_router, which nests them) so the security middleware matches them like every other route.
app.router.routes.extend(ledger_api.router.routes)
# ONE-039 agent schedules, added the same way.
app.router.routes.extend(schedules_api.router.routes)
# ONE-042: owner-approved e-mail from agent drafts (ADR-0005).
app.router.routes.extend(outbound_api.router.routes)
# ONE-046: owner-managed channel connections (WordPress), same way.
app.router.routes.extend(channels_api.router.routes)
# ONE-050: monthly content calendar and its results (internal only).
app.router.routes.extend(content_plan.router.routes)
# ONE-051: signed SePay/Casso webhooks for ONE's bank account, and the owner's reconciliation.
app.router.routes.extend(bank_feed_api.router.routes)
# ONE-052: consent register and the public one-click unsubscribe link.
app.router.routes.extend(consents_api.router.routes)
app.router.routes.extend(support_api.router.routes)
# ONE-057: ONE's own lead funnel and public contact form.
app.router.routes.extend(one_leads_api.router.routes)
app.router.routes.extend(einvoice_api.router.routes)
# ONE-073 (ADR-0007 C01): cases ("Việc") moving through processes defined in code.
app.router.routes.extend(cases_api.router.routes)
app.router.routes.extend(kpis_api.router.routes)
# ONE-185 (CC1): CEO Command Center, the whole company on the home page.
app.router.routes.extend(command_center.router.routes)
# ONE-210: today's messages and calls as cards with the money at stake.
app.router.routes.extend(money_cards.router.routes)
# ONE-222: the owner's approvals of the morning on one screen.
app.router.routes.extend(morning.router.routes)
# ONE-239: plans of ONE that wait for the owner before the apps see them.
app.router.routes.extend(action_plans.router.routes)
# ONE-217: is ONE itself working (worker, sources, connected apps).
app.router.routes.extend(system_health.router.routes)
app.router.routes.extend(team_board.router.routes)
# ONE-186 (CC2): the owner's requests to departments, split into Việc.
app.router.routes.extend(owner_requests.router.routes)
app.router.routes.extend(contracts_api.router.routes)
app.router.routes.extend(staff_api.router.routes)
# ONE-231: a new business loads its data and turns on its first processes in one sitting.
app.router.routes.extend(start_api.router.routes)
app.router.routes.extend(briefs_api.router.routes)
# ONE-098: inquiries of every organization and the case that answers them within five minutes.
app.router.routes.extend(inquiries_api.router.routes)
# ONE-113: read-only inquiry feed for the business's own marketing software (off unless configured).
app.router.routes.extend(inquiry_feed.router.routes)
# ONE-114: department apps report their waiting work, which becomes Việc.
app.router.routes.extend(connected_apps_api.router.routes)
# ONE-100: businesses around the shop to call or visit.
app.router.routes.extend(prospects_api.router.routes)
app.router.routes.extend(review_asks_api.router.routes)
app.router.routes.extend(ads_api.router.routes)
app.router.routes.extend(new_customer_fee_api.router.routes)
# ONE-139: AI does the staff work of a department; the owner sends what it prepared.
app.router.routes.extend(agent_staff_api.router.routes)
app.router.routes.extend(autonomy_api.router.routes)
# ONE-161: the owner's switches per kind of outgoing message and the apps' send log.
app.router.routes.extend(send_switches_api.router.routes)
# ONE-170: the shop's own stock book (sắp hết / bán chậm), for shops with no sales software keeping stock.
app.router.routes.extend(stock_api.router.routes)
# ONE-226: stock running out becomes a purchase proposal the owner approves.
app.router.routes.extend(restock_api.router.routes)
app.router.routes.extend(repairs_api.router.routes)
# ONE-228: questions in plain words, answered from the synced data.
app.router.routes.extend(ask_api.router.routes)
# ONE-171: real profit after marketplace fees.
app.router.routes.extend(profit_api.router.routes)

# Outermost: applied after all routes and the security middleware are registered.
app.add_middleware(BodyLimit)

"""Platform admin service of ONE (ONE-169, ADR-0008 PR 3a): sign-in with password + TOTP, the organization list.

Runs as its own compose service `admin` on 127.0.0.1:8100 (D3): only on the networks admin_db (internal, admin + db)
and admin_port; web, api and cloudflared cannot reach it, and no tunnel hostname may point to it. It connects as
one_platform (ADMIN_DATABASE_URL), which may only EXECUTE platform_* functions, and holds ONE_PLATFORM_TOTP_KEY.

Plain HTML from this service (no Next.js, no JavaScript). Every POST carries a CSRF token; requests whose Host is not
in ADMIN_ALLOWED_HOSTS are refused (DNS rebinding); responses forbid framing and caching. The client IP for the login
limit is the direct peer: nothing proxies this service.
"""
import hashlib
import hmac
import html
import logging
import os
import secrets
import threading
import time
from collections import defaultdict, deque
from functools import lru_cache
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo

import platform_auth
from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

logger = logging.getLogger("one.admin")
SESSION_COOKIE = "one_platform_session"
LOGIN_COOKIE = "one_platform_login"
DEFAULT_HOSTS = "localhost:8100,127.0.0.1:8100"
IP_FAILURES, IP_WINDOW = 20, 15 * 60  # per client IP, on top of the per-admin lock in the database
hasher = PasswordHasher()
DUMMY_HASH = hasher.hash("synthetic-invalid-password")
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
                               "frame-ancestors 'none'; base-uri 'none'",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@lru_cache(maxsize=4)
def _engine(url):
    return create_engine(url, pool_pre_ping=True, pool_size=2, max_overflow=2)


def engine():
    """None when ADMIN_DATABASE_URL is not set: every page then answers 503."""
    url = os.environ.get("ADMIN_DATABASE_URL", "")
    return _engine(url) if url else None


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).digest()


def csrf_for(token):
    """The form token of a session (or of a sign-in attempt): bound to the cookie, useless without it."""
    return hmac.new(token.encode("utf-8"), b"one-platform-csrf", hashlib.sha256).hexdigest()


def allowed_hosts():
    return {h.strip().lower() for h in os.environ.get("ADMIN_ALLOWED_HOSTS", DEFAULT_HOSTS).split(",") if h.strip()}


class IpLimiter:
    def __init__(self, limit=IP_FAILURES, window=IP_WINDOW):
        self.limit, self.window = limit, window
        self.failures = defaultdict(deque)
        self.lock = threading.Lock()

    def _trim(self, ip, now):
        q = self.failures[ip]
        while q and q[0] <= now - self.window:
            q.popleft()
        return q

    def blocked(self, ip):
        with self.lock:
            return len(self._trim(ip, time.monotonic())) >= self.limit

    def fail(self, ip):
        with self.lock:
            self._trim(ip, time.monotonic()).append(time.monotonic())


limiter = IpLimiter()


@app.middleware("http")
async def guard(request, call_next):
    if request.headers.get("host", "").lower() not in allowed_hosts():
        response = Response("Host không hợp lệ", status_code=421, media_type="text/plain; charset=utf-8")
    else:
        response = await call_next(request)
    for name, value in HEADERS.items():
        response.headers[name] = value
    return response


FORM_LIMIT = 4096


async def read_form(request):
    """application/x-www-form-urlencoded only, at most FORM_LIMIT bytes (no multipart dependency); {} otherwise."""
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/x-www-form-urlencoded":
        return {}
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > FORM_LIMIT:
            return {}
    try:
        fields = parse_qs(body.decode("utf-8"), keep_blank_values=True, max_num_fields=10)
    except (UnicodeDecodeError, ValueError):
        return {}
    return {k: v[0] for k, v in fields.items() if len(v) == 1}


def page(title, body, status=200):
    doc = f"""<!doctype html><html lang="vi"><head><meta charset="utf-8"><title>{html.escape(title)} – Quản trị ONE</title>
<meta name="viewport" content="width=device-width, initial-scale=1"><style>
body{{font-family:system-ui,sans-serif;margin:2rem auto;max-width:72rem;padding:0 1rem;color:#1d1d1f}}
table{{border-collapse:collapse;width:100%}}th,td{{border-bottom:1px solid #ddd;padding:.4rem .5rem;text-align:left}}
label{{display:block;margin:.6rem 0}}input{{font:inherit;padding:.3rem}}.err{{color:#b00020}}.muted{{color:#666}}
header{{display:flex;justify-content:space-between;align-items:center}}
</style></head><body>{body}</body></html>"""
    return HTMLResponse(doc, status_code=status)


def unavailable():
    return page("Chưa cấu hình", "<h1>Trang quản trị chưa bật</h1><p>Thiếu ADMIN_DATABASE_URL hoặc "
                "ONE_PLATFORM_TOTP_KEY (xem docs/ONBOARDING.md).</p>", status=503)


def current_admin(request):
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token or len(token) > 200:
        return None, None
    with engine().begin() as c:
        row = c.execute(text("SELECT * FROM platform_session_lookup(:h)"), {"h": digest(token)}).mappings().first()
    return (dict(row), token) if row else (None, None)


def login_form(token, error=None, status=200):
    message = f'<p class="err">{html.escape(error)}</p>' if error else ""
    response = page("Đăng nhập", f"""<h1>Quản trị nền tảng ONE</h1>{message}
<form method="post" action="/login" autocomplete="off">
<input type="hidden" name="csrf" value="{csrf_for(token)}">
<label>Email <input name="email" type="email" required maxlength="254" autocomplete="username"></label>
<label>Mật khẩu <input name="password" type="password" required maxlength="200" autocomplete="current-password"></label>
<label>Mã 6 số (ứng dụng xác thực) <input name="code" inputmode="numeric" pattern="[0-9]{{6}}" required maxlength="6"
 autocomplete="one-time-code"></label>
<button type="submit">Đăng nhập</button></form>""", status=status)
    response.set_cookie(LOGIN_COOKIE, token, max_age=900, httponly=True, samesite="strict", path="/login")
    return response


@app.get("/healthz")
def healthz():
    return JSONResponse({"status": "ok"})


@app.get("/login")
def login_page(request: Request):
    if engine() is None:
        return unavailable()
    return login_form(secrets.token_urlsafe(32))


@app.post("/login")
async def login(request: Request):
    if engine() is None:
        return unavailable()
    data = await read_form(request)
    return login_submit(request, data.get("email", "")[:254], data.get("password", "")[:200],
                        data.get("code", "")[:12], data.get("csrf", ""))


def login_submit(request, email, password, code, csrf):
    pending = request.cookies.get(LOGIN_COOKIE, "")
    if not pending or len(pending) > 200 or not hmac.compare_digest(csrf_for(pending), csrf):
        return login_form(secrets.token_urlsafe(32), "Phiên đăng nhập hết hạn, nhập lại.", status=403)
    ip = request.client.host if request.client else "?"
    fresh = secrets.token_urlsafe(32)
    if limiter.blocked(ip):
        return login_form(fresh, "Sai quá nhiều lần, thử lại sau 15 phút.", status=429)
    try:
        key = platform_auth.key_from_env()
    except platform_auth.PlatformAuthError:
        return unavailable()
    with engine().begin() as c:
        row = c.execute(text("SELECT * FROM platform_login_lookup(:e)"), {"e": email}).mappings().first()
    try:
        password_ok = hasher.verify(row["password_hash"] if row else DUMMY_HASH, password)
    except Argon2Error:
        password_ok = False
    step = None
    if row and password_ok:
        try:
            step = platform_auth.matched_step(platform_auth.open_secret(key, row["admin_id"], row["totp_ciphertext"]),
                                              code.strip())
        except platform_auth.PlatformAuthError:
            logger.error("platform_totp_unreadable")
    token = secrets.token_urlsafe(32)
    if step is not None:
        try:
            with engine().begin() as c:
                c.execute(text("SELECT platform_session_issue(:h, :a, :s)"),
                          {"h": digest(token), "a": row["admin_id"], "s": step})
        except DBAPIError as exc:
            if "platform:" not in str(exc.orig):
                raise
            step = None  # code already used, out of time, or the admin was locked meanwhile
    if step is None:
        limiter.fail(ip)
        if row:
            with engine().begin() as c:
                c.execute(text("SELECT platform_login_failed(:a)"), {"a": row["admin_id"]})
        return login_form(fresh, "Email, mật khẩu hoặc mã không đúng (mỗi mã chỉ dùng một lần).", status=401)
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(SESSION_COOKIE, token, max_age=3600, httponly=True, samesite="strict", path="/")
    response.delete_cookie(LOGIN_COOKIE, path="/login")
    return response


@app.post("/logout")
async def logout(request: Request):
    if engine() is None:
        return unavailable()
    csrf = (await read_form(request)).get("csrf", "")
    return logout_submit(request, csrf)


def logout_submit(request, csrf):
    admin, token = current_admin(request)
    if admin is None:
        return RedirectResponse("/login", status_code=303)
    if not hmac.compare_digest(csrf_for(token), csrf):
        return page("Lỗi", "<p class=\"err\">Yêu cầu không hợp lệ.</p>", status=403)
    with engine().begin() as c:
        c.execute(text("SELECT platform_session_revoke(:h)"), {"h": digest(token)})
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


STATUS = {"active": "Đang dùng", "suspended": "Tạm ngưng"}


VN = ZoneInfo("Asia/Ho_Chi_Minh")


def when(value):
    return value.astimezone(VN).strftime("%d/%m/%Y %H:%M") if value else "—"


@app.get("/")
def organizations(request: Request):
    if engine() is None:
        return unavailable()
    admin, token = current_admin(request)
    if admin is None:
        return RedirectResponse("/login", status_code=303)
    with engine().begin() as c:
        rows = c.execute(text("SELECT * FROM platform_org_list(:h)"), {"h": digest(token)}).mappings().all()
    body = "".join(
        f"<tr><td>{html.escape(r['name'])}</td><td><code>{html.escape(r['slug'])}</code></td>"
        f"<td>{html.escape('Đã xóa' if r['deleted_at'] else STATUS.get(r['status'], r['status']))}</td>"
        f"<td>{when(r['created_at'])}</td><td>{r['members']}</td><td>{r['owners']}</td><td>{when(r['last_login_at'])}</td></tr>"
        for r in rows) or '<tr><td colspan="7" class="muted">Chưa có tổ chức nào.</td></tr>'
    return page("Tổ chức", f"""<header><h1>Tổ chức khách hàng ({len(rows)})</h1>
<form method="post" action="/logout"><span class="muted">{html.escape(admin['display_name'])} ·
phiên đến {when(admin['expires_at'])} </span><input type="hidden" name="csrf" value="{csrf_for(token)}">
<button type="submit">Đăng xuất</button></form></header>
<table><thead><tr><th>Tên</th><th>Mã</th><th>Trạng thái</th><th>Ngày tạo</th><th>Người dùng</th><th>Chủ</th>
<th>Đăng nhập gần nhất</th></tr></thead><tbody>{body}</tbody></table>
<p class="muted">Giờ Việt Nam. Tạo, sửa, tạm ngưng và đặt lại mật khẩu chủ có ở bản sau.</p>""")

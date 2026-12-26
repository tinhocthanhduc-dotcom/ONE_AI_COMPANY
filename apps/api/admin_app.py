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
import json
import logging
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
import zlib
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from urllib.parse import parse_qs
from uuid import UUID
from zoneinfo import ZoneInfo

import backup
import onboard
import plans
import platform_auth
import restore_org
import tenant_tables
from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error
from fastapi import FastAPI, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DataError, DBAPIError, IntegrityError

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
        fields = parse_qs(body.decode("utf-8"), keep_blank_values=True, max_num_fields=12)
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


ERRORS = {
    "platform:email_taken": "Email này đã có tài khoản ONE.",
    "platform:slug_taken": "Mã tổ chức này đã có.",
    "platform:daily_limit": "Đã đạt giới hạn thao tác trong 24 giờ, thử lại sau.",
    "platform:confirm": "Mã tổ chức gõ lại không khớp.",
    "platform:not_found": "Không thấy tổ chức (hoặc đã bị xóa).",
    "platform:not_owner": "Người này không còn là chủ đang hoạt động của tổ chức.",
    "platform:shared_user": "Người này thuộc thêm tổ chức khác, không đặt lại ở đây được.",
    "platform:totp_reused": "Mã 6 số đã dùng rồi, đợi mã mới.",
    "platform:totp_step": "Mã 6 số đã hết hạn, nhập mã mới.",
    "platform:backup_not_started": "Phiên sao lưu đã hết hạn, bấm sao lưu lại.",
    "platform:backup_first": "Chưa có bản sao lưu mới của tổ chức này.",
    "platform:has_ledger": "Tổ chức có sổ cái tiền (hóa đơn, thu, chi, vốn) của ONE: không làm sạch hay xóa được.",
    "platform:client_active": "ONE còn gói đang tính tiền tổ chức này: kết thúc gói trong sổ cái trước.",
    "platform:reset_blocked": "Làm sạch bị chặn do ràng buộc dữ liệu; chưa xóa gì.",
    "platform:invalid plan": "Gói hoặc số mua thêm không hợp lệ.",
    "platform:purge_wait": "Chưa đủ 30 ngày kể từ lúc xóa: chưa xóa hẳn được.",
    "platform:purge_blocked": "Xóa hẳn bị chặn do ràng buộc dữ liệu; chưa xóa gì.",
}


def db_error(exc):
    """The Vietnamese message of a platform:* refusal from a platform function, or None for any other error."""
    message = str(getattr(exc, "orig", exc)).splitlines()[0]
    for code, text_vi in ERRORS.items():
        if message.startswith(code):
            return text_vi
    return "Dữ liệu không hợp lệ." if message.startswith("platform:invalid") else None


def signed_in(request):
    """(admin, token) of a live platform session, or (None, redirect/503 response)."""
    if engine() is None:
        return None, unavailable()
    admin, token = current_admin(request)
    if admin is None:
        return None, RedirectResponse("/login", status_code=303)
    return admin, token


def bad_request():
    return page("Lỗi", '<p class="err">Yêu cầu không hợp lệ (phiên hoặc form đã cũ). <a href="/">Về danh sách</a></p>', 403)


def header(admin, token):
    return f"""<header><h1><a href="/">Quản trị ONE</a></h1>
<form method="post" action="/logout"><span class="muted">{html.escape(admin['display_name'])} ·
phiên đến {when(admin['expires_at'])} </span><input type="hidden" name="csrf" value="{csrf_for(token)}">
<button type="submit">Đăng xuất</button></form></header>"""


def org_rows(token):
    with engine().begin() as c:
        return c.execute(text("SELECT * FROM platform_org_list(:h)"), {"h": digest(token)}).mappings().all()


@app.get("/")
def organizations(request: Request):
    admin, token = signed_in(request)
    if admin is None:
        return token
    rows = org_rows(token)
    body = "".join(
        f"<tr><td><a href=\"/org/{r['id']}\">{html.escape(r['name'])}</a></td><td><code>{html.escape(r['slug'])}</code></td>"
        f"<td>{html.escape('Đã xóa' if r['deleted_at'] else STATUS.get(r['status'], r['status']))}</td>"
        f"<td>{when(r['created_at'])}</td><td>{r['members']}</td><td>{r['owners']}</td><td>{when(r['last_login_at'])}</td></tr>"
        for r in rows) or '<tr><td colspan="7" class="muted">Chưa có tổ chức nào.</td></tr>'
    return page("Tổ chức", f"""{header(admin, token)}<h2>Tổ chức khách hàng ({len(rows)})</h2>
<p><a href="/org/new">+ Tạo tổ chức mới</a> · <a href="/org/from-backup">Khôi phục từ file sao lưu</a></p>
<table><thead><tr><th>Tên</th><th>Mã</th><th>Trạng thái</th><th>Ngày tạo</th><th>Người dùng</th><th>Chủ</th>
<th>Đăng nhập gần nhất</th></tr></thead><tbody>{body}</tbody></table>
<p class="muted">Giờ Việt Nam. Bấm tên để sửa, tạm ngưng hoặc đặt lại mật khẩu chủ.</p>""")


SALES_LABELS = {"": "Bán thông thường (cửa hàng, web, sàn)", "marketplace": "Chỉ bán trên sàn (Shopee/TikTok Shop)"}


def plan_options(chosen):
    names = {"": "Không giới hạn (không theo gói)", **{k: p["name"] for k, p in plans.PLANS.items()}}
    return "".join(f'<option value="{k}"{" selected" if k == chosen else ""}>{html.escape(n)}</option>' for k, n in names.items())


def new_org_form(admin, token, values=None, error=None, status=200):
    v = {k: html.escape(str(x)) for k, x in (values or {}).items()}
    options = "".join(f'<option value="{html.escape(k)}"{" selected" if (values or {}).get("sales_model", "") == k else ""}>'
                      f"{html.escape(label)}</option>" for k, label in SALES_LABELS.items()
                      if k in onboard.business_profile.SALES_MODELS)
    message = f'<p class="err">{html.escape(error)}</p>' if error else ""
    return page("Tạo tổ chức", f"""{header(admin, token)}<h2>Tạo tổ chức mới</h2>{message}
<form method="post" action="/org/new" autocomplete="off"><input type="hidden" name="csrf" value="{csrf_for(token)}">
<label>Tên tổ chức <input name="org_name" required maxlength="200" value="{v.get('org_name', '')}"></label>
<label>Mã (để trống = tự tạo từ tên; a-z, 0-9, -) <input name="slug" maxlength="40" value="{v.get('slug', '')}"></label>
<label>Email chủ <input name="owner_email" type="email" required maxlength="254" value="{v.get('owner_email', '')}"></label>
<label>Tên chủ <input name="owner_name" maxlength="200" value="{v.get('owner_name', '')}"></label>
<label>Gói <select name="plan">{plan_options((values or {}).get("plan", ""))}</select></label>
<label>Ngân sách model mỗi tháng (đồng; để trống = theo gói, 0 = agent chưa chạy) <input name="monthly_vnd" inputmode="numeric"
 maxlength="10" value="{v.get('monthly_vnd', '')}"></label>
<label>Cách bán hàng <select name="sales_model">{options}</select></label>
<button type="submit">Tạo</button></form>
<p class="muted">Mật khẩu chủ do hệ thống tạo và chỉ hiện một lần sau khi tạo.</p>""", status=status)


@app.get("/org/new")
def org_new_page(request: Request):
    admin, token = signed_in(request)
    if admin is None:
        return token
    return new_org_form(admin, token)


@app.post("/org/new")
async def org_new(request: Request):
    admin, token = signed_in(request)
    if admin is None:
        return token
    data = await read_form(request)
    if not hmac.compare_digest(csrf_for(token), data.get("csrf", "")):
        return bad_request()
    values = {k: data.get(k, "")[:300] for k in ("org_name", "slug", "owner_email", "owner_name", "monthly_vnd", "sales_model", "plan")}
    plan = values["plan"] or None
    if plan is not None and plan not in plans.PLANS:
        return bad_request()
    password = new_owner_password()
    try:
        typed = values["monthly_vnd"].replace(".", "").replace(",", "").strip()
        monthly = int(typed) if typed else plans.PLANS[plan]["monthly_vnd"] if plan else 0
    except ValueError:
        return new_org_form(admin, token, values, "Ngân sách phải là số nguyên.", 422)
    try:
        req = onboard.validate(onboard.Request(org_name=values["org_name"], owner_email=values["owner_email"],
                                               password=password, slug=values["slug"] or None,
                                               owner_name=values["owner_name"] or None, monthly_vnd=monthly,
                                               sales_model=values["sales_model"]))
    except onboard.OnboardError as exc:
        return new_org_form(admin, token, values, f"Không hợp lệ: {str(exc).split(':')[0]}", 422)
    policy, profile = onboard.documents(req)
    try:
        with engine().begin() as c:
            row = c.execute(text("""SELECT * FROM platform_org_create(:h, :name, :slug, :email, :owner, :hash, :monthly,
                CAST(:policy AS jsonb), CAST(:profile AS jsonb), CAST(:roles AS text[]))"""),
                {"h": digest(token), "name": req.org_name, "slug": req.slug, "email": req.owner_email,
                 "owner": req.owner_name, "hash": hasher.hash(password), "monthly": req.monthly_vnd,
                 "policy": json.dumps({**policy, "created_via": "platform_admin"}, ensure_ascii=False),
                 "profile": json.dumps(profile, ensure_ascii=False), "roles": list(plans.ROLES.get(plan, onboard.ROLES))}).one()
            if plan is not None:
                c.execute(text("SELECT platform_org_set_plan(:h, :o, :p, 0, 0)"),
                          {"h": digest(token), "o": row.new_organization_id, "p": plan})
    except DBAPIError as exc:
        message = db_error(exc)
        if message is None:
            raise
        return new_org_form(admin, token, values, message, 409)
    return page("Đã tạo", f"""{header(admin, token)}<h2>Đã tạo tổ chức {html.escape(req.org_name)}</h2>
<p>Mã: <code>{html.escape(req.slug)}</code> · Chủ: {html.escape(req.owner_email)}</p>
<p><strong>Mật khẩu chủ (chỉ hiện lần này, chép gửi khách qua kênh riêng):</strong></p>
<p><code style="font-size:1.4rem">{html.escape(password)}</code></p>
<p class="muted">Ngân sách {req.monthly_vnd:,} đ/tháng cho tổ chức và mỗi agent. Khách đổi mật khẩu sau khi đăng nhập.</p>
<p><a href="/org/{row.new_organization_id}">Xem tổ chức</a> · <a href="/">Về danh sách</a></p>""")


PASSWORD_ALPHABET = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/l/I


def new_owner_password(length=16):
    """ADR-0008 D7: 16 random characters, shown once, never stored or logged in clear."""
    return "".join(secrets.choice(PASSWORD_ALPHABET) for _ in range(length))


def find_org(token, org_id):
    return next((r for r in org_rows(token) if str(r["id"]) == org_id), None)


def org_page(admin, token, org, notice=None, error=None, status=200):
    flash = (f'<p class="err">{html.escape(error)}</p>' if error else "") + \
            (f"<p><strong>{html.escape(notice)}</strong></p>" if notice else "")
    target = "suspended" if org["status"] == "active" else "active"
    verb = "Tạm ngưng" if target == "suspended" else "Mở lại"
    explain = ("Khách vẫn đăng nhập và xem được, nhưng mọi thao tác ghi, agent, lịch chạy và tin gửi đi đều dừng."
               if target == "suspended" else "Khách dùng lại bình thường, lịch chạy tiếp từ lần sau.")
    csrf = csrf_for(token)
    deleted = org["deleted_at"] is not None
    actions = deleted_section(org, csrf) if deleted else f"""
<h3>Đổi tên</h3><form method="post" action="/org/{org['id']}/rename"><input type="hidden" name="csrf" value="{csrf}">
<input name="name" required maxlength="200" value="{html.escape(org['name'])}"> <button type="submit">Lưu</button></form>
<h3>{verb}</h3><p>{explain}</p>
<form method="post" action="/org/{org['id']}/status"><input type="hidden" name="csrf" value="{csrf}">
<input type="hidden" name="status" value="{target}">
<label>Gõ lại mã <code>{html.escape(org['slug'])}</code> để xác nhận <input name="slug" required maxlength="40"
 autocomplete="off"></label><button type="submit">{verb}</button></form>""" + plan_section(token, org, csrf) + owners_section(token, org, csrf)
    return page(org["name"], f"""{header(admin, token)}<h2>{html.escape(org['name'])}</h2>{flash}
<p>Mã <code>{html.escape(org['slug'])}</code> · {html.escape('Đã xóa' if deleted else STATUS.get(org['status'], org['status']))}
 · tạo {when(org['created_at'])} · {org['members']} người dùng, {org['owners']} chủ</p>{actions}
{backups_section(org, csrf)}{reset_section(org, csrf) + delete_section(org, csrf) if not deleted else ""}<p><a href="/">Về danh sách</a></p>""", status=status)


def plan_section(token, org, csrf):
    with engine().begin() as c:
        p = c.execute(text("SELECT * FROM platform_org_plan(:h, :o)"), {"h": digest(token), "o": org["id"]}).mappings().one()
    limits = plans.PLANS.get(p["plan"])
    over = [] if limits is None else [
        f"{label} đang có {have}, gói cho {limits[key]}" for key, label, have in
        (("agents", "Agent", p["active_agents"]), ("users", "Người dùng", org["members"])) if have > limits[key]]
    warn = f'<p class="err">{html.escape("; ".join(over))}. Cái đang có vẫn chạy, chỉ không thêm được.</p>' if over else ""
    return f"""<h3>Gói</h3><p>Gói chặn việc thêm agent, nguồn dữ liệu, người dùng và số lượt agent chạy trong tháng.
Đổi gói ở đây không đổi hóa đơn: ghi gói tính tiền ở Sổ cái ONE.</p>{warn}
<form method="post" action="/org/{org['id']}/plan"><input type="hidden" name="csrf" value="{csrf}">
<label>Gói <select name="plan">{plan_options(p['plan'] or "")}</select></label>
<label>Lượt chạy mua thêm mỗi tháng <input name="extra_runs" inputmode="numeric" maxlength="6" value="{p['more_runs']}"></label>
<label>Nguồn dữ liệu mua thêm <input name="extra_sources" inputmode="numeric" maxlength="3" value="{p['more_sources']}"></label>
<button type="submit">Lưu gói</button></form>"""


def owners_section(token, org, csrf):
    with engine().begin() as c:
        owners = c.execute(text("SELECT * FROM platform_org_owners(:h, :o)"),
                           {"h": digest(token), "o": org["id"]}).mappings().all()
    rows = []
    for o in owners:
        who = f"{html.escape(o['display_name'])} &lt;{html.escape(o['email'])}&gt;"
        if o["other_orgs"]:
            rows.append(f"<li>{who}: thuộc thêm {o['other_orgs']} tổ chức khác, không đặt lại ở đây được.</li>")
            continue
        rows.append(f"""<li>{who}<form method="post" action="/org/{org['id']}/owner-password" autocomplete="off">
<input type="hidden" name="csrf" value="{csrf}"><input type="hidden" name="user_id" value="{o['user_id']}">
<label>Gõ lại mã <code>{html.escape(org['slug'])}</code> <input name="slug" required maxlength="40"></label>
<label>Mã 6 số mới trên ứng dụng xác thực <input name="code" inputmode="numeric" pattern="[0-9]{{6}}" required
 maxlength="6"></label><button type="submit">Đặt lại mật khẩu</button></form></li>""")
    body = "".join(rows) or '<li class="muted">Không có chủ đang hoạt động.</li>'
    return f"""<h3>Đặt lại mật khẩu chủ</h3><p>Hệ thống tạo mật khẩu mới, hiện một lần; người đó bị đăng xuất mọi
nơi. Mỗi mã 6 số chỉ dùng được một lần (đăng nhập hoặc một lần đặt lại).</p><ul>{body}</ul>"""


def totp_step(admin, data):
    """The TOTP step of the signed-in admin's fresh code (D6), or None (counted as a failed sign-in). The database
    checks the step again (newer than the last one used, within one step of its clock). PlatformAuthError: no key."""
    key = platform_auth.key_from_env()
    with engine().begin() as c:
        row = c.execute(text("SELECT * FROM platform_login_lookup(:e)"), {"e": admin["email"]}).mappings().first()
    step = None
    if row and row["admin_id"] == admin["admin_id"]:
        try:
            step = platform_auth.matched_step(platform_auth.open_secret(key, row["admin_id"], row["totp_ciphertext"]),
                                              data.get("code", "").strip()[:12])
        except platform_auth.PlatformAuthError:
            logger.error("platform_totp_unreadable")
    if step is None:
        with engine().begin() as c:
            c.execute(text("SELECT platform_login_failed(:a)"), {"a": admin["admin_id"]})
    return step


@app.post("/org/{org_id}/owner-password")
async def owner_password(request: Request, org_id: str):
    admin, token = signed_in(request)
    if admin is None:
        return token
    data = await read_form(request)
    if not hmac.compare_digest(csrf_for(token), data.get("csrf", "")):
        return bad_request()
    org = find_org(token, org_id)
    if org is None:
        return page("Không thấy", f'{header(admin, token)}<p class="err">{ERRORS["platform:not_found"]}</p>', 404)
    try:
        user_id = str(UUID(data.get("user_id", "")[:40]))
    except ValueError:
        return bad_request()
    try:
        step = totp_step(admin, data)
    except platform_auth.PlatformAuthError:
        return unavailable()
    if step is None:
        return org_page(admin, token, org, error="Mã 6 số không đúng.", status=401)
    password = new_owner_password()
    try:
        with engine().begin() as c:
            c.execute(text("SELECT platform_owner_password_set(:h, :o, CAST(:u AS uuid), :s, :step, :hash)"),
                      {"h": digest(token), "o": org["id"], "u": user_id,
                       "s": data.get("slug", "").strip().lower()[:60], "step": step, "hash": hasher.hash(password)})
    except DBAPIError as exc:
        message = db_error(exc)
        if message is None:
            raise
        return org_page(admin, token, org, error=message, status=409)
    return page("Mật khẩu mới", f"""{header(admin, token)}<h2>Đã đặt lại mật khẩu chủ của {html.escape(org['name'])}</h2>
<p><strong>Mật khẩu mới (chỉ hiện lần này, chép gửi chủ qua kênh riêng):</strong></p>
<p><code style="font-size:1.4rem">{html.escape(password)}</code></p>
<p class="muted">Người đó đã bị đăng xuất mọi nơi.</p><p><a href="/org/{org['id']}">Về tổ chức</a></p>""")


@app.get("/org/from-backup")
def org_from_backup_page(request: Request):
    admin, token = signed_in(request)
    return token if admin is None else restore_page(admin, token)


@app.get("/org/{org_id}")
def org_detail(request: Request, org_id: str):
    admin, token = signed_in(request)
    if admin is None:
        return token
    org = find_org(token, org_id)
    if org is None:
        return page("Không thấy", f'{header(admin, token)}<p class="err">{ERRORS["platform:not_found"]}</p>', 404)
    return org_page(admin, token, org)


async def org_action(request, org_id, call, notice):
    admin, token = signed_in(request)
    if admin is None:
        return token
    data = await read_form(request)
    if not hmac.compare_digest(csrf_for(token), data.get("csrf", "")):
        return bad_request()
    org = find_org(token, org_id)
    if org is None:
        return page("Không thấy", f'{header(admin, token)}<p class="err">{ERRORS["platform:not_found"]}</p>', 404)
    try:
        with engine().begin() as c:
            call(c, digest(token), org["id"], data)
    except DBAPIError as exc:
        message = db_error(exc)
        if message is None:
            raise
        return org_page(admin, token, org, error=message, status=409)
    return org_page(admin, token, find_org(token, org_id), notice=notice)


@app.post("/org/{org_id}/rename")
async def org_rename(request: Request, org_id: str):
    def call(c, h, org, data):
        c.execute(text("SELECT platform_org_rename(:h, :o, :n)"),
                  {"h": h, "o": org, "n": " ".join(data.get("name", "").split())[:300]})
    return await org_action(request, org_id, call, "Đã đổi tên.")


@app.post("/org/{org_id}/status")
async def org_status(request: Request, org_id: str):
    def call(c, h, org, data):
        c.execute(text("SELECT platform_org_set_status(:h, :o, :s, :t)"),
                  {"h": h, "o": org, "s": data.get("status", ""), "t": data.get("slug", "").strip().lower()[:60]})
    return await org_action(request, org_id, call, "Đã cập nhật trạng thái.")


@app.post("/org/{org_id}/plan")
async def org_plan(request: Request, org_id: str):
    def number(value):
        value = value.strip() or "0"
        return int(value) if value.isascii() and value.isdigit() and len(value) <= 6 else -1  # refused by the database

    def call(c, h, org, data):
        c.execute(text("SELECT platform_org_set_plan(:h, :o, :p, :r, :s)"),
                  {"h": h, "o": org, "p": data.get("plan", "")[:20] or None, "r": number(data.get("extra_runs", "")),
                   "s": number(data.get("extra_sources", ""))})
    return await org_action(request, org_id, call, "Đã lưu gói.")


# ONE-176 (ADR-0008 D8): encrypted backup of one organization, written under BACKUP_DIR/<organization id>/.
KEEP_BACKUPS = 10
BACKUP_NAME = re.compile(r"^[a-z0-9-]{1,60}-\d{8}-\d{6}-[0-9a-f]{8}\.onebk$")
# Never in a backup (D8): passwords, sessions, platform tables; erased marketplace recipients (review #355).
NOT_BACKED_UP = frozenset({"user_credentials", "sessions", "biz_order_recipients"})


def backup_tables():
    tables = set().union(*(t for name, t in tenant_tables.GROUPS.items() if name != "platform")) - NOT_BACKED_UP
    return ["organizations", "users"] + sorted(tables - {"organizations", "users"})


def backup_dir(org_id):
    return os.path.join(os.environ.get("BACKUP_DIR", "/backups"), str(UUID(str(org_id))))


def backup_files(org_id):
    folder = backup_dir(org_id)
    try:
        names = [n for n in os.listdir(folder) if BACKUP_NAME.match(n)]
    except FileNotFoundError:
        return []
    return sorted(names, reverse=True)


def backups_section(org, csrf):
    files = backup_files(org["id"])
    rows = "".join(
        f'<li><a href="/org/{org["id"]}/backups/{html.escape(n)}">{html.escape(n)}</a> '
        f'<span class="muted">({os.path.getsize(os.path.join(backup_dir(org["id"]), n)):,} byte)</span></li>'
        for n in files) or '<li class="muted">Chưa có bản sao lưu.</li>'
    return f"""<h3>Sao lưu</h3><p>File mã hóa bằng khóa công khai: máy chủ không mở được, chỉ khóa riêng anh giữ ngoài máy
mở được (<code>python backup.py open</code>). Không chứa mật khẩu, phiên đăng nhập. Giữ {KEEP_BACKUPS} bản gần nhất.</p>
<form method="post" action="/org/{org['id']}/backup"><input type="hidden" name="csrf" value="{csrf}">
<button type="submit">Sao lưu ngay</button></form><ul>{rows}</ul>"""


def write_backup(token, org_id, public_key):
    """Write one encrypted backup; returns the file name. Rows stream table by table, never all in memory."""
    with engine().begin() as c:
        begin = c.execute(text("SELECT * FROM platform_backup_begin(:h, :o)"), {"h": digest(token), "o": org_id}).one()
    folder = backup_dir(org_id)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    name = f"{begin.slug[:60]}-{stamp}-{str(begin.backup_id)[:8]}.onebk"
    path = os.path.join(folder, name)
    partial = path + ".part"
    counts = {}
    tables = backup_tables()
    try:
        fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as out:
            writer = backup.Writer(out, public_key, org_id, begin.backup_id)
            writer.line({"format": backup.FORMAT, "organization_id": str(org_id), "slug": begin.slug,
                         "backup_id": str(begin.backup_id), "created_at": stamp, "tables": tables,
                         "key_id": backup.key_id(public_key)})
            # One REPEATABLE READ transaction for every table: the backup is one point in time (review #373 Info).
            with engine().connect().execution_options(isolation_level="REPEATABLE READ") as c, c.begin():
                for table in tables:
                    n = 0
                    result = c.execution_options(stream_results=True, yield_per=500).execute(
                        text("SELECT * FROM platform_backup_rows(:h, :o, :t) AS r(row)"),
                        {"h": digest(token), "o": org_id, "t": table})
                    for (row,) in result:
                        writer.line({"t": table, "r": row})
                        n += 1
                    counts[table] = n
            writer.line({"end": True, "rows": counts})
            writer.close()
            out.flush()
            os.fsync(out.fileno())
        os.replace(partial, path)
    finally:
        if os.path.exists(partial):
            os.remove(partial)
    for old in backup_files(org_id)[KEEP_BACKUPS:]:
        os.remove(os.path.join(folder, old))
    logger.info("platform_backup_written")
    return name, sum(counts.values())


@app.post("/org/{org_id}/backup")
async def org_backup(request: Request, org_id: str):
    admin, token = signed_in(request)
    if admin is None:
        return token
    data = await read_form(request)
    if not hmac.compare_digest(csrf_for(token), data.get("csrf", "")):
        return bad_request()
    org = find_org(token, org_id)
    if org is None:
        return page("Không thấy", f'{header(admin, token)}<p class="err">{ERRORS["platform:not_found"]}</p>', 404)
    try:
        public_key = backup.public_key_from_env()
    except backup.BackupError:
        return org_page(admin, token, org, error="Chưa cấu hình ONE_BACKUP_PUBLIC_KEY (xem docs/ONBOARDING.md).", status=503)
    try:
        name, rows = write_backup(token, org["id"], public_key)
    except DBAPIError as exc:
        message = db_error(exc)
        if message is None:
            raise
        return org_page(admin, token, org, error=message, status=409)
    return org_page(admin, token, org, notice=f"Đã sao lưu {rows:,} dòng vào {name}.")


@app.get("/org/{org_id}/backups/{name}")
def org_backup_download(request: Request, org_id: str, name: str):
    admin, token = signed_in(request)
    if admin is None:
        return token
    org = find_org(token, org_id)
    if org is None or not BACKUP_NAME.match(name) or name not in backup_files(org["id"]):
        return page("Không thấy", f'{header(admin, token)}<p class="err">Không thấy file.</p>', 404)
    logger.info("platform_backup_downloaded")
    return FileResponse(os.path.join(backup_dir(org["id"]), name), media_type="application/octet-stream", filename=name)


# ONE-233 (DATA-CONTRACT §157): a new, suspended organization from a backup file and the code that opens that file.
RESTORE_LIMIT = 200 * 1024 * 1024


async def read_file_form(request, folder):
    """({fields}, open file or None) of one multipart form: small text fields, then one file, written to disk as it comes."""
    kind, _, rest = request.headers.get("content-type", "").partition(";")
    match = re.fullmatch(r'\s*boundary="?([A-Za-z0-9\'()+_,./:=?-]{1,70})"?\s*', rest)
    if kind.strip() != "multipart/form-data" or not match:
        return {}, None
    mark = b"\r\n--" + match[1].encode()
    fields, out, head, buffer, size = {}, None, None, b"\r\n", 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > RESTORE_LIMIT:
            return {}, None
        buffer += chunk
        while True:
            if head is None:  # before a part: skip to its headers
                start, end = buffer.find(mark), buffer.find(b"\r\n\r\n")
                if start < 0 or end < start:
                    if len(buffer) > FORM_LIMIT:
                        return {}, None
                    break
                name = re.search(rb'name="([a-z_]{1,20})"', buffer[start:end])
                head = name[1].decode() if name else ""
                buffer = buffer[end + 4:]
                if head == "file" and out is None:
                    out = tempfile.TemporaryFile(dir=folder)  # noqa: SIM115 (the caller closes it)
            stop = buffer.find(mark)
            if head == "file":
                keep = len(buffer) - len(mark) if stop < 0 else stop
                if keep > 0:
                    out.write(buffer[:keep])
                    buffer = buffer[keep:]
            elif stop >= 0:
                fields[head] = buffer[:stop].decode("utf-8", "replace")
                buffer = buffer[stop:]
            elif len(buffer) > FORM_LIMIT:
                return {}, None
            if stop < 0:
                break
            head = None
    if out is not None:
        out.seek(0)
    return fields, out


def restore_page(admin, token, slug="", error=None, status=200):
    message = f'<p class="err">{html.escape(error)}</p>' if error else ""
    return page("Khôi phục từ file sao lưu", f"""{header(admin, token)}<h2>Khôi phục từ file sao lưu</h2>{message}
<p>Tạo một tổ chức <strong>mới, đang tạm ngưng</strong> với dữ liệu trong file. Tổ chức cũ (nếu còn) không đổi gì.</p>
<p>Trên máy tính giữ khóa riêng, chạy lệnh dưới để lấy mã mở file. Mã chỉ mở được đúng file đó; không đưa khóa riêng lên đây.</p>
<pre>python backup.py unlock khoa-sao-luu-one.txt ten-file.onebk</pre>
<form method="post" action="/org/from-backup" enctype="multipart/form-data" autocomplete="off">
<input type="hidden" name="csrf" value="{csrf_for(token)}">
<label>Mã tổ chức mới (a-z, 0-9, -) <input name="slug" required maxlength="40" value="{html.escape(slug)}"></label>
<label>Mã mở file <input name="unlock" type="password" required maxlength="1000"></label>
<label>Mã 6 số mới trên ứng dụng xác thực <input name="code" inputmode="numeric" pattern="[0-9]{{6}}" required maxlength="6"></label>
<label>File sao lưu (.onebk) <input name="file" type="file" accept=".onebk" required></label>
<button type="submit">Khôi phục thành tổ chức mới</button></form>
<p class="muted">Mọi kết nối, khóa app, lịch chạy, quy trình tự động đều tắt sẵn; tin đang chờ gửi bị hủy, để bản khôi phục
không nhắn trùng cho khách. Tối đa 3 lần mỗi 24 giờ.</p>""", status=status)


@app.post("/org/from-backup")
async def org_from_backup(request: Request):
    admin, token = signed_in(request)
    if admin is None:
        return token
    folder = os.environ.get("BACKUP_DIR", "/backups")
    os.makedirs(folder, mode=0o700, exist_ok=True)
    data, upload = await read_file_form(request, folder)
    if not hmac.compare_digest(csrf_for(token), data.get("csrf", "")) or upload is None:
        return bad_request()
    slug = data.get("slug", "").strip().lower()[:60]
    with upload:
        try:
            step = totp_step(admin, data)
        except platform_auth.PlatformAuthError:
            return unavailable()
        if step is None:
            return restore_page(admin, token, slug, "Mã 6 số không đúng.", 401)
        try:
            with engine().begin() as c:
                org, rows, dropped = restore_org.restore(c, digest(token), step, slug, data.get("unlock", ""), upload)
        except (backup.BackupError, KeyError, TypeError, ValueError, AttributeError, zlib.error) as exc:
            logger.warning("platform_restore_refused %s", type(exc).__name__)
            return restore_page(admin, token, slug, "Không mở được file: sai mã mở file, hoặc file hỏng. Chưa ghi gì.", 409)
        except DBAPIError as exc:
            message = db_error(exc)
            if getattr(exc.orig, "sqlstate", None) in ("55P03", "40P01"):  # lock timeout, deadlock
                message = "ONE đang bận ghi dữ liệu. Chưa ghi gì, thử lại sau một phút."
            if message is None and not isinstance(exc, (DataError, IntegrityError)):
                raise
            logger.warning("platform_restore_failed %s", getattr(getattr(exc.orig, "diag", None), "constraint_name", None))
            return restore_page(admin, token, slug, message or "Dữ liệu trong file thiếu hoặc không khớp phiên bản ONE này. Chưa ghi gì.", 409)
    logger.info("platform_org_from_backup")
    lost = f" Phiên bản này không còn chỗ cho: {'; '.join(dropped)}." if dropped else ""
    return org_page(admin, token, find_org(token, org), notice=f"Đã khôi phục {rows:,} dòng thành tổ chức mới, đang tạm ngưng."
                    f"{lost} Việc tiếp: đặt lại mật khẩu chủ, bấm Mở lại, rồi chủ nhập lại khóa của các nguồn, kênh gửi và app.")


# ONE-177 (ADR-0008 D9): reset = backup first, then empty the business data (tenant_tables.RESET) in the database.
def reset_section(org, csrf):
    return f"""<h3>Làm sạch dữ liệu</h3><p>Xóa dữ liệu kinh doanh của tổ chức (đơn, khách, Việc, báo giá, tin gửi đi,
số liệu đồng bộ…). Giữ: tổ chức, tài khoản, agent, chính sách, ngân sách, nguồn dữ liệu (lần đồng bộ sau kéo lại), lịch sử
việc của agent và nhật ký. Hệ thống <strong>tự sao lưu trước</strong>. Tối đa 2 lần mỗi 24 giờ.</p>
<form method="post" action="/org/{org['id']}/reset" autocomplete="off"><input type="hidden" name="csrf" value="{csrf}">
<label>Gõ lại mã <code>{html.escape(org['slug'])}</code> <input name="slug" required maxlength="40"></label>
<label>Mã 6 số mới trên ứng dụng xác thực <input name="code" inputmode="numeric" pattern="[0-9]{{6}}" required
 maxlength="6"></label><button type="submit">Sao lưu rồi làm sạch</button></form>"""


@app.post("/org/{org_id}/reset")
async def org_reset(request: Request, org_id: str):
    admin, token = signed_in(request)
    if admin is None:
        return token
    data = await read_form(request)
    if not hmac.compare_digest(csrf_for(token), data.get("csrf", "")):
        return bad_request()
    org = find_org(token, org_id)
    if org is None or org["deleted_at"] is not None:
        return page("Không thấy", f'{header(admin, token)}<p class="err">{ERRORS["platform:not_found"]}</p>', 404)
    typed = data.get("slug", "").strip().lower()[:60]
    if typed != org["slug"]:
        return org_page(admin, token, org, error=ERRORS["platform:confirm"], status=409)
    try:
        public_key = backup.public_key_from_env()
        step = totp_step(admin, data)
    except backup.BackupError:
        return org_page(admin, token, org, error="Chưa cấu hình ONE_BACKUP_PUBLIC_KEY: không sao lưu được nên không làm sạch.",
                        status=503)
    except platform_auth.PlatformAuthError:
        return unavailable()
    if step is None:
        return org_page(admin, token, org, error="Mã 6 số không đúng.", status=401)
    try:
        name, _ = write_backup(token, org["id"], public_key)
        with engine().begin() as c:
            rows = c.scalar(text("SELECT platform_org_reset(:h, :o, :s, :step)"),
                            {"h": digest(token), "o": org["id"], "s": typed, "step": step})
    except DBAPIError as exc:
        message = db_error(exc)
        if message is None:
            raise
        return org_page(admin, token, org, error=message, status=409)
    logger.info("platform_org_reset")
    return org_page(admin, token, org, notice=f"Đã sao lưu ({name}) rồi làm sạch {rows:,} dòng dữ liệu kinh doanh.")


# ONE-178 (ADR-0008 D5): delete (mark + suspend, backup first), restore, purge after 30 days.
PURGE_WAIT = timedelta(days=30)


def confirm_fields(org, with_code=True):
    code = ("""<label>Mã 6 số mới trên ứng dụng xác thực <input name="code" inputmode="numeric" pattern="[0-9]{6}"
 required maxlength="6"></label>""" if with_code else "")
    return f"""<label>Gõ lại mã <code>{html.escape(org['slug'])}</code> <input name="slug" required maxlength="40"></label>{code}"""


def delete_section(org, csrf):
    return f"""<h3>Xóa tổ chức</h3><p>Hệ thống <strong>tự sao lưu trước</strong>, rồi tạm ngưng và đánh dấu xóa: không ai đăng
nhập được, dữ liệu còn nguyên, khôi phục được. Sau 30 ngày mới xóa hẳn được. Tối đa 2 lần mỗi 24 giờ.</p>
<form method="post" action="/org/{org['id']}/delete" autocomplete="off"><input type="hidden" name="csrf" value="{csrf}">
{confirm_fields(org)}<button type="submit">Sao lưu rồi xóa</button></form>"""


def deleted_section(org, csrf):
    ready = org["deleted_at"] + PURGE_WAIT
    purge = (f"""<h3>Xóa hẳn</h3><p>Xóa vĩnh viễn mọi dữ liệu, nhật ký, tài khoản chỉ thuộc tổ chức này và <strong>cả các bản
sao lưu trên máy chủ</strong> (tải bản cần giữ về trước). Không hoàn tác được.</p>
<form method="post" action="/org/{org['id']}/purge" autocomplete="off"><input type="hidden" name="csrf" value="{csrf}">
{confirm_fields(org)}<button type="submit">Xóa hẳn</button></form>""" if datetime.now(UTC) >= ready else
             f"<p class=\"muted\">Xóa hẳn được từ {when(ready)}.</p>")
    return f"""<p class="err">Tổ chức đã bị xóa lúc {when(org['deleted_at'])} (đang tạm ngưng, dữ liệu còn nguyên).</p>
<h3>Khôi phục</h3><p>Bỏ đánh dấu xóa; tổ chức vẫn tạm ngưng tới khi anh bấm Mở lại.</p>
<form method="post" action="/org/{org['id']}/restore" autocomplete="off"><input type="hidden" name="csrf" value="{csrf}">
{confirm_fields(org, with_code=False)}<button type="submit">Khôi phục</button></form>{purge}"""


async def destructive(request, org_id, deleted):
    """(admin, token, org, data, step) after CSRF, slug and TOTP checks, or (None, response)."""
    admin, token = signed_in(request)
    if admin is None:
        return None, token
    data = await read_form(request)
    if not hmac.compare_digest(csrf_for(token), data.get("csrf", "")):
        return None, bad_request()
    org = find_org(token, org_id)
    if org is None or (org["deleted_at"] is not None) != deleted:
        return None, page("Không thấy", f'{header(admin, token)}<p class="err">{ERRORS["platform:not_found"]}</p>', 404)
    if data.get("slug", "").strip().lower()[:60] != org["slug"]:
        return None, org_page(admin, token, org, error=ERRORS["platform:confirm"], status=409)
    try:
        step = totp_step(admin, data)
    except platform_auth.PlatformAuthError:
        return None, unavailable()
    if step is None:
        return None, org_page(admin, token, org, error="Mã 6 số không đúng.", status=401)
    return (admin, token, org, step), None


@app.post("/org/{org_id}/delete")
async def org_delete(request: Request, org_id: str):
    try:
        public_key = backup.public_key_from_env()
    except backup.BackupError:
        public_key = None
    ok, response = await destructive(request, org_id, deleted=False)
    if ok is None:
        return response
    admin, token, org, step = ok
    if public_key is None:
        return org_page(admin, token, org, error="Chưa cấu hình ONE_BACKUP_PUBLIC_KEY: không sao lưu được nên không xóa.",
                        status=503)
    try:
        name, _ = write_backup(token, org["id"], public_key)
        with engine().begin() as c:
            c.execute(text("SELECT platform_org_delete(:h, :o, :s, :step)"),
                      {"h": digest(token), "o": org["id"], "s": org["slug"], "step": step})
    except DBAPIError as exc:
        message = db_error(exc)
        if message is None:
            raise
        return org_page(admin, token, org, error=message, status=409)
    logger.info("platform_org_deleted")
    return org_page(admin, token, find_org(token, org_id),
                    notice=f"Đã sao lưu ({name}) rồi xóa. Khôi phục được; xóa hẳn được sau 30 ngày.")


@app.post("/org/{org_id}/restore")
async def org_restore(request: Request, org_id: str):
    def call(c, h, org, data):
        c.execute(text("SELECT platform_org_restore(:h, :o, :s)"),
                  {"h": h, "o": org, "s": data.get("slug", "").strip().lower()[:60]})
    return await org_action(request, org_id, call, "Đã khôi phục. Tổ chức vẫn tạm ngưng: bấm Mở lại khi khách dùng tiếp.")


@app.post("/org/{org_id}/purge")
async def org_purge(request: Request, org_id: str):
    ok, response = await destructive(request, org_id, deleted=True)
    if ok is None:
        return response
    admin, token, org, step = ok
    try:
        with engine().begin() as c:
            rows = c.scalar(text("SELECT platform_org_purge(:h, :o, :s, :step)"),
                            {"h": digest(token), "o": org["id"], "s": org["slug"], "step": step})
    except DBAPIError as exc:
        message = db_error(exc)
        if message is None:
            raise
        return org_page(admin, token, org, error=message, status=409)
    shutil.rmtree(backup_dir(org["id"]), ignore_errors=True)
    logger.info("platform_org_purged")
    return page("Đã xóa hẳn", f"""{header(admin, token)}<h2>Đã xóa hẳn tổ chức</h2>
<p>Đã xóa {rows:,} dòng dữ liệu và các bản sao lưu trên máy chủ. Nhật ký quản trị chỉ giữ id tổ chức.</p>
<p><a href="/">Về danh sách</a></p>""")

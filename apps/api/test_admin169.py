"""ONE-169 (ADR-0008 PR 3a): the platform admin service – network isolation, sign-in with TOTP, organization list."""
import base64
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import admin_app
import platform_admin
import platform_auth
import provision_platform
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

ROOT = Path(__file__).resolve().parents[2]
PLATFORM_PASSWORD = "local_platform_only"
ADMIN_PASSWORD = "quan-tri-nen-tang-169"
EMAIL = "chu@admin169.invalid"
BASE = "http://localhost:8100"


@pytest.fixture
def admin():
    engine = create_engine(os.environ["TEST_ADMIN_DATABASE_URL"])
    yield engine
    with engine.begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))  # append-only triggers off for teardown only
        ids = c.execute(text("SELECT id FROM platform_admins WHERE email LIKE '%@admin169.invalid'")).scalars().all()
        if ids:
            c.execute(text("DELETE FROM platform_audit_events WHERE admin_id = ANY(:i)"), {"i": ids})
            c.execute(text("DELETE FROM platform_sessions WHERE admin_id = ANY(:i)"), {"i": ids})
            c.execute(text("DELETE FROM platform_admins WHERE id = ANY(:i)"), {"i": ids})
        c.execute(text("DELETE FROM organizations WHERE slug LIKE 'admin169-%'"))
    engine.dispose()


@pytest.fixture
def setup(admin, monkeypatch):
    provision_platform.provision(admin, PLATFORM_PASSWORD)
    url = make_url(os.environ["DATABASE_URL"]).set(username="one_platform", password=PLATFORM_PASSWORD)
    key = platform_auth.new_key()
    monkeypatch.setenv("ADMIN_DATABASE_URL", url.render_as_string(hide_password=False))
    monkeypatch.setenv("ONE_PLATFORM_TOTP_KEY", key)
    monkeypatch.delenv("ADMIN_ALLOWED_HOSTS", raising=False)
    monkeypatch.setattr(admin_app, "limiter", admin_app.IpLimiter())
    admin_id, uri = platform_admin.add(admin, email=EMAIL, name="Chủ ONE", password=ADMIN_PASSWORD,
                                       key=base64.b64decode(key))
    b32 = parse_qs(urlparse(uri).query)["secret"][0]
    secret = base64.b32decode(b32 + "=" * (-len(b32) % 8))
    org = uuid4()
    with admin.begin() as c:
        c.execute(text("INSERT INTO organizations(id, name, slug, status) VALUES (:i, :n, :s, 'active')"),
                  {"i": org, "n": "Công ty <Thử> 169", "s": f"admin169-{org.hex[:8]}"})
    yield {"admin_id": admin_id, "secret": secret, "org": org, "engine": admin}
    admin_app._engine.cache_clear()


def code(secret, delta=0):
    return platform_auth.code_at(secret, int(time.time() // 30) + delta)


def client():
    return TestClient(admin_app.app, base_url=BASE, follow_redirects=False)


def csrf(response):
    return re.search(r'name="csrf" value="([0-9a-f]{64})"', response.text).group(1)


def login(c, password=ADMIN_PASSWORD, totp="", email=EMAIL):
    form = c.get("/login")
    return c.post("/login", data={"email": email, "password": password, "code": totp, "csrf": csrf(form)})


def audits(engine, admin_id):
    with engine.connect() as c:
        return c.execute(text("SELECT action FROM platform_audit_events WHERE admin_id=:a ORDER BY created_at, id"),
                         {"a": admin_id}).scalars().all()


def compose_config(*overlays):
    env = {**os.environ, "ONE_TUNNEL_TOKEN": "x", "ONE_APP_API_NETWORK": "n1", "ONE_PG_SOURCE_NETWORK": "n2"}
    files = [arg for f in ("compose.yaml", *overlays) for arg in ("-f", str(ROOT / f))]
    out = subprocess.run(["docker", "compose", "--env-file", str(ROOT / ".env.example"), *files, "config", "--format",
                          "json"], cwd=ROOT, env=env, capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


@pytest.mark.skipif(shutil.which("docker") is None, reason="docker compose not installed")
@pytest.mark.parametrize("overlays", [(), ("infra/tunnel.compose.yaml",),
                                      ("infra/tunnel.compose.yaml", "infra/app-api.compose.yaml",
                                       "infra/pg-source.compose.yaml")])
def test_nc_169_01_admin_service_is_isolated(overlays):
    """ADR-0008 D3: admin only on admin_db (internal, admin + db) and admin_port (admin alone), loopback port only;
    nothing that faces the Internet shares a network with it; its secrets are on no other service."""
    config = compose_config(*overlays)
    services, networks = config["services"], config["networks"]
    nets = {name: set((svc.get("networks") or {"default": None}).keys()) for name, svc in services.items()}
    assert nets["admin"] == {"admin_db", "admin_port"}
    assert [(p["host_ip"], str(p["published"]), p["target"]) for p in services["admin"]["ports"]] == [("127.0.0.1", "8100", 8100)]
    assert networks["admin_db"].get("internal") is True
    assert {n for n, s in nets.items() if "admin_db" in s} == {"admin", "db"}
    assert {n for n, s in nets.items() if "admin_port" in s} == {"admin"}
    for name, svc in services.items():
        env = svc.get("environment") or {}
        if name != "admin":
            assert not {"ADMIN_DATABASE_URL", "ONE_PLATFORM_TOTP_KEY"} & set(env), name
        for port in svc.get("ports") or []:
            assert port["host_ip"] == "127.0.0.1", name
    if "cloudflared" in services:
        assert nets["cloudflared"] == {"edge"}


def test_nc_169_02_sign_in_list_sign_out(setup):
    c = client()
    assert c.get("/").headers["location"] == "/login"
    response = login(c, totp=code(setup["secret"]))
    assert response.status_code == 303 and response.headers["location"] == "/"
    cookie = response.headers["set-cookie"]
    assert "one_platform_session=" in cookie and "HttpOnly" in cookie and "SameSite=strict" in cookie
    page = c.get("/")
    assert page.status_code == 200
    assert "Công ty &lt;Thử&gt; 169" in page.text and "<Thử>" not in page.text
    out = c.post("/logout", data={"csrf": csrf(page)})
    assert out.status_code == 303 and out.headers["location"] == "/login"
    c.cookies.set("one_platform_session", cookie.split("one_platform_session=")[1].split(";")[0].strip('"'))
    assert c.get("/").headers["location"] == "/login"
    assert audits(setup["engine"], setup["admin_id"]) == ["platform.admin_add", "platform.login", "platform.logout"]


def test_nc_169_03_a_code_opens_one_session_only(setup):
    totp = code(setup["secret"])
    assert login(client(), totp=totp).status_code == 303
    replay = login(client(), totp=totp)
    assert replay.status_code == 401 and "mỗi mã chỉ dùng một lần" in replay.text
    assert login(client(), totp=code(setup["secret"], 1)).status_code == 303  # the next step still works
    assert audits(setup["engine"], setup["admin_id"]).count("platform.login_failed") == 1
    # The database refuses a replayed or far-off step whatever the service says.
    with setup["engine"].connect() as c:
        last = c.scalar(text("SELECT totp_last_step FROM platform_admins WHERE id=:a"), {"a": setup["admin_id"]})
    platform = admin_app.engine()
    for step, error in ((last, "platform:totp_reused"), (last + 5, "platform:totp_step"),
                        (last - 5, "platform:totp_step"), (None, "platform:totp_step")):
        with pytest.raises(DBAPIError, match=error), platform.begin() as conn:
            conn.execute(text("SELECT platform_session_issue(:h, :a, :s)"),
                         {"h": admin_app.digest(str(uuid4())), "a": setup["admin_id"], "s": step})


def test_nc_169_04_wrong_password_code_or_email_and_lockout(setup):
    c = client()
    for attempt in ({"password": "sai-mat-khau-169", "totp": code(setup["secret"])}, {"totp": "000000"},
                    {"totp": ""}, {"email": "khong-co@admin169.invalid", "totp": code(setup["secret"])}):
        response = login(c, **attempt)
        assert response.status_code == 401 and "không đúng" in response.text
        assert "one_platform_session" not in response.headers.get("set-cookie", "")
    for _ in range(2):
        assert login(c, totp="111111").status_code == 401
    # 5 failures on this admin: locked for 15 minutes even with the right password and code.
    assert login(c, totp=code(setup["secret"])).status_code == 401
    assert audits(setup["engine"], setup["admin_id"]).count("platform.login_failed") == 5


def test_nc_169_05_csrf_on_every_form(setup):
    c = client()
    # No sign-in cookie, or a token of another attempt: refused before any password check.
    bare = TestClient(admin_app.app, base_url=BASE, follow_redirects=False)
    assert bare.post("/login", data={"email": EMAIL, "password": ADMIN_PASSWORD, "code": code(setup["secret"]),
                                     "csrf": "0" * 64}).status_code == 403
    c.get("/login")
    form = c.post("/login", data={"email": EMAIL, "password": ADMIN_PASSWORD, "code": code(setup["secret"]),
                                  "csrf": admin_app.csrf_for("other")})
    assert form.status_code == 403  # the refusal hands out a new form token (and cookie) for the next try
    assert c.post("/login", data={"email": EMAIL, "password": ADMIN_PASSWORD, "code": code(setup["secret"]),
                                  "csrf": csrf(form)}).status_code == 303
    assert c.post("/logout", data={"csrf": "0" * 64}).status_code == 403
    assert c.get("/").status_code == 200  # still signed in
    assert audits(setup["engine"], setup["admin_id"]) == ["platform.admin_add", "platform.login"]


def test_nc_169_06_host_and_headers(setup):
    evil = TestClient(admin_app.app, base_url="http://evil.example:8100", follow_redirects=False)
    assert evil.get("/login").status_code == 421
    assert evil.get("/healthz").status_code == 421
    response = client().get("/login")
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["cache-control"] == "no-store"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert "script-src" not in response.headers["content-security-policy"]  # default-src 'none': no script at all


def test_nc_169_07_organization_session_is_not_a_platform_session(setup):
    """A tenant session token (sessions table) never opens the admin pages, and a platform session is unknown to the
    tenant API's session lookup."""
    c = client()
    with setup["engine"].connect() as conn:
        tenant = conn.scalar(text("SELECT token_hash FROM sessions LIMIT 1"))
    c.cookies.set("one_platform_session", "x" * 43)
    assert c.get("/").headers["location"] == "/login"
    if tenant is not None:  # the cookie holds a token, never its hash; a hash in the cookie is still refused
        c.cookies.set("one_platform_session", tenant.hex())
        assert c.get("/").headers["location"] == "/login"
    c.cookies.clear()
    response = login(c, totp=code(setup["secret"]))
    token = response.cookies.get("one_platform_session") or c.cookies.get("one_platform_session")
    with setup["engine"].connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM sessions WHERE token_hash=:h"), {"h": admin_app.digest(token)}) == 0


def test_nc_169_08_ip_limit_and_unconfigured(setup, monkeypatch):
    limiter = admin_app.IpLimiter(limit=3, window=60)
    monkeypatch.setattr(admin_app, "limiter", limiter)
    c = client()
    for _ in range(3):
        assert login(c, email="khong-co@admin169.invalid", totp="123456").status_code == 401
    blocked = login(c, totp=code(setup["secret"]))
    assert blocked.status_code == 429  # right password and code, but this IP failed too often
    monkeypatch.delenv("ADMIN_DATABASE_URL")
    assert client().get("/login").status_code == 503
    assert client().get("/healthz").status_code == 200


def test_nc_169_09_matched_step():
    secret = platform_auth.new_secret()
    now = 1_800_000_000
    counter = now // 30
    assert platform_auth.matched_step(secret, platform_auth.code_at(secret, counter), now=now) == counter
    assert platform_auth.matched_step(secret, platform_auth.code_at(secret, counter - 1), now=now) == counter - 1
    assert platform_auth.matched_step(secret, platform_auth.code_at(secret, counter + 2), now=now) is None
    assert platform_auth.matched_step(secret, "12345", now=now) is None
    assert platform_auth.verify(secret, platform_auth.code_at(secret, counter + 1), now=now)

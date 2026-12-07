"""ONE-020: client address behind the web proxy (rate limit and audit)."""
from uuid import uuid4

import audit
import client_ip
import pytest
from sqlalchemy import text
from test_auth import context  # noqa: F401

FLOOD = 31  # one more than the per-IP login limit


def login(client, email, password, ip):
    return client.post("/auth/login", json={"email": email, "password": password},
                       headers={client_ip.CLIENT_IP_HEADER: ip})


def flood(client, ip):
    for _ in range(FLOOD):
        login(client, f"{uuid4()}@example.invalid", "wrong-password", ip)


def test_nc_020_09_flood_from_one_browser_does_not_lock_out_another(context, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ONE_TRUSTED_PROXIES", "testclient")
    monkeypatch.setenv("AUDIT_HMAC_KEY", "synthetic-audit-key")
    ctx = context
    flood(ctx["client"], "203.0.113.5")
    assert login(ctx["client"], f"{uuid4()}@example.invalid", "x", "203.0.113.5").status_code == 429
    response = login(ctx["client"], ctx["email_owner"], ctx["password"], "203.0.113.9")
    assert response.status_code == 200
    with ctx["admin"].connect() as c:
        stored = c.scalar(text("SELECT ip_hash FROM audit_events WHERE organization_id=:a AND action='auth.login' ORDER BY created_at DESC LIMIT 1"), ctx)
    assert stored is not None and stored == audit.ip_hash("203.0.113.9")


def test_nc_020_10_header_from_untrusted_peer_is_ignored(context, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ONE_TRUSTED_PROXIES", "")
    ctx = context
    # Rotating the header must not buy a fresh bucket when the peer is not a trusted proxy.
    for index in range(FLOOD):
        login(ctx["client"], f"{uuid4()}@example.invalid", "wrong-password", f"198.51.100.{index + 1}")
    assert login(ctx["client"], ctx["email_owner"], ctx["password"], "198.51.100.200").status_code == 429


@pytest.mark.parametrize("trusted, peer, header, expected", [
    ("10.0.0.0/8", "10.1.2.3", "203.0.113.7", "203.0.113.7"),
    ("10.0.0.0/8", "10.1.2.3", "::ffff:203.0.113.7", "203.0.113.7"),
    ("10.0.0.0/8", "10.1.2.3", "not-an-ip", "10.1.2.3"),
    ("10.0.0.0/8", "10.1.2.3", "203.0.113.7, 10.0.0.1", "10.1.2.3"),
    ("10.0.0.0/8", "192.0.2.1", "203.0.113.7", "192.0.2.1"),
    ("", "10.1.2.3", "203.0.113.7", "10.1.2.3"),
    ("127.0.0.1", "127.0.0.1", "", "127.0.0.1"),
])
def test_client_ip_rules(monkeypatch, trusted, peer, header, expected):
    monkeypatch.setenv("ONE_TRUSTED_PROXIES", trusted)

    class Req:
        client = type("C", (), {"host": peer})()
        headers = {client_ip.CLIENT_IP_HEADER: header} if header else {}

    assert client_ip.client_ip(Req()) == expected

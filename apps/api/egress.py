"""Outbound connection guard for the sync service (ONE-034 PR2, ADR-0003 D3).

Every connection the sync service makes to a customer's provider goes through here:
- only https on port 443, to a host in the connector's allowlist, no credentials in the URL;
- the host is resolved and every address must be public (no loopback, private, link-local incl.
  169.254.169.254, CGNAT, multicast, reserved, IPv6 ULA/link-local, or IPv4 mapped into IPv6);
- names without a dot (Docker service names such as db, api, worker) are refused before DNS;
- the TCP connection is made to the address that was checked, at connect time, so a DNS answer
  that changes between check and connect cannot redirect it (TLS still verifies the host name);
- environment proxies are ignored and redirects are not followed.
"""
import ipaddress
import socket
from urllib.parse import urlsplit

import httpcore
import httpx

BLOCKED_NETS = tuple(ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
    "192.0.0.0/24", "192.0.2.0/24", "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24",
    "224.0.0.0/4", "240.0.0.0/4", "255.255.255.255/32",
    "::/128", "::1/128", "64:ff9b::/96", "100::/64", "2001:db8::/32", "fc00::/7", "fe80::/10", "ff00::/8",
))


class EgressError(ValueError):
    """Destination refused; nothing was sent."""


def public_ip(value):
    ip = ipaddress.ip_address(value)
    if ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour):
        ip = ip.ipv4_mapped or ip.sixtofour
    return ip.is_global and not any(ip in net for net in BLOCKED_NETS)


def resolve_public(host, port=443):
    """Public addresses of host, or EgressError if any answer is not public (fail closed)."""
    host = (host or "").strip().lower().rstrip(".")
    if not host or "." not in host:
        raise EgressError("host must be a fully qualified public name")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise EgressError("literal IP addresses are not allowed")
    try:
        answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise EgressError("host does not resolve") from exc
    addresses = sorted({a[4][0] for a in answers})
    if not addresses or not all(public_ip(a) for a in addresses):
        raise EgressError("host resolves to a non-public address")
    return addresses


def check_url(url, allow_hosts):
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or parts.port not in (None, 443) or parts.username or parts.password:
        raise EgressError("only https on port 443 without credentials")
    if host not in allow_hosts:
        raise EgressError("host is not in the connector allowlist")
    return resolve_public(host, 443)


class GuardedBackend(httpcore.SyncBackend):
    """Resolves and checks at connect time, then connects to the checked address."""

    def __init__(self, allow_hosts):
        self.allow_hosts = frozenset(allow_hosts)

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        if host.lower() not in self.allow_hosts or port != 443:
            raise httpcore.ConnectError("egress refused")
        try:
            address = resolve_public(host, port)[0]
        except EgressError as exc:
            raise httpcore.ConnectError("egress refused") from exc
        return super().connect_tcp(address, port, timeout=timeout, local_address=local_address,
                                   socket_options=socket_options)


def guarded_client(allow_hosts, timeout=20.0):
    """httpx client limited to allow_hosts over https, pinned to checked public addresses."""
    allow = frozenset(h.lower() for h in allow_hosts)

    def check(request):
        check_url(str(request.url), allow)

    transport = httpx.HTTPTransport(trust_env=False, retries=0)
    # httpx builds its pool without a backend hook; swap in one that uses GuardedBackend.
    transport._pool = httpcore.ConnectionPool(ssl_context=httpx.create_ssl_context(), network_backend=GuardedBackend(allow))
    return httpx.Client(transport=transport, timeout=timeout, follow_redirects=False, trust_env=False,
                        event_hooks={"request": [check]})

"""Client address for rate limits and audit (ONE-020).

Behind the web app every login reaches the API from the web server's address. The web
server passes the browser's address in CLIENT_IP_HEADER; the API believes that header only
when the direct peer is listed in ONE_TRUSTED_PROXIES (comma-separated IPs, CIDRs or host
names, resolved on use). From anyone else the header is ignored and the peer address is used.
"""
import ipaddress
import os
import socket
import time

CLIENT_IP_HEADER = "x-one-client-ip"
# ONE-064: Cloudflare Tunnel (cloudflared) passes the visitor's address here; believed only from a trusted peer.
CF_IP_HEADER = "cf-connecting-ip"
_cache = {"at": 0.0, "raw": None, "nets": (), "names": frozenset()}
CACHE_SECONDS = 60


def _parse(raw):
    nets, names = [], set()
    for item in (part.strip() for part in raw.split(",")):
        if not item:
            continue
        try:
            nets.append(ipaddress.ip_network(item, strict=False))
            continue
        except ValueError:
            pass
        names.add(item)
        try:
            for info in socket.getaddrinfo(item, None):
                nets.append(ipaddress.ip_network(info[4][0], strict=False))
        except OSError:
            pass  # unresolvable names still match a literal peer string (e.g. test clients)
    return tuple(nets), frozenset(names)


def _trusted():
    raw = os.environ.get("ONE_TRUSTED_PROXIES", "")
    now = time.monotonic()
    if raw != _cache["raw"] or now - _cache["at"] > CACHE_SECONDS:
        _cache["nets"], _cache["names"] = _parse(raw)
        _cache["raw"], _cache["at"] = raw, now
    return _cache["nets"], _cache["names"]


def _ip(value):
    try:
        address = ipaddress.ip_address(value.strip())
    except (ValueError, AttributeError):
        return None
    return address.ipv4_mapped or address if isinstance(address, ipaddress.IPv6Address) else address


def is_trusted_proxy(peer):
    if not peer:
        return False
    nets, names = _trusted()
    if peer in names:
        return True
    address = _ip(peer)
    return address is not None and any(address in net for net in nets)


def client_ip(request):
    peer = request.client.host if request is not None and request.client else None
    if is_trusted_proxy(peer):
        # Cloudflare overwrites its header at the edge, so it wins over ours, which a visitor could send through the tunnel.
        for header in (CF_IP_HEADER, CLIENT_IP_HEADER):
            forwarded = _ip(request.headers.get(header, ""))
            if forwarded is not None:
                return str(forwarded)
    return peer

"""Campaign codes and UTM links (ONE-050, ADR-0006 D5).

Every post sent out carries a campaign code `ONE-XXXXXXXX` (8 characters from an alphabet without
0/O/1/I, so a customer can type it into a bank transfer or an order note). Results are counted by
code, never decided by a model: an order whose note holds the code is a sure match.
"""
import re
import secrets
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
CODE = re.compile(r"^ONE-[2-9A-HJ-NP-Z]{8}$")
# In free text: the code as a word of its own, any letter case (people type "one-ab23cd45").
FIND = re.compile(r"(?<![A-Za-z0-9])ONE-([2-9A-HJ-NP-Za-hj-np-z]{8})(?![A-Za-z0-9])", re.IGNORECASE)
MAX_LINK = 500
UTM = {"facebook_page": ("facebook", "social"), "wordpress": ("website", "blog")}


def new_code():
    return "ONE-" + "".join(secrets.choice(ALPHABET) for _ in range(8))


def check_code(value):
    """The code in canonical form, or None."""
    if not isinstance(value, str):
        return None
    value = value.strip().upper()
    return value if CODE.fullmatch(value) else None


def find_code(value):
    """The first campaign code found in a free-text note, or None. Only the code is kept, never the note."""
    if not isinstance(value, str) or not value:
        return None
    for match in FIND.finditer(value[:2000]):
        code = check_code("ONE-" + match.group(1))
        if code:
            return code
    return None


def utm_link(url, host, channel, code):
    """https link to the organization's own site (`host`) with UTM fields; ValueError otherwise.

    Existing utm_* fields are replaced; anything else in the query is kept.
    """
    if not isinstance(url, str) or not url.strip() or len(url.strip()) > MAX_LINK or not isinstance(host, str):
        raise ValueError("invalid link")
    parts = urlsplit(url.strip())
    if (parts.scheme != "https" or parts.username or parts.password or parts.port not in (None, 443)
            or (parts.hostname or "").lower() not in (host.lower(), "www." + host.lower())
            or any(ch.isspace() or ord(ch) < 32 for ch in url.strip())):
        raise ValueError("link must be https on the organization's own site")
    source, medium = UTM[channel]
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not k.lower().startswith("utm_")]
    query += [("utm_source", source), ("utm_medium", medium), ("utm_campaign", code.lower())]
    link = urlunsplit(("https", parts.netloc.lower(), parts.path or "/", urlencode(query), ""))
    if len(link) > MAX_LINK + 100:
        raise ValueError("invalid link")
    return link

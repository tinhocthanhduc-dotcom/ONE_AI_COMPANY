"""Build the data sent to a model from task input, dropping restricted (R) fields.

DATA-CONTRACT: level R (PII, secrets, tokens) is never sent to a model unless the current
policy explicitly allows that field name. Detection is by key name and by value pattern;
it is a guard against accidental disclosure, not a classifier for adversarial input.
"""
import re
import unicodedata

from approvals import current_policy
from sqlalchemy import text

REDACTED = "[REDACTED]"
R_KEY = re.compile(
    r"e-?mail|phone|mobile|tel(?:ephone)?\b|sdt|so_?dien_?thoai|pass(?:word|wd)?\b|secret|token|api[_-]?key|"
    r"credential|cookie|session|authorization|cccd|cmnd|can_?cuoc|passport|ho_?chieu|id_?card|national_?id|"
    r"card_?number|cvv|iban|bank_?account|so_?tai_?khoan|account_?number|dob|date_?of_?birth|ngay_?sinh|address|dia_?chi",
    re.IGNORECASE)
# Label + separator for passwords written in a sentence; shared with audit.redact_text.
PASSWORD_LABEL = (r"(?<!\w)(?:mật\s*khẩu|mat\s*khau|password|passwd|pwd|pass|mk)(?!\w)"
                  r"(?:\s+(?:là|la|is)(?!\w)\s*[=:]?\s*|\s*[=:]\s*)")
R_VALUE = (
    re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+"),
    re.compile(r"(?<!\d)(?:\+?84|0)(?:[\s.-]?\d){9,10}(?!\d)"),
    re.compile(r"(?:sk-|ghp_|gho_|ghs_|ghu_|github_pat_|xox[abposr]-|AKIA)[A-Za-z0-9_\-]{6,}"),
    re.compile(r"\b(?:Bearer|Basic)\s+[A-Za-z0-9_\-.~+/=]+", re.IGNORECASE),
    re.compile(r"[a-z][a-z0-9+.-]*://[^\s/:@]+:[^\s/@]+@", re.IGNORECASE),
    re.compile(r"(?<!\d)\d{12}(?!\d)"),
    # JSON Web Tokens: three base64url segments, header starting with '{"' -> eyJ.
    re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*"),
    # Passwords written in a sentence: "mật khẩu: x", "pass là x", "mk là: x", "password is x".
    re.compile(PASSWORD_LABEL + r"\S+", re.IGNORECASE),
)
MAX_DEPTH = 8


def allowed_r_fields(conn):
    """Field names the current policy explicitly allows to reach a model (default: none)."""
    policy = current_policy(conn)
    if policy is None:
        return frozenset()
    document = conn.scalar(text("SELECT document FROM policy_versions WHERE id=:id"), {"id": policy["id"]})
    names = (document or {}).get("model_allowed_r_fields", []) if isinstance(document, dict) else []
    return frozenset(n for n in names if isinstance(n, str) and n)


# Control characters and Unicode line/paragraph separators become a space before text reaches
# a model, so data cannot fake a new prompt line or section (tab and newline are kept).
# Invisible format characters (zero-width, bidi controls) are removed so they cannot split an email
# or phone number past the patterns below.
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029]")
INVISIBLE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")


def _nfc(value):
    # Vietnamese typed in combining form (NFD) must match the same patterns as NFC.
    return unicodedata.normalize("NFC", value)


def _clean_text(value):
    value = CONTROL.sub(" ", INVISIBLE.sub("", _nfc(value)))
    hits = 0
    for pattern in R_VALUE:
        value, n = pattern.subn(REDACTED, value)
        hits += n
    return value, hits


def _is_r_value(text):
    text = INVISIBLE.sub("", _nfc(text))
    return any(pattern.search(text) for pattern in R_VALUE)


def build_model_input(task_input, allowed=frozenset()):
    """Return (clean copy, dropped field paths, redacted value count). Never mutates task_input.

    Keys that look like R values (an email or phone number used as a map key) are dropped with
    their value, counted as redacted, and appear as [REDACTED] in paths, so audit never holds them.
    A policy-allowed field name only skips the key-name check: a scalar value passes as is, while
    a dict or list value is still filtered like any other subtree.
    """
    dropped, counter = [], [0]

    def walk(value, path, depth):
        if depth > MAX_DEPTH:
            dropped.append(path or "$")
            return None
        if isinstance(value, dict):
            out = {}
            for key, item in value.items():
                key = str(key)
                if _is_r_value(key):
                    counter[0] += 1
                    dropped.append(f"{path}.{REDACTED}" if path else REDACTED)
                    continue
                child = f"{path}.{key}" if path else key
                if key in allowed and not isinstance(item, (dict, list)):
                    out[key] = item
                    continue
                if R_KEY.search(key) and key not in allowed:
                    dropped.append(child)
                    continue
                cleaned = walk(item, child, depth + 1)
                if cleaned is not None or item is None:
                    out[key] = cleaned
            return out
        if isinstance(value, list):
            return [walk(item, f"{path}[{i}]", depth + 1) for i, item in enumerate(value)]
        if isinstance(value, str):
            text, hits = _clean_text(value)
            counter[0] += hits
            return text
        return value

    return walk(task_input, "", 0), dropped, counter[0]


def redact_output(value):
    """Redact R values in every string of model output; returns (copy, redacted count)."""
    hits = [0]

    def clean(item):
        if isinstance(item, str):
            item, n = _clean_text(item)
            hits[0] += n
            return item
        if isinstance(item, list):
            return [clean(x) for x in item]
        if isinstance(item, dict):
            return {key: clean(x) for key, x in item.items()}
        return item

    return clean(value), hits[0]

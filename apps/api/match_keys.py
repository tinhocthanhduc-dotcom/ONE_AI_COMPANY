"""Keys that tie an inquiry to a customer of the sales software without storing the customer's phone (ONE-099).

ADR-0003 point 1 keeps phone numbers, e-mail and street addresses of customers out of ONE. To find the first order
of a person who asked (DATA-CONTRACT §79), sync keeps only a keyed hash (HMAC-SHA256 with ONE_CONTACT_HASH_KEY,
domain "match:<organization id>:") of the customer's normalized phone and tax code; the number itself is dropped
after hashing. The Founder decided on 11/12/2026 to match first orders by phone/tax code (ADR-0003 amendment).
Without the key, no hash is made and matching is off. Inquiries keep their own phone (level R, §78) and are hashed
the same way when matched.
"""
import hashlib
import hmac
import re
import unicodedata

import consents

PHONE = re.compile(r"^0[0-9]{9,10}$")
TAX_CODE = re.compile(r"^[0-9]{10}(-[0-9]{3})?$")


class Invalid(ValueError):
    pass


def phone(value):
    """0XXXXXXXXX(X) from what a person typed (+84/84 prefix, spaces, dots, dashes); None when empty."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, int | float) and not isinstance(value, bool):
        value = str(int(value))  # a spreadsheet cell read as a number lost its leading 0
        value = value if value.startswith(("0", "84")) else "0" + value
    if not isinstance(value, str):
        raise Invalid("phone")
    digits = re.sub(r"[\s.\-()]", "", unicodedata.normalize("NFKC", value))
    if digits.startswith("+84"):
        digits = "0" + digits[3:]
    elif digits.startswith("84") and len(digits) in (11, 12):
        digits = "0" + digits[2:]
    if not PHONE.fullmatch(digits):
        raise Invalid("phone")
    return digits


def tax_code(value):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value).zfill(10)
    if not isinstance(value, str):
        raise Invalid("tax_code")
    code = re.sub(r"\s", "", unicodedata.normalize("NFKC", value))
    if not TAX_CODE.fullmatch(code):
        raise Invalid("tax_code")
    return code


def enabled(env=None):
    try:
        consents.hash_key(env)
        return True
    except consents.NotConfigured:
        return False


def digest(kind, value, org, env=None):
    """32-byte key for a normalized phone ("phone") or tax code ("tax") of one organization; None when empty,
    invalid or no key. The organization id is part of the message, so the same number gives a different hash in
    every organization: whoever reads the database cannot link one person across customers of ONE."""
    if org is None:
        raise ValueError("organization required")
    try:
        normalized = phone(value) if kind == "phone" else tax_code(value)
    except Invalid:
        return None
    if normalized is None:
        return None
    try:
        key = consents.hash_key(env)
    except consents.NotConfigured:
        return None
    return hmac.new(key, f"match:{org}:{kind}:{normalized}".encode(), hashlib.sha256).digest()

"""Google Sheets connector for the sync service (ONE-035 PR2, ADR-0003 D3, D5).

ONE reads customer spreadsheets with one Google service account (read-only scope). Every customer
shares their sheet with that account's email, so knowing a spreadsheet id must not be enough to
read it: before any data range is requested, the connector reads ONE_VERIFY!A1 and compares it to
the code ONE issued for this source. Any failure there (not shared, missing, wrong or empty code)
is the same error, verify_failed, so a failed attempt never reveals whether the sheet exists or is
used by someone else. Only after the code matches is the data sheet read.

The service account key lives only in the sync service environment (ONE_GOOGLE_SA_KEY_B64, the
base64 of the JSON key file). Requests go through egress.guarded_client, limited to Google's
token and Sheets hosts over https, pinned to public addresses, with no redirects.
"""
import base64
import json
import os
import threading
import time
from urllib.parse import quote

import egress
import file_reader
import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

TOKEN_URL = "https://oauth2.googleapis.com/token"
SHEETS_URL = "https://sheets.googleapis.com/v4/spreadsheets"
SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"
HOSTS = frozenset({"oauth2.googleapis.com", "sheets.googleapis.com"})
VERIFY_RANGE = "ONE_VERIFY!A1"
MAX_RESPONSE_BYTES = 30_000_000
LAST_COLUMN = "CV"  # 100 columns, as file_reader.MAX_COLUMNS


class SheetsError(Exception):
    """.code is what the sync run records; never contains cell values or key material."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def load_service_account(value=None):
    """Parsed service account from the base64 JSON key, or None when not configured."""
    raw = os.environ.get("ONE_GOOGLE_SA_KEY_B64", "") if value is None else value
    if not raw:
        return None
    try:
        info = json.loads(base64.b64decode(raw, validate=True))
        key = serialization.load_pem_private_key(info["private_key"].encode(), password=None)
    except (ValueError, KeyError, TypeError) as exc:
        raise SheetsError("service_account_invalid") from exc
    email = info.get("client_email")
    if info.get("type") != "service_account" or not isinstance(email, str) or not email.endswith(".iam.gserviceaccount.com") \
            or not isinstance(key, rsa.RSAPrivateKey):
        raise SheetsError("service_account_invalid")
    # token_uri from the file is ignored: tokens are only ever requested from TOKEN_URL.
    return {"email": email, "key": key, "key_id": str(info.get("private_key_id") or "")}


def signed_assertion(account, now=None, scope=SCOPE):
    now = int(time.time() if now is None else now)
    header = {"alg": "RS256", "typ": "JWT"}
    if account["key_id"]:
        header["kid"] = account["key_id"]
    claims = {"iss": account["email"], "scope": scope, "aud": TOKEN_URL, "iat": now, "exp": now + 3600}
    signing_input = f"{_b64url(json.dumps(header, separators=(',', ':')).encode())}.{_b64url(json.dumps(claims, separators=(',', ':')).encode())}"
    signature = account["key"].sign(signing_input.encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{signing_input}.{_b64url(signature)}"


class TokenCache:
    """Access token for one scope (ONE-047: Sheets and Search Console each have their own cache)."""

    def __init__(self, scope=SCOPE):
        self.scope = scope
        self._lock = threading.Lock()
        self._token, self._expires = None, 0.0

    def get(self, client, account):
        with self._lock:
            if self._token and time.monotonic() < self._expires - 60:
                return self._token
            response = client.post(TOKEN_URL, data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                                                    "assertion": signed_assertion(account, scope=self.scope)})
            if response.status_code != 200:
                raise SheetsError("provider_auth_failed")
            body = response.json()
            token, ttl = body.get("access_token"), body.get("expires_in", 0)
            if not isinstance(token, str) or not isinstance(ttl, int) or ttl <= 0:
                raise SheetsError("provider_auth_failed")
            self._token, self._expires = token, time.monotonic() + min(ttl, 3600)
            return token


TOKENS = TokenCache()


def quote_sheet(name):
    return "'" + name.replace("'", "''") + "'"


def _get_values(client, token, spreadsheet_id, cell_range):
    url = f"{SHEETS_URL}/{quote(spreadsheet_id, safe='')}/values/{quote(cell_range, safe='')}"
    params = {"valueRenderOption": "UNFORMATTED_VALUE", "dateTimeRenderOption": "FORMATTED_STRING", "majorDimension": "ROWS"}
    with client.stream("GET", url, params=params, headers={"authorization": f"Bearer {token}"}) as response:
        if response.status_code == 429 or response.status_code >= 500:
            raise SheetsError("provider_unavailable")
        if response.status_code != 200:
            raise SheetsError({400: "bad_range", 403: "no_access", 404: "no_access"}.get(response.status_code, "provider_error"))
        chunks, size = [], 0
        for chunk in response.iter_bytes():
            size += len(chunk)
            if size > MAX_RESPONSE_BYTES:
                raise SheetsError("response_too_large")
            chunks.append(chunk)
    try:
        values = json.loads(b"".join(chunks)).get("values", [])
    except (ValueError, AttributeError) as exc:
        raise SheetsError("provider_error") from exc
    return values if isinstance(values, list) else []


def read_sheet(source, client, account, max_rows, tokens=TOKENS):
    """(verify_value, rows) for a verified source. Raises SheetsError; verify_failed is uniform."""
    if account is None:
        raise SheetsError("kind_disabled")
    spreadsheet_id = source["source_ref"]
    token = tokens.get(client, account)
    try:
        verify = _get_values(client, token, spreadsheet_id, VERIFY_RANGE)
    except SheetsError as exc:
        if exc.code == "provider_unavailable":
            raise
        raise SheetsError("verify_failed") from None
    code = verify[0][0] if verify and isinstance(verify[0], list) and verify[0] else None
    if not isinstance(code, str) or code.strip() != source["verify_code"]:
        raise SheetsError("verify_failed")
    header_row = int(source["config"].get("header_row", 1))
    sheet = source["config"]["sheet"]
    cell_range = f"{quote_sheet(sheet)}!A{header_row}:{LAST_COLUMN}{header_row + max_rows + 1}"
    try:
        values = _get_values(client, token, spreadsheet_id, cell_range)
    except SheetsError as exc:
        raise SheetsError({"bad_range": "sheet_not_found", "no_access": "sheet_access_lost"}.get(exc.code, exc.code)) from None
    if not values:
        return code.strip(), []
    headers = file_reader.headers_of([v if v != "" else None for v in values[0]])
    width = len(headers)

    def cells(row):
        row = row if isinstance(row, list) else []
        return [(v if v != "" else None) for v in row[:width]] + [None] * max(0, width - len(row))
    try:
        rows = file_reader.rows_of(headers, (cells(r) for r in values[1:]), max_rows)
    except file_reader.FileRejected as exc:
        raise SheetsError(exc.code) from None
    return code.strip(), rows


def make_connector(account_loader=load_service_account, client_factory=None, tokens=TOKENS, max_rows=50_000):
    """Connector for sync.CONNECTORS; client_factory is for tests (default: the egress guard)."""
    def connector(source, _secret):
        from sync import (
            SourceData,
            SyncFailed,
        )
        try:
            account = account_loader()
            factory = client_factory or (lambda: egress.guarded_client(HOSTS))
            with factory() as client:
                code, rows = read_sheet(source, client, account, max_rows, tokens)
        except SheetsError as exc:
            raise SyncFailed(exc.code) from None
        except egress.EgressError:
            raise SyncFailed("egress_refused") from None
        except httpx.HTTPError:
            raise SyncFailed("provider_unavailable") from None
        return SourceData(verify_value=code, rows=rows)
    return connector

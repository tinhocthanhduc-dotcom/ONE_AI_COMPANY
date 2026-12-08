"""ONE-035 PR2: Google Sheets connector (NC-035-14..20)."""
import base64
import json
import os
from urllib.parse import parse_qs, unquote
from uuid import uuid4

import egress
import httpx
import pytest
import sheets
import sync
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from sqlalchemy import text
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_data_sources import PRODUCTS, SHEET
from test_sync import runs, sync_engine, yctx  # noqa: F401  (fixtures)

EMAIL = "one-reader@one-project.iam.gserviceaccount.com"


@pytest.fixture(scope="module")
def key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def key_b64(key, **override):
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    info = {"type": "service_account", "client_email": EMAIL, "private_key": pem, "private_key_id": "kid1",
            "token_uri": "https://evil.invalid/token", **override}
    return base64.b64encode(json.dumps(info).encode()).decode()


class FakeGoogle:
    """Records requests; answers token, ONE_VERIFY and data ranges like the Sheets API."""

    def __init__(self, verify="", rows=None, verify_status=200, data_status=200, token_status=200):
        self.verify, self.rows = verify, rows or []
        self.verify_status, self.data_status, self.token_status = verify_status, data_status, token_status
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        if request.url.host == "oauth2.googleapis.com":
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"error": "invalid_grant"})
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600, "token_type": "Bearer"})
        cell_range = unquote(request.url.path.rsplit("/values/", 1)[1])
        if cell_range == "ONE_VERIFY!A1":
            if self.verify_status != 200:
                return httpx.Response(self.verify_status, json={"error": {"code": self.verify_status}})
            return httpx.Response(200, json={"range": cell_range, "values": [[self.verify]] if self.verify else []})
        if self.data_status != 200:
            return httpx.Response(self.data_status, json={"error": {"code": self.data_status}})
        return httpx.Response(200, json={"range": cell_range, "values": self.rows})

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self))

    def ranges(self):
        return [unquote(r.url.path.rsplit("/values/", 1)[1]) for r in self.requests if "/values/" in r.url.path]


def source(code="ONE-" + "a" * 32, sheet="SanPham", header_row=1):
    return {"source_ref": SHEET, "verify_code": code, "config": {"sheet": sheet, "header_row": header_row}}


def account(key):
    return sheets.load_service_account(key_b64(key))


def test_nc_035_14_service_account_key_and_signed_request(key):
    acct = account(key)
    assert acct["email"] == EMAIL
    for bad in ("", ):
        assert sheets.load_service_account(bad) is None
    for bad in ("not base64!", base64.b64encode(b"{}").decode(), key_b64(key, type="authorized_user"),
                key_b64(key, client_email="x@gmail.com"), key_b64(key, private_key="-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n")):
        with pytest.raises(sheets.SheetsError) as exc:
            sheets.load_service_account(bad)
        assert exc.value.code == "service_account_invalid" and "BEGIN" not in str(exc.value)
    jwt = sheets.signed_assertion(acct, now=1_800_000_000)
    head, body, sig = jwt.split(".")
    pad = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    claims = json.loads(pad(body))
    assert claims == {"iss": EMAIL, "scope": "https://www.googleapis.com/auth/spreadsheets.readonly",
                      "aud": "https://oauth2.googleapis.com/token", "iat": 1_800_000_000, "exp": 1_800_003_600}
    assert json.loads(pad(head)) == {"alg": "RS256", "typ": "JWT", "kid": "kid1"}
    key.public_key().verify(pad(sig), f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
    # The token is requested from Google's fixed URL, never the token_uri in the key file; cached after.
    google, tokens = FakeGoogle(verify="ONE-" + "a" * 32), sheets.TokenCache()
    with google.client() as client:
        sheets.read_sheet(source(), client, acct, 10, tokens)
        sheets.read_sheet(source(), client, acct, 10, tokens)
    token_calls = [r for r in google.requests if r.url.host == "oauth2.googleapis.com"]
    assert len(token_calls) == 1 and str(token_calls[0].url) == sheets.TOKEN_URL
    form = parse_qs(token_calls[0].content.decode())
    assert form["grant_type"] == ["urn:ietf:params:oauth:grant-type:jwt-bearer"] and form["assertion"][0].count(".") == 2
    assert all(r.headers["authorization"] == "Bearer tok" for r in google.requests if r.url.host == "sheets.googleapis.com")
    with FakeGoogle(token_status=400).client() as client, pytest.raises(sheets.SheetsError, match="provider_auth_failed"):
        sheets.read_sheet(source(), client, acct, 10, sheets.TokenCache())


@pytest.mark.parametrize(("verify", "status"), [
    ("ONE-" + "b" * 32, 200),   # another source's or organization's code
    ("", 200),                  # ONE_VERIFY missing or empty
    ("ONE-" + "a" * 32, 403),   # not shared with ONE
    ("ONE-" + "a" * 32, 404),   # no such spreadsheet
    ("ONE-" + "a" * 32, 400),   # no ONE_VERIFY sheet
])
def test_nc_035_15_failed_verification_is_uniform_and_reads_no_data(key, verify, status):
    google = FakeGoogle(verify=verify, verify_status=status, rows=[["Mã", "Tên"], ["SP1", "bí mật"]])
    with google.client() as client, pytest.raises(sheets.SheetsError) as exc:
        sheets.read_sheet(source(), client, account(key), 10, sheets.TokenCache())
    assert exc.value.code == "verify_failed"
    assert google.ranges() == ["ONE_VERIFY!A1"]  # the data range was never requested


def test_nc_035_16_reads_named_sheet_from_header_row_with_limits(key, monkeypatch):
    rows = [["Mã", "Tên", "Giá", ""], ["SP1", "Mực", 1200000], ["", "", ""], ["SP2", "Giấy", "65.000", "x"]]
    google = FakeGoogle(verify=" ONE-" + "a" * 32 + " ", rows=rows)
    with google.client() as client:
        code, got = sheets.read_sheet(source(sheet="Hàng 'A'", header_row=3), client, account(key), 10, sheets.TokenCache())
    assert code == "ONE-" + "a" * 32
    assert got == [{"Mã": "SP1", "Tên": "Mực", "Giá": 1200000}, {"Mã": "SP2", "Tên": "Giấy", "Giá": "65.000"}]
    assert google.ranges()[1] == "'Hàng ''A'''!A3:CV14"
    assert google.requests[-1].url.params["valueRenderOption"] == "UNFORMATTED_VALUE"
    for status, code in ((400, "sheet_not_found"), (403, "sheet_access_lost"), (429, "provider_unavailable"), (503, "provider_unavailable")):
        with FakeGoogle(verify="ONE-" + "a" * 32, data_status=status).client() as client, pytest.raises(sheets.SheetsError) as exc:
            sheets.read_sheet(source(), client, account(key), 10, sheets.TokenCache())
        assert exc.value.code == code
    with FakeGoogle(verify="ONE-" + "a" * 32, rows=[["Mã"]] + [[str(i)] for i in range(5)]).client() as client, \
            pytest.raises(sheets.SheetsError, match="too_many_rows"):
        sheets.read_sheet(source(), client, account(key), 3, sheets.TokenCache())
    monkeypatch.setattr(sheets, "MAX_RESPONSE_BYTES", 100)
    with FakeGoogle(verify="ONE-" + "a" * 32, rows=[["x" * 200]]).client() as client, \
            pytest.raises(sheets.SheetsError, match="response_too_large"):
        sheets.read_sheet(source(), client, account(key), 10, sheets.TokenCache())


def test_nc_035_17_sync_binds_writes_and_stops_when_the_code_goes(yctx, key):  # noqa: F811
    r = yctx["client"].post("/org/data-sources", json=PRODUCTS)
    src = r.json()
    google = FakeGoogle(verify=src["verify_code"], rows=[["Mã", "Tên", "Giá"], ["SP1", "Mực in", 1200000]])
    connectors = {"google_sheets": sheets.make_connector(lambda: account(key), google.client, sheets.TokenCache())}
    assert yctx["client"].post(f"/org/data-sources/{src['id']}/sync").status_code == 201
    assert sync.process_due(yctx["sync"], uuid4(), connectors) == {"succeeded": 1}
    with yctx["admin"].connect() as c:
        assert c.execute(text("SELECT status, verified_at IS NOT NULL FROM data_sources WHERE id=:s"), {"s": src["id"]}).one() == ("active", True)
        assert c.scalar(text("SELECT price_minor FROM biz_products WHERE organization_id=:a"), yctx) == 1200000
    # The owner removes or changes the code: the source stops and nothing is written or removed.
    google.verify, google.rows = "ONE-changed" + "x" * 20, [["Mã", "Tên", "Giá"], ["SP9", "x", 1]]
    assert yctx["client"].post(f"/org/data-sources/{src['id']}/sync").status_code == 201
    assert sync.process_due(yctx["sync"], uuid4(), connectors) == {"failed": 1}
    assert runs(yctx, src["id"])[-1]["error_code"] == "verify_failed"
    with yctx["admin"].connect() as c:
        assert c.scalar(text("SELECT status FROM data_sources WHERE id=:s"), {"s": src["id"]}) == "failed"
        assert c.execute(text("SELECT external_id FROM biz_products WHERE organization_id=:a"), yctx).scalars().all() == ["SP1"]
    # Without a configured service account the kind is simply not available.
    off = {"google_sheets": sheets.make_connector(lambda: None, google.client, sheets.TokenCache())}
    assert yctx["client"].post(f"/org/data-sources/{src['id']}/sync").status_code == 201
    assert sync.process_due(yctx["sync"], uuid4(), off) == {"failed": 1}
    assert runs(yctx, src["id"])[-1]["error_code"] == "kind_disabled"


def test_nc_035_18_only_google_hosts_over_the_guard(monkeypatch, key):
    for url in ("https://evil.invalid/token", "http://sheets.googleapis.com/v4", "https://sheets.googleapis.com:8443/v4",
                "https://metadata.google.internal/computeMetadata/v1/"):
        with pytest.raises(egress.EgressError):
            egress.check_url(url, sheets.HOSTS)
    monkeypatch.setattr(egress.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("169.254.169.254", 443))])
    with pytest.raises(egress.EgressError):
        egress.check_url("https://sheets.googleapis.com/v4/spreadsheets/x", sheets.HOSTS)
    # The connector turns a refused destination into a run error, not a crash.
    connector = sheets.make_connector(lambda: account(key), tokens=sheets.TokenCache())
    with pytest.raises(sync.SyncFailed) as exc:
        connector(source(), None)
    assert exc.value.code == "egress_refused"


def test_nc_035_19_api_shows_only_the_service_account_email(yctx, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ONE_GOOGLE_SA_EMAIL", EMAIL)
    body = yctx["client"].get("/org/data-sources/connectors").json()
    assert body["google_sheets"] == {"service_account_email": EMAIL}
    monkeypatch.setenv("ONE_GOOGLE_SA_EMAIL", "<script>@x.com")
    assert yctx["client"].get("/org/data-sources/connectors").json()["google_sheets"]["service_account_email"] is None
    with yctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='viewer' WHERE id=:id"), {"id": yctx["member_viewer"]})
    assert sign_in(yctx, "viewer").get("/org/data-sources/connectors").status_code == 403


def test_nc_035_20_service_account_key_only_in_the_sync_service():
    root = os.path.join(os.path.dirname(__file__), "..", "..")
    with open(os.path.join(root, "compose.yaml"), encoding="utf-8") as f:
        compose = f.read()
    services, current = {}, None
    for line in compose.splitlines():
        if line.startswith("  ") and not line.startswith("   ") and line.strip().endswith(":"):
            current = line.strip()[:-1]
            services[current] = ""
        elif current:
            services[current] += line + "\n"
    assert "ONE_GOOGLE_SA_KEY_B64" in services["sync"]
    assert all("ONE_GOOGLE_SA_KEY_B64" not in services[s] for s in services if s != "sync")
    with open(os.path.join(os.path.dirname(__file__), "main.py"), encoding="utf-8") as f:
        assert "ONE_GOOGLE_SA_KEY_B64" not in f.read()

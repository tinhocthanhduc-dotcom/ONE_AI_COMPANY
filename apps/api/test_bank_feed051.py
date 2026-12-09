"""ONE-051 bank feed (SePay/Casso -> ONE's ledger): synthetic data in isolated PostgreSQL only."""
# Fixtures are imported from test_budget, so pytest arguments shadow the imports.
# ruff: noqa: F811
import hashlib
import hmac
import json
import threading
import time
from uuid import uuid4

import bank_feed
import bank_feed_api
import httpx
import pytest
from main import _buckets, engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from tenant import TenantContext, tenant_transaction
from test_auth import sign_in
from test_budget import budget_context, context  # noqa: F401
from test_ledger import TABLES, as_role, customer, invoice

SEPAY_SECRET = "sepay-secret-0123456789"
CASSO_SECRET = "casso-secret-0123456789"
ACCOUNT = "1017588888"


@pytest.fixture
def bctx(budget_context, monkeypatch):
    ctx = budget_context
    monkeypatch.setenv("ONE_HOUSE_ORG_ID", str(ctx["a"]))
    for key, value in {"BANKFEED_SEPAY_ENABLED": "1", "BANKFEED_CASSO_ENABLED": "1",
                       "BANKFEED_SEPAY_WEBHOOK_SECRET": SEPAY_SECRET, "BANKFEED_CASSO_WEBHOOK_SECRET": CASSO_SECRET,
                       "BANKFEED_ACCOUNT_NUMBER": ACCOUNT, "BANKFEED_SEPAY_API_TOKEN": "t" * 64,
                       "BANKFEED_CASSO_API_TOKEN": "k" * 40}.items():
        monkeypatch.setenv(key, value)
    yield ctx
    with ctx["admin"].begin() as c:
        c.execute(text("DELETE FROM bank_transactions WHERE organization_id IN (:a,:b)"), ctx)
        for table in TABLES:
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a,:b)"), ctx)


def sepay_body(txn_id=92704, amount=2_000_000, content="ONE-2026-0001 chuyen tien", account=ACCOUNT, kind="in"):
    return {"id": txn_id, "gateway": "Vietcombank", "transactionDate": "2026-11-20 11:08:33", "accountNumber": account,
            "subAccount": "", "code": None, "content": content, "transferType": kind, "description": "NGUYEN VAN A",
            "transferAmount": amount, "accumulated": 0, "referenceCode": "FT1"}


def sepay_post(client, body, secret=SEPAY_SECRET, ts=None, raw=None):
    raw = raw if raw is not None else json.dumps(body).encode()
    ts = str(int(time.time()) if ts is None else ts)
    sig = hmac.new(secret.encode(), ts.encode() + b"." + raw, hashlib.sha256).hexdigest()
    return client.post("/webhooks/bank/sepay", content=raw, headers={
        "content-type": "application/json", "x-sepay-timestamp": ts, "x-sepay-signature": f"sha256={sig}"})


def casso_post(client, data, secret=CASSO_SECRET, ascii_only=True, ts=None):
    body = {"error": 0, "data": data}
    ts = int(time.time() * 1000) if ts is None else ts
    message = f"{ts}.{json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=ascii_only)}"
    sig = hmac.new(secret.encode(), message.encode(), hashlib.sha512).hexdigest()
    return client.post("/webhooks/bank/casso", content=json.dumps(body, ensure_ascii=False).encode(),
                       headers={"content-type": "application/json", "x-casso-signature": f"t={ts},v1={sig}"})


def casso_data(txn_id=555, amount=2_000_000, description="ONE 2026 0001 thanh toán"):
    return {"id": txn_id, "reference": "FT2", "description": description, "amount": amount, "runningBalance": 0,
            "transactionDateTime": "2026-11-21 09:00:00", "accountNumber": ACCOUNT, "bankName": "VPBank"}


def rows(ctx):
    with ctx["admin"].connect() as c:
        return [dict(r) for r in c.execute(text("SELECT * FROM bank_transactions WHERE organization_id=:a ORDER BY received_at"), ctx).mappings()]


def payments(ctx):
    with ctx["admin"].connect() as c:
        return [dict(r) for r in c.execute(text("SELECT * FROM ledger_payments WHERE organization_id=:a"), ctx).mappings()]


class FakeClient:
    """Stands in for the provider API; answers per transaction id."""

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def get(self, url, headers):
        self.calls.append((url, headers))
        answer = self.answers.get(url.rsplit("/", 1)[1])
        if isinstance(answer, Exception):
            raise answer
        if answer is None:
            return httpx.Response(404, json={})
        return answer


def sepay_api(txn_id, amount=2_000_000, content="ONE-2026-0001 chuyen tien", out=0):
    return httpx.Response(200, json={"status": 200, "error": None, "transaction": {
        "id": str(txn_id), "amount_in": f"{amount}.00", "amount_out": f"{out}.00", "transaction_content": content}})


def process(ctx, client):
    return bank_feed.process(engine(), ctx["a"], client)


def open_invoice(ctx, amount=2_000_000):
    client = sign_in(ctx)
    cust = customer(client, f"Khách {uuid4().hex[:6]}")
    return invoice(client, cust, amount)


def test_nc_051_01_off_by_default_and_without_settings(bctx, monkeypatch):
    client = bctx["client"]
    monkeypatch.setenv("BANKFEED_SEPAY_ENABLED", "0")
    assert sepay_post(client, sepay_body()).status_code == 404
    monkeypatch.setenv("BANKFEED_SEPAY_ENABLED", "1")
    monkeypatch.setenv("BANKFEED_SEPAY_WEBHOOK_SECRET", "short")
    assert sepay_post(client, sepay_body(), secret="short").status_code == 404
    monkeypatch.setenv("BANKFEED_SEPAY_WEBHOOK_SECRET", SEPAY_SECRET)
    monkeypatch.delenv("BANKFEED_ACCOUNT_NUMBER")
    assert sepay_post(client, sepay_body()).status_code == 404
    monkeypatch.setenv("BANKFEED_ACCOUNT_NUMBER", ACCOUNT)
    monkeypatch.delenv("ONE_HOUSE_ORG_ID")
    assert sepay_post(client, sepay_body()).status_code == 404
    assert client.post("/webhooks/bank/vcb", content=b"{}").status_code == 404
    assert rows(bctx) == []


def test_nc_051_02_sepay_signature_window_and_tamper(bctx):
    client = bctx["client"]
    good = sepay_post(client, sepay_body())
    assert good.status_code == 200 and good.json() == {"success": True}
    assert len(rows(bctx)) == 1
    raw = json.dumps(sepay_body(txn_id=2)).encode()
    for response in (
        sepay_post(client, sepay_body(txn_id=3), secret="wrong-secret-0123456789"),
        sepay_post(client, sepay_body(txn_id=4), ts=int(time.time()) - 301),
        sepay_post(client, sepay_body(txn_id=5), ts=int(time.time()) + 301),
        client.post("/webhooks/bank/sepay", content=raw.replace(b"2000000", b"9000000"), headers={
            "x-sepay-timestamp": str(int(time.time())),
            "x-sepay-signature": "sha256=" + hmac.new(SEPAY_SECRET.encode(), str(int(time.time())).encode() + b"." + raw,
                                                      hashlib.sha256).hexdigest()}),
        client.post("/webhooks/bank/sepay", content=raw, headers={"authorization": f"Apikey {SEPAY_SECRET}"}),
    ):
        assert response.status_code == 401
    assert len(rows(bctx)) == 1
    with bctx["admin"].connect() as c:
        refused = c.scalar(text("SELECT count(*) FROM audit_events WHERE organization_id=:a AND action='bank_feed.webhook_refused'"), bctx)
    assert refused == 5


def test_nc_051_03_repeat_is_stored_once(bctx):
    client = bctx["client"]
    for _ in range(3):
        assert sepay_post(client, sepay_body()).json() == {"success": True}
    stored = rows(bctx)
    assert len(stored) == 1 and stored[0]["status"] == "received" and stored[0]["account_tail"] == "8888"
    assert stored[0]["amount_minor"] == 2_000_000 and str(stored[0]["occurred_on"]) == "2026-11-20"


def test_nc_051_04_outgoing_other_account_and_bad_shape_not_stored(bctx):
    client = bctx["client"]
    assert sepay_post(client, sepay_body(txn_id=10, kind="out")).status_code == 200
    assert sepay_post(client, sepay_body(txn_id=11, account="999999999")).status_code == 200
    assert sepay_post(client, sepay_body(txn_id=12, amount=-5)).status_code == 200
    assert sepay_post(client, {**sepay_body(txn_id=13), "id": "12a"}).status_code == 200
    assert rows(bctx) == []


def test_nc_051_05_casso_signature(bctx):
    client = bctx["client"]
    assert casso_post(client, casso_data(txn_id=1)).status_code == 200
    assert casso_post(client, casso_data(txn_id=2), ascii_only=False).status_code == 200
    assert casso_post(client, casso_data(txn_id=3), secret="wrong-secret-0123456789").status_code == 401
    assert casso_post(client, casso_data(txn_id=4), ts=int(time.time() * 1000) - 301_000).status_code == 401
    assert casso_post(client, {**casso_data(txn_id=5), "amount": -100}).status_code == 200
    assert [r["provider_txn_id"] for r in rows(bctx)] == ["1", "2"]
    assert rows(bctx)[0]["content"] == "ONE 2026 0001 thanh toán"


def test_nc_051_06_confirmed_exact_payment_is_recorded(bctx):
    inv = open_invoice(bctx)
    number = inv["number"]
    client = bctx["client"]
    content = f"{number.replace('-', '')} NGUYEN VAN A CK"
    assert sepay_post(client, sepay_body(txn_id=777, content=content)).status_code == 200
    fake = FakeClient({"777": sepay_api(777, content=content)})
    assert process(bctx, fake)["matched"] == 1
    assert fake.calls[0][0] == "https://my.sepay.vn/userapi/transactions/details/777"
    assert fake.calls[0][1]["Authorization"] == "Bearer " + "t" * 64
    (row,) = rows(bctx)
    (pay,) = payments(bctx)
    assert row["status"] == "matched" and row["payment_id"] == pay["id"] and str(row["invoice_id"]) == inv["id"]
    assert pay["amount_minor"] == 2_000_000 and pay["method"] == "bank" and pay["reference"] == "sepay:777"
    assert pay["created_by"] == bctx["owner"]
    summary = client.get("/org/ledger/summary", params={"from": "2026-11-01", "to": "2026-11-30"}).json()
    assert summary["pnl"]["collected_minor"] == 2_000_000 and summary["position"]["receivables_minor"] == 0
    # A second pass and a replayed webhook change nothing.
    assert sepay_post(client, sepay_body(txn_id=777, content=content)).status_code == 200
    assert process(bctx, fake) == {"matched": 0, "unmatched": 0, "rejected": 0, "retry": 0}
    assert len(payments(bctx)) == 1


@pytest.mark.parametrize(("content", "amount", "issue", "reason"), [
    ("{n} chuyen tien", 1_999_999, True, "amount_mismatch"),
    ("{n} chuyen tien", 2_000_001, True, "amount_mismatch"),
    ("chuyen tien dich vu", 2_000_000, True, "no_invoice_code"),
    ("{n} va ONE-2026-9999", 2_000_000, True, "many_invoice_codes"),
    ("ONE-2026-9998", 2_000_000, True, "invoice_not_found"),
    ("{n}", 2_000_000, False, "invoice_not_open"),
    ("X{n}1", 2_000_000, True, "no_invoice_code"),
])
def test_nc_051_07_no_exact_match_waits_for_owner(bctx, content, amount, issue, reason):
    client = sign_in(bctx)
    cust = customer(client, "Khách")
    inv = invoice(client, cust, 2_000_000, issue_it=issue)
    text_ = content.format(n=inv["number"])
    assert sepay_post(client, sepay_body(txn_id=31, amount=amount, content=text_)).status_code == 200
    counts = process(bctx, FakeClient({"31": sepay_api(31, amount=amount, content=text_)}))
    assert counts["unmatched"] == 1
    (row,) = rows(bctx)
    assert row["status"] == "unmatched" and row["reason"] == reason and row["payment_id"] is None
    assert payments(bctx) == []


def test_nc_051_08_provider_confirmation(bctx):
    inv = open_invoice(bctx)
    client = bctx["client"]
    content = f"{inv['number']} CK"
    for txn in (41, 42, 43, 44, 45):
        assert sepay_post(client, sepay_body(txn_id=txn, content=content)).status_code == 200
    # 42 has already been asked for until the last not-found attempt.
    with bctx["admin"].begin() as c:
        c.execute(text("UPDATE bank_transactions SET confirm_attempts=:n WHERE provider_txn_id='42'"),
                  {"n": bank_feed.NOT_FOUND_ATTEMPTS - 1})
    fake = FakeClient({"41": sepay_api(41, amount=1_000_000, content=content),   # different amount
                       "42": None,                                                # unknown to the provider
                       "43": sepay_api(43, content=content, out=2_000_000),       # not incoming
                       "44": sepay_api(44, content="ONE-2026-0777"),              # names another invoice
                       "45": httpx.ConnectError("down")})
    counts = process(bctx, fake)
    assert counts == {"matched": 0, "unmatched": 0, "rejected": 4, "retry": 1}
    by_id = {r["provider_txn_id"]: r for r in rows(bctx)}
    assert [by_id[t]["reason"] for t in ("41", "42", "43", "44")] == ["confirm_mismatch", "not_found", "confirm_mismatch", "confirm_mismatch"]
    assert by_id["45"]["status"] == "received" and by_id["45"]["confirm_attempts"] == 1
    # Unreachable until the attempts run out: the owner decides, nothing is recorded.
    with bctx["admin"].begin() as c:
        c.execute(text("UPDATE bank_transactions SET confirm_attempts=:n, next_attempt_at=now() WHERE provider_txn_id='45'"),
                  {"n": bank_feed.MAX_ATTEMPTS - 1})
    assert process(bctx, fake)["unmatched"] == 1
    assert {r["provider_txn_id"]: (r["status"], r["reason"]) for r in rows(bctx)}["45"] == ("unmatched", "confirm_failed")
    assert payments(bctx) == []


def test_nc_051_09_no_api_token_never_records(bctx, monkeypatch):
    inv = open_invoice(bctx)
    monkeypatch.delenv("BANKFEED_SEPAY_API_TOKEN")
    assert sepay_post(bctx["client"], sepay_body(txn_id=51, content=inv["number"])).status_code == 200
    fake = FakeClient({"51": sepay_api(51, content=inv["number"])})
    assert process(bctx, fake)["retry"] == 1
    assert fake.calls == [] and payments(bctx) == []


def test_nc_051_10_owner_assigns_or_ignores(bctx):
    inv = open_invoice(bctx, amount=3_000_000)
    client = bctx["client"]
    for txn, content in ((61, "chuyen tien"), (62, "hoan tien"), (63, "khong ro")):
        assert sepay_post(client, sepay_body(txn_id=txn, content=content)).status_code == 200
    process(bctx, FakeClient({str(t): sepay_api(t, content=c) for t, c in ((61, "chuyen tien"), (62, "hoan tien"), (63, "khong ro"))}))
    listed = client.get("/org/ledger/bank-transactions").json()
    ids = {r["provider_txn_id"]: r["id"] for r in listed}
    assert all(r["status"] == "unmatched" for r in listed)
    ok = client.post(f"/org/ledger/bank-transactions/{ids['61']}/assign", json={"invoice_id": inv["id"]})
    assert ok.status_code == 200, ok.text
    # Partial payment of 2tr on a 3tr invoice; a second 2tr transfer would exceed the balance.
    assert client.post(f"/org/ledger/bank-transactions/{ids['63']}/assign", json={"invoice_id": inv["id"]}).status_code == 409
    assert client.post(f"/org/ledger/bank-transactions/{ids['61']}/assign", json={"invoice_id": inv["id"]}).status_code == 409
    assert client.post(f"/org/ledger/bank-transactions/{ids['62']}/ignore", json={"reason": "  "}).status_code == 422
    assert client.post(f"/org/ledger/bank-transactions/{ids['62']}/ignore", json={"reason": "Hoàn tiền"}).status_code == 200
    assert client.post(f"/org/ledger/bank-transactions/{ids['62']}/assign", json={"invoice_id": inv["id"]}).status_code == 409
    (pay,) = payments(bctx)
    assert pay["amount_minor"] == 2_000_000 and pay["reference"] == "sepay:61"
    # After the owner voids that payment, the transfer can be assigned again.
    assert client.post(f"/org/ledger/payments/{pay['id']}/void", json={"reason": "Nhầm"}).status_code == 200
    assert client.post(f"/org/ledger/bank-transactions/{ids['61']}/assign", json={"invoice_id": inv["id"]}).status_code == 200
    statuses = {r["provider_txn_id"]: r["status"] for r in rows(bctx)}
    assert statuses == {"61": "assigned", "62": "ignored", "63": "unmatched"}


def test_nc_051_11_roles_and_other_organizations(bctx, monkeypatch):
    open_invoice(bctx)
    assert sepay_post(bctx["client"], sepay_body(txn_id=71, content="x")).status_code == 200
    process(bctx, FakeClient({"71": sepay_api(71, content="x")}))
    (row,) = rows(bctx)
    admin = as_role(bctx, "admin")
    assert len(admin.get("/org/ledger/bank-transactions").json()) == 1
    assert admin.post(f"/org/ledger/bank-transactions/{row['id']}/ignore", json={"reason": "x"}).status_code == 403
    inv_id = admin.get("/org/ledger/invoices").json()[0]["id"]
    assert admin.post(f"/org/ledger/bank-transactions/{row['id']}/assign", json={"invoice_id": inv_id}).status_code == 403
    operator = as_role(bctx, "operator")
    assert operator.get("/org/ledger/bank-transactions").status_code == 403
    owner = sign_in(bctx)
    monkeypatch.setenv("ONE_HOUSE_ORG_ID", str(bctx["b"]))
    assert owner.get("/org/ledger/bank-transactions").status_code == 404
    assert owner.post(f"/org/ledger/bank-transactions/{row['id']}/ignore", json={"reason": "x"}).status_code == 404


def test_nc_051_12_database_guards(bctx):
    assert sepay_post(bctx["client"], sepay_body(txn_id=81, content="x")).status_code == 200
    (row,) = rows(bctx)
    statements = [
        ("UPDATE bank_transactions SET amount_minor=1 WHERE id=:id", ProgrammingError),
        ("UPDATE bank_transactions SET content='ONE-2026-0001' WHERE id=:id", ProgrammingError),
        ("DELETE FROM bank_transactions WHERE id=:id", ProgrammingError),
        (("INSERT INTO bank_transactions(id, organization_id, provider, provider_txn_id, amount_minor, occurred_on, status) "
         "VALUES (gen_random_uuid(), :org, 'sepay', '99', 1, now(), 'matched')"), ProgrammingError),
        ("UPDATE bank_transactions SET status='ignored', note='x', resolved_at=now(), resolved_by=:user WHERE id=:id", DBAPIError),
        ("UPDATE bank_transactions SET status='assigned' WHERE id=:id", DBAPIError),
        ("UPDATE bank_transactions SET status='matched', confirmed_at=now() WHERE id=:id", DBAPIError),
    ]
    for sql, error in statements:
        with pytest.raises(error), tenant_transaction(engine(), TenantContext(bctx["a"])) as c:
            c.execute(text(sql), {"id": row["id"], "org": bctx["a"], "user": bctx["owner"]})
    # Rows of the ONE organization are invisible to another tenant.
    with tenant_transaction(engine(), TenantContext(bctx["b"])) as c:
        assert c.scalar(text("SELECT count(*) FROM bank_transactions")) == 0
    with bctx["admin"].connect() as c:
        assert c.scalar(text("SELECT status FROM bank_transactions WHERE id=:id"), {"id": row["id"]}) == "received"


def test_nc_051_13_concurrent_passes_record_once(bctx):
    inv = open_invoice(bctx)
    assert sepay_post(bctx["client"], sepay_body(txn_id=91, content=inv["number"])).status_code == 200
    gate = threading.Barrier(4)
    results = []

    class Slow(FakeClient):
        def get(self, url, headers):
            time.sleep(0.2)
            return super().get(url, headers)

    def run():
        gate.wait()
        results.append(process(bctx, Slow({"91": sepay_api(91, content=inv["number"])})))

    threads = [threading.Thread(target=run) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    # Every pass finished cleanly (no pass ran into the row another one held) and one recorded it.
    assert len(results) == 4 and sum(r["matched"] for r in results) == 1
    assert len(payments(bctx)) == 1


def test_nc_051_14_body_limit_and_rate_limit(bctx):
    client = bctx["client"]
    big = b'{"x":"' + b"a" * bank_feed.MAX_BODY + b'"}'
    assert client.post("/webhooks/bank/sepay", content=big).status_code == 413
    _buckets.clear()
    codes = [client.post("/webhooks/bank/sepay", content=b"{}", headers={"x-sepay-timestamp": "1"}).status_code
             for _ in range(70)]
    assert codes.count(401) == 60 and codes.count(429) == 10
    _buckets.clear()


def test_invoice_numbers_variants():
    assert bank_feed.invoice_numbers("ck ONE-2026-0012 abc") == ["ONE-2026-0012"]
    assert bank_feed.invoice_numbers("one20260012") == ["ONE-2026-0012"]
    assert bank_feed.invoice_numbers("ONE.2026.12345") == ["ONE-2026-12345"]
    assert bank_feed.invoice_numbers("ONE 2026 0012 ONE-2026-0012") == ["ONE-2026-0012"]
    assert bank_feed.invoice_numbers("PHONE20260012") == []
    assert bank_feed.invoice_numbers("ONE-2026-0012345") == []
    assert bank_feed.invoice_numbers("ＯＮＥ２０２６００１２") == ["ONE-2026-0012"]


def test_nc_051_15_not_found_is_asked_again_before_rejecting(bctx):
    """Review #125 L3: the provider's API can lag behind its webhook."""
    inv = open_invoice(bctx)
    assert sepay_post(bctx["client"], sepay_body(txn_id=101, content=inv["number"])).status_code == 200
    for attempt in range(1, bank_feed.NOT_FOUND_ATTEMPTS):
        assert process(bctx, FakeClient({"101": None}))["retry"] == 1
        (row,) = rows(bctx)
        assert row["status"] == "received" and row["confirm_attempts"] == attempt
        with bctx["admin"].begin() as c:
            c.execute(text("UPDATE bank_transactions SET next_attempt_at=now() WHERE provider_txn_id='101'"))
    # Now the provider has it: recorded on the next pass.
    assert process(bctx, FakeClient({"101": sepay_api(101, content=inv["number"])}))["matched"] == 1
    assert len(payments(bctx)) == 1


def test_nc_051_16_unsigned_flood_does_not_block_signed_webhooks(bctx, monkeypatch):
    """Review #125 L4: bad requests from many addresses neither use the provider allowance nor flood audit."""
    client = bctx["client"]
    # Each request appears to come from the address in this test header.
    monkeypatch.setattr(bank_feed_api, "client_ip", lambda request: request.headers.get("x-test-ip", "198.51.100.1"))
    _buckets.clear()
    for i in range(bank_feed_api.WEBHOOK_PER_MINUTE + 5):
        response = client.post("/webhooks/bank/sepay", content=b"{}",
                               headers={"x-sepay-timestamp": "1", "x-test-ip": f"203.0.113.{i % 250}"})
        assert response.status_code in (401, 429)
    assert sepay_post(client, sepay_body(txn_id=111, content="x")).status_code == 200
    with bctx["admin"].connect() as c:
        refused = c.scalar(text("SELECT count(*) FROM audit_events WHERE organization_id=:a AND action='bank_feed.webhook_refused'"), bctx)
    assert refused == bank_feed_api.REFUSED_AUDIT_PER_MINUTE
    _buckets.clear()


def test_nc_051_17_providers_off_without_settings():
    """Review #125 L2: unset means off."""
    assert bank_feed.enabled("sepay", {}) is False and bank_feed.enabled("casso", {}) is False
    assert bank_feed.any_enabled({}) is False
    assert bank_feed.enabled("sepay", {"BANKFEED_SEPAY_ENABLED": "true"}) is False
    assert bank_feed.webhook_secret("sepay", {}) is None and bank_feed.account_number({}) is None


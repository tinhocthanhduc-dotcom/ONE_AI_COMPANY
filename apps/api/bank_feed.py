"""Money arriving in ONE's bank account (ONE-051, ADR-0006): SePay/Casso webhooks -> ONE's ledger.

Three steps, all in code (no model):
1. The API verifies the webhook signature (HMAC over the raw body, 5-minute window, constant-time
   compare) and stores the incoming transfer once per provider transaction id.
2. The worker asks the provider's API for the same transaction id; only a transaction the provider
   confirms with the same amount and content goes on.
3. The worker records a ledger payment only when the content names exactly one ONE invoice number,
   that invoice is issued, and the amount equals what is still owed. Anything else waits for the
   owner to assign or ignore it on the ledger page.

Records only: nothing here moves money or sends anything. Off unless BANKFEED_<PROVIDER>_ENABLED=1.
"""
import hashlib
import hmac
import json
import logging
import os
import re
import time
import unicodedata
from datetime import datetime, timedelta
from uuid import uuid4

import audit
import egress
import ledger
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

LOGGER = logging.getLogger("one.bank_feed")
PROVIDERS = ("sepay", "casso")
MAX_BODY = 16384
WINDOW_SECONDS = 300
MAX_CONTENT = 500
MAX_ATTEMPTS = 12
# A transaction the provider's API does not show yet (its webhook can run ahead of it) is asked again
# with backoff before it is rejected (review #125 L3).
NOT_FOUND_ATTEMPTS = 5
BATCH = 20
API_HOSTS = {"sepay": "my.sepay.vn", "casso": "oauth.casso.vn"}
# ONE-YYYY-NNNN; banks often drop the hyphens or turn them into spaces/dots.
INVOICE_CODE = re.compile(r"(?<![A-Z0-9])ONE[\s._-]*(20[0-9]{2})[\s._-]*([0-9]{4,6})(?![0-9])")


class Rejected(ValueError):
    """The webhook is not accepted; nothing was stored."""


def enabled(provider, env=None):
    env = os.environ if env is None else env
    return provider in PROVIDERS and env.get(f"BANKFEED_{provider.upper()}_ENABLED", "0") == "1"


def account_number(env=None):
    """ONE's receiving account (digits); transfers to any other account are not stored."""
    env = os.environ if env is None else env
    value = re.sub(r"\s", "", env.get("BANKFEED_ACCOUNT_NUMBER", ""))
    return value if re.fullmatch(r"[0-9A-Za-z]{4,30}", value) else None


def webhook_secret(provider, env=None):
    env = os.environ if env is None else env
    value = env.get(f"BANKFEED_{provider.upper()}_WEBHOOK_SECRET", "")
    return value if len(value) >= 16 else None


def api_token(provider, env=None):
    env = os.environ if env is None else env
    value = env.get(f"BANKFEED_{provider.upper()}_API_TOKEN", "").strip()
    return value if 16 <= len(value) <= 512 and value.isascii() and " " not in value else None


# 1. Signature ------------------------------------------------------------------------------------

def _fresh(timestamp_seconds, now):
    return abs(now - timestamp_seconds) <= WINDOW_SECONDS


def verify_sepay(raw, headers, secret, now=None):
    """X-SePay-Signature: sha256=<hex of HMAC-SHA256(secret, '{X-SePay-Timestamp}.{raw body}')>."""
    now = time.time() if now is None else now
    ts = headers.get("x-sepay-timestamp", "")
    sig = headers.get("x-sepay-signature", "")
    if not re.fullmatch(r"[0-9]{9,11}", ts) or not _fresh(int(ts), now):
        raise Rejected("stale")
    if not sig.startswith("sha256="):
        raise Rejected("signature")
    expected = hmac.new(secret.encode(), ts.encode() + b"." + raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig[7:].strip().lower()):
        raise Rejected("signature")


def verify_casso(raw, headers, secret, now=None):
    """X-Casso-Signature: t=<ms>,v1=<hex of HMAC-SHA512(secret, '{t}.{body JSON with sorted keys}')>.

    Casso signs its JSON re-serialized with sorted keys (its published verifier), not the raw bytes;
    both escaped and unescaped non-ASCII forms are tried, each with the secret key.
    """
    now = time.time() if now is None else now
    parts = dict(p.strip().split("=", 1) for p in headers.get("x-casso-signature", "").split(",") if "=" in p)
    ts, sig = parts.get("t", ""), parts.get("v1", "").lower()
    if not re.fullmatch(r"[0-9]{12,14}", ts) or not _fresh(int(ts) / 1000, now):
        raise Rejected("stale")
    if not re.fullmatch(r"[0-9a-f]{128}", sig):
        raise Rejected("signature")
    try:
        body = json.loads(raw)
    except ValueError:
        raise Rejected("signature") from None
    ok = False
    for ascii_only in (True, False):
        message = f"{int(ts)}.{json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=ascii_only)}"
        expected = hmac.new(secret.encode(), message.encode(), hashlib.sha512).hexdigest()
        ok = hmac.compare_digest(expected, sig) or ok
    if not ok:
        raise Rejected("signature")


VERIFY = {"sepay": verify_sepay, "casso": verify_casso}


# 2. Parsing ----------------------------------------------------------------------------------------

def clean_content(value):
    value = unicodedata.normalize("NFC", value if isinstance(value, str) else "")
    value = "".join(" " if (ord(ch) < 32 or ch in "  \u007f") else ch for ch in value)
    return " ".join(value.split())[:MAX_CONTENT]


def _amount(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,13}(\.0+)?", value.strip()):
        return int(value.strip().split(".")[0])
    return None


def _day(value):
    """'YYYY-MM-DD HH:MM:SS' (provider local time, Vietnam) -> date."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.strip().replace("T", " ")[:19]).date()
    except ValueError:
        return None


def _digits(value):
    return re.sub(r"[^0-9A-Za-z]", "", value) if isinstance(value, str) else ""


def parse(provider, body):
    """Webhook JSON -> dict of the incoming transfer, None for a transfer to ignore (outgoing), or Rejected."""
    if not isinstance(body, dict):
        raise Rejected("shape")
    if provider == "sepay":
        if body.get("transferType") != "in":
            return None
        txn = {"id": body.get("id"), "amount": _amount(body.get("transferAmount")),
               "day": _day(body.get("transactionDate")), "content": body.get("content"),
               "account": body.get("accountNumber"), "sub": body.get("subAccount")}
    else:
        data = body.get("data")
        if body.get("error") not in (0, "0") or not isinstance(data, dict):
            raise Rejected("shape")
        amount = _amount(data.get("amount"))
        if amount is not None and amount <= 0:
            return None
        txn = {"id": data.get("id"), "amount": amount, "day": _day(data.get("transactionDateTime")),
               "content": data.get("description"), "account": data.get("accountNumber"),
               "sub": data.get("virtualAccountNumber")}
    raw_id = txn["id"]
    if isinstance(raw_id, bool) or not isinstance(raw_id, (int, str)) or not re.fullmatch(r"[0-9]{1,20}", str(raw_id)):
        raise Rejected("shape")
    if txn["amount"] is None or not 1 <= txn["amount"] <= ledger.MAX_AMOUNT or txn["day"] is None:
        raise Rejected("shape")
    if not isinstance(txn["content"], str):
        raise Rejected("shape")
    return {"provider_txn_id": str(raw_id), "amount_minor": txn["amount"], "occurred_on": txn["day"],
            "content": clean_content(txn["content"]), "account": _digits(txn["account"]), "sub": _digits(txn["sub"])}


def to_our_account(txn, account):
    return account is not None and account in (txn["account"], txn["sub"])


def store(engine, house, provider, txn):
    """Insert once; True when new, False for a repeat of the same provider transaction."""
    with tenant_transaction(engine, TenantContext(house)) as c:
        row_id = c.scalar(text("""INSERT INTO bank_transactions(id, organization_id, provider, provider_txn_id, amount_minor,
            occurred_on, content, account_tail)
          VALUES (:id, :org, :provider, :txn, :amount, :on, :content, :tail)
          ON CONFLICT (organization_id, provider, provider_txn_id) DO NOTHING RETURNING id"""),
                          {"id": uuid4(), "org": house, "provider": provider, "txn": txn["provider_txn_id"],
                           "amount": txn["amount_minor"], "on": txn["occurred_on"], "content": txn["content"],
                           "tail": txn["account"][-4:] if txn["account"].isdigit() else ""})
        if row_id is not None:
            audit.record(c, house, "bank_feed.received", actor_type="system", target_type="bank_transaction",
                         target_id=row_id, metadata={"provider": provider, "amount_minor": txn["amount_minor"]})
    return row_id is not None


# 3. Confirmation with the provider -----------------------------------------------------------------

class Unavailable(RuntimeError):
    """Provider API not reachable or not usable now; try again later."""


def fetch(provider, txn_id, token, client):
    """The provider's own record of the transaction: dict(amount_minor, content, incoming), or None if not found."""
    if provider == "sepay":
        url = f"https://{API_HOSTS['sepay']}/userapi/transactions/details/{txn_id}"
        headers = {"Authorization": f"Bearer {token}"}
    else:
        url = f"https://{API_HOSTS['casso']}/v2/transactions/{txn_id}"
        headers = {"Authorization": f"Apikey {token}"}
    try:
        response = client.get(url, headers=headers)
    except Exception as exc:  # network, egress refusal, TLS
        raise Unavailable("request failed") from exc
    if response.status_code == 404:
        return None
    if response.status_code != 200 or len(response.content) > 65536:
        raise Unavailable(f"status {response.status_code}")
    try:
        body = response.json()
    except ValueError:
        raise Unavailable("not json") from None
    if provider == "sepay":
        item = body.get("transaction") if isinstance(body, dict) else None
        if not isinstance(item, dict):
            return None
        amount_in, amount_out = _amount(item.get("amount_in")), _amount(item.get("amount_out")) or 0
        if str(item.get("id")) != str(txn_id) or amount_in is None:
            return None
        return {"amount_minor": amount_in, "incoming": amount_in > 0 and amount_out == 0,
                "content": clean_content(item.get("transaction_content"))}
    item = body.get("data") if isinstance(body, dict) and body.get("error") in (0, "0") else None
    if not isinstance(item, dict) or str(item.get("id")) != str(txn_id):
        return None
    amount = _amount(item.get("amount"))
    if amount is None:
        return None
    return {"amount_minor": amount, "incoming": amount > 0, "content": clean_content(item.get("description"))}


def confirms(row, remote):
    """The provider's record agrees: incoming, same amount, and names the same invoice numbers."""
    return (remote is not None and remote["incoming"] and remote["amount_minor"] == row["amount_minor"]
            and invoice_numbers(remote["content"]) == invoice_numbers(row["content"]))


# 4. Matching ---------------------------------------------------------------------------------------

def invoice_numbers(content):
    """Distinct invoice numbers ONE-YYYY-NNNN named in a transfer content (normalized)."""
    found = set()
    for year, number in INVOICE_CODE.findall(unicodedata.normalize("NFKC", content).upper()):
        found.add(f"ONE-{year}-{int(number):04d}")
    return sorted(found)


def match(conn, row):
    """(invoice_id, None) when the transfer pays exactly one open invoice in full, else (invoice_id|None, reason)."""
    numbers = invoice_numbers(row["content"])
    if not numbers:
        return None, "no_invoice_code"
    if len(numbers) > 1:
        return None, "many_invoice_codes"
    inv = conn.execute(text("""SELECT i.id, i.status, i.amount_minor - coalesce((SELECT sum(p.amount_minor) FROM ledger_payments p
        WHERE p.organization_id = i.organization_id AND p.invoice_id = i.id AND p.status = 'recorded'), 0) AS balance
      FROM ledger_invoices i WHERE i.number = :n FOR UPDATE OF i"""), {"n": numbers[0]}).mappings().first()
    if inv is None:
        return None, "invoice_not_found"
    if inv["status"] != "issued":
        return inv["id"], "invoice_not_open"
    if inv["balance"] != row["amount_minor"]:
        return inv["id"], "amount_mismatch"
    return inv["id"], None


def recorder(conn):
    """The ONE organization's owner, who keeps the books (ledger payments need a member as creator)."""
    return conn.scalar(text("""SELECT user_id FROM memberships WHERE role = 'owner' AND status = 'active'
      AND deleted_at IS NULL ORDER BY created_at, user_id LIMIT 1"""))


def record_payment(conn, house, row, invoice_id, user, method_note):
    payment_id = uuid4()
    conn.execute(text("""INSERT INTO ledger_payments(id, organization_id, invoice_id, amount_minor, received_on, method,
        reference, created_by) VALUES (:id, :org, :inv, :amount, :on, 'bank', :ref, :user)"""),
                 {"id": payment_id, "org": house, "inv": invoice_id, "amount": row["amount_minor"],
                  "on": row["occurred_on"], "ref": f"{row['provider']}:{row['provider_txn_id']}"[:100], "user": user})
    audit.record(conn, house, "ledger.payment.create", actor_type="system" if method_note == "auto" else "user",
                 actor_id=None if method_note == "auto" else user, target_type="ledger_payment", target_id=payment_id,
                 metadata={"amount_minor": row["amount_minor"], "method": "bank", "bank_transaction": str(row["id"]),
                           "source": method_note})
    return payment_id


def _backoff(attempts):
    return timedelta(minutes=min(2 ** attempts, 360))


def process(engine, house, client, env=None, now=None):
    """Confirm and match due transactions of the ONE organization. Returns counts by outcome."""
    env = os.environ if env is None else env
    counts = {"matched": 0, "unmatched": 0, "rejected": 0, "retry": 0}
    for _ in range(BATCH):
        with tenant_transaction(engine, TenantContext(house)) as c:
            row = c.execute(text("""SELECT * FROM bank_transactions WHERE status = 'received' AND next_attempt_at <= now()
              ORDER BY next_attempt_at, received_at FOR UPDATE SKIP LOCKED LIMIT 1""")).mappings().first()
            if row is None:
                break
            token = api_token(row["provider"], env)
            try:
                if token is None:
                    raise Unavailable("no api token")
                remote = fetch(row["provider"], row["provider_txn_id"], token, client)
            except Unavailable:
                attempts = row["confirm_attempts"] + 1
                if attempts >= MAX_ATTEMPTS:
                    # The owner checks the bank app and decides; nothing is recorded automatically.
                    c.execute(text("""UPDATE bank_transactions SET status='unmatched', reason='confirm_failed',
                        confirm_attempts=:a WHERE id=:id"""), {"a": attempts, "id": row["id"]})
                    counts["unmatched"] += 1
                else:
                    c.execute(text("""UPDATE bank_transactions SET confirm_attempts=:a, next_attempt_at=now() + :wait
                      WHERE id=:id"""), {"a": attempts, "wait": _backoff(attempts), "id": row["id"]})
                    counts["retry"] += 1
                continue
            if remote is None and row["confirm_attempts"] + 1 < NOT_FOUND_ATTEMPTS:
                attempts = row["confirm_attempts"] + 1
                c.execute(text("""UPDATE bank_transactions SET confirm_attempts=:a, next_attempt_at=now() + :wait
                  WHERE id=:id"""), {"a": attempts, "wait": _backoff(attempts), "id": row["id"]})
                counts["retry"] += 1
                continue
            if not confirms(row, remote):
                c.execute(text("""UPDATE bank_transactions SET status='rejected', reason=:r,
                    confirm_attempts=confirm_attempts + 1 WHERE id=:id"""),
                          {"r": "not_found" if remote is None else "confirm_mismatch", "id": row["id"]})
                audit.record(c, house, "bank_feed.rejected", actor_type="system", target_type="bank_transaction",
                             target_id=row["id"], metadata={"provider": row["provider"]})
                counts["rejected"] += 1
                continue
            invoice_id, reason = match(c, row)
            user = recorder(c) if reason is None else None
            if reason is None and user is None:
                reason = "no_owner"
            if reason is not None:
                c.execute(text("""UPDATE bank_transactions SET status='unmatched', reason=:r, invoice_id=:inv,
                    confirmed_at=now(), confirm_attempts=confirm_attempts + 1 WHERE id=:id"""),
                          {"r": reason, "inv": invoice_id, "id": row["id"]})
                counts["unmatched"] += 1
                continue
            payment_id = record_payment(c, house, row, invoice_id, user, "auto")
            c.execute(text("""UPDATE bank_transactions SET status='matched', reason=NULL, invoice_id=:inv, payment_id=:pay,
                confirmed_at=now(), confirm_attempts=confirm_attempts + 1 WHERE id=:id"""),
                      {"inv": invoice_id, "pay": payment_id, "id": row["id"]})
            audit.record(c, house, "bank_feed.matched", actor_type="system", target_type="bank_transaction",
                         target_id=row["id"], metadata={"invoice": str(invoice_id), "amount_minor": row["amount_minor"]})
            counts["matched"] += 1
    return counts


def any_enabled(env=None):
    return any(enabled(p, env) for p in PROVIDERS)


def worker_pass(engine, client, env=None):
    """One worker pass for the ONE organization; no-op when every provider is off or the ledger is off."""
    house = ledger.house_org_id()
    if house is None or not any_enabled(env):
        return None
    return process(engine, house, client, env)


def api_client():
    return egress.guarded_client(set(API_HOSTS.values()), timeout=15.0)


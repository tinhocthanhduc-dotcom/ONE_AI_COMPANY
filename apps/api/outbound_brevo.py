"""Owner-approved bulk marketing e-mail through Brevo (ONE-053, ADR-0006 D6, Founder point 2).

Flow: an admin or owner picks a Marketing draft, edits subject and text and picks up to 200 people
from the consent register (ONE-052) -> POST /org/outbound/email-bulk/prepare creates one pending
`outbound.email_bulk` approval (one text + one list) -> only an owner approves it -> the worker
sends one e-mail per person through the organization's own Brevo account.

Safety rules:
- the Brevo API key is sealed with ONE_CHANNEL_PUBLIC_KEY; only the worker opens it (D3);
- an action names the connection it was approved for; a changed connection is refused;
- every address is opened only through outbound_consent_address(), which answers only while the
  consent is still granted (withdrawn, bounced, complained or erased people are skipped at send time);
- each recipient's row is set to 'sending' and committed before the call to Brevo, so nothing is
  ever sent twice (Brevo has no documented idempotency key, review #107 L3); an ambiguous result is
  'unknown' and is never retried; the action is never retried either (no lookup, no idempotency);
- Decree 91/2020: the subject starts with "[QC]", the sender's name, phone, e-mail, address (and
  website) come right before the opt-out line, the opt-out line is the last part of the e-mail and
  says the person can refuse every advertising e-mail from the sender; one advertising e-mail per
  address per 24 hours from ONE (the decree allows three);
- one-click unsubscribe (RFC 8058) headers point at ONE's own /unsubscribe page (ONE-052);
- https to api.brevo.com only (egress.guarded_client), no redirects followed; a time budget keeps
  the batch inside the worker's lease, unsent people are marked skipped.
"""
import html
import os
import re
import time
from urllib.parse import urlsplit

import consents
import egress
import httpx
import secret_box
from channels import RejectedDelivery, UnknownDelivery
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

ACTION_TYPE = "outbound.email_bulk"
CHANNEL = "brevo"
API = "https://api.brevo.com/v3/smtp/email"
HOSTS = frozenset({"api.brevo.com"})
LABEL = "[QC]"
MAX_RECIPIENTS = 200
MAX_SUBJECT = 150
MAX_BODY = 5000
MAX_FOOTER = 600
DEFAULT_DAILY_LIMIT = 200
MAX_DAILY_LIMIT = 2000
TIMEOUT_SECONDS = 10
BUDGET_SECONDS = 180
MAX_UNCERTAIN_IN_ROW = 3
EXCLUDED_SOURCES = ("website",)  # self sign-up needs double opt-in first (ADR-0006 D6)
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
API_KEY = re.compile(r"^xkeysib-[A-Za-z0-9-]{20,200}$")
PHONE = re.compile(r"^\+?[0-9 .-]{8,20}$")
NAME = re.compile(r"^[^\x00-\x1f\x7f-\x9f<>\"]{1,100}$")
LINE = re.compile(r"^[^\x00-\x1f\x7f-\x9f<>]{1,200}$")
_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f  ]")
PAYLOAD_KEYS = {"subject", "body", "footer", "consent_ids", "connection_id", "source"}
SOURCE_KEYS = {"report_id", "draft_index", "kind"}
STOP_STATUSES = {401: "auth_failed", 402: "quota_exceeded", 403: "permission_missing", 429: "rate_limited"}


class ConfigError(ValueError):
    """The sender identity or API key is not acceptable."""


def check_connection(data, api_key):
    """(config, api key) for a Brevo connection, or ConfigError."""
    api_key = api_key.strip() if isinstance(api_key, str) else ""
    if not API_KEY.fullmatch(api_key):
        raise ConfigError("invalid Brevo API key")
    return check_sender(data), api_key


def check_sender(data):
    """Normalised sender identity, or ConfigError: what Decree 91/2020 Art. 19 requires in every
    advertising e-mail (name, phone, e-mail, address, website if any)."""
    if not isinstance(data, dict):
        raise ConfigError("invalid sender")
    out = {}
    try:
        out["sender_email"] = consents.normalize("email", data.get("sender_email") or "")
    except consents.Invalid:
        raise ConfigError("invalid sender e-mail") from None
    name = (data.get("sender_name") or "").strip()
    phone = (data.get("phone") or "").strip()
    address = (data.get("address") or "").strip()
    website = (data.get("website") or "").strip()
    if not NAME.fullmatch(name):
        raise ConfigError("invalid sender name")
    if not PHONE.fullmatch(phone):
        raise ConfigError("invalid phone")
    if not LINE.fullmatch(address):
        raise ConfigError("invalid address")
    if website:
        parts = urlsplit(website)
        if parts.scheme not in ("http", "https") or not parts.hostname or not LINE.fullmatch(website) \
                or parts.username or parts.password:
            raise ConfigError("invalid website")
    out |= {"sender_name": name, "phone": phone, "address": address, "website": website or None}
    return out


def footer(config):
    """Sender block (Decree 91/2020 Art. 19), shown to the owner in the approval exactly as sent."""
    lines = [config["sender_name"], f"Điện thoại: {config['phone']}", f"Email: {config['sender_email']}",
             f"Địa chỉ: {config['address']}"]
    if config.get("website"):
        lines.append(f"Website: {config['website']}")
    return "\n".join(lines)


def labelled(subject):
    """Subject with the "[QC]" label first (Decree 91/2020 Art. 18)."""
    subject = " ".join(subject.split())
    if subject.upper().startswith(LABEL):
        subject = subject[len(LABEL):].lstrip()
    return f"{LABEL} {subject}" if subject else LABEL


def _uuid(value, name):
    if not isinstance(value, str) or not UUID.fullmatch(value):
        raise ValueError(f"invalid {name}")
    return value


def check_payload(payload):
    """Normalised payload of an outbound.email_bulk action, or ValueError. Shape only."""
    if not isinstance(payload, dict) or not set(payload) <= PAYLOAD_KEYS \
            or not {"subject", "body", "footer", "consent_ids", "connection_id"} <= set(payload):
        raise ValueError("bulk e-mail needs subject, body, footer, consent_ids and connection_id")
    subject, body, foot = payload["subject"], payload["body"], payload["footer"]
    if not isinstance(subject, str) or len(subject) > MAX_SUBJECT or _CONTROLS.search(subject) or "\n" in subject \
            or not subject.startswith(LABEL + " ") or not subject[len(LABEL):].strip():
        raise ValueError("invalid subject")
    if not isinstance(body, str) or not body.strip() or len(body) > MAX_BODY or _CONTROLS.search(body):
        raise ValueError("invalid body")
    if not isinstance(foot, str) or not foot.strip() or len(foot) > MAX_FOOTER or _CONTROLS.search(foot):
        raise ValueError("invalid footer")
    ids = payload["consent_ids"]
    if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_RECIPIENTS:
        raise ValueError("consent_ids must list 1 to 200 people")
    ids = [_uuid(value, "consent id") for value in ids]
    if len(set(ids)) != len(ids) or ids != sorted(ids):
        raise ValueError("consent_ids must be unique and sorted")
    source = payload.get("source")
    if source is not None and (not isinstance(source, dict) or not set(source) <= SOURCE_KEYS):
        raise ValueError("invalid source")
    return {"subject": subject, "body": body, "footer": foot, "consent_ids": ids,
            "connection_id": _uuid(payload["connection_id"], "connection_id")}


def opt_out_line(sender_name, url):
    return (f"Bạn nhận thư này vì đã đồng ý nhận tin từ {sender_name}. "
            f"Để từ chối nhận mọi thư quảng cáo từ {sender_name}, mở liên kết: {url}")


def compose(data, sender_name, url):
    """(text, html) of one recipient's e-mail: body, sender block, then the opt-out line last."""
    plain = f"{data['body'].strip()}\n\n--\n{data['footer']}\n\n{opt_out_line(sender_name, url)}\n"

    def para(block):
        return "<p>" + "<br>".join(html.escape(line) for line in block.split("\n")) + "</p>"

    body = "".join(para(block) for block in re.split(r"\n{2,}", data["body"].strip()) if block.strip())
    opt_out = (f"<p style=\"font-size:12px;color:#555\">Bạn nhận thư này vì đã đồng ý nhận tin từ "
               f"{html.escape(sender_name)}. Để từ chối nhận mọi thư quảng cáo từ {html.escape(sender_name)}, "
               f"<a href=\"{html.escape(url, quote=True)}\">bấm vào đây</a>.</p>")
    rich = (f"<!DOCTYPE html><html><body>{body}<hr>"
            f"<p style=\"font-size:12px;color:#555\">{'<br>'.join(html.escape(x) for x in data['footer'].split(chr(10)))}</p>"
            f"{opt_out}</body></html>")
    return plain, rich


def daily_limit(env):
    """Most recipients per day, over all approved batches of one organization."""
    raw = (env.get("OUTBOUND_BREVO_DAILY_LIMIT") or "").strip()
    try:
        value = int(raw) if raw else DEFAULT_DAILY_LIMIT
    except ValueError:
        return DEFAULT_DAILY_LIMIT
    return min(max(value, 0), MAX_DAILY_LIMIT)


def enabled(env=None):
    env = os.environ if env is None else env
    return env.get("OUTBOUND_BREVO_ENABLED", "0") == "1"


def public_base_url(env=None):
    """https origin where /unsubscribe is reachable from the Internet (ONE_PUBLIC_BASE_URL), or None."""
    env = os.environ if env is None else env
    value = (env.get("ONE_PUBLIC_BASE_URL") or "").strip().rstrip("/")
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.hostname or parts.path or parts.query or parts.fragment \
            or parts.username or parts.password or len(value) > 200:
        return None
    return value


def hash_key_ready(env=None):
    """Review #134 L2: unsubscribe links need ONE_CONTACT_HASH_KEY; without it nothing may be sent."""
    try:
        consents.hash_key(env)
    except consents.NotConfigured:
        return False
    return True


# ---------------------------------------------------------------- worker side

class BrevoChannel:
    """One organization's Brevo account. One request per recipient, results recorded per recipient."""

    name = CHANNEL
    supports_idempotency = False
    supports_lookup = False

    def __init__(self, engine, organization_id, private_key, base_url, *, client_factory=None,
                 budget_seconds=BUDGET_SECONDS, clock=time.monotonic):
        self.engine = engine
        self.organization_id = organization_id
        self._private_key = private_key
        self._base_url = base_url
        self._client_factory = client_factory or (lambda: egress.guarded_client(HOSTS, timeout=TIMEOUT_SECONDS))
        self._budget = budget_seconds
        self._clock = clock

    def _tx(self):
        return tenant_transaction(self.engine, TenantContext(self.organization_id))

    def _connection(self, execution_key, connection_id):
        with self._tx() as c:
            row = c.execute(text("SELECT * FROM outbound_channel_secret(:key)"), {"key": execution_key}).mappings().first()
        if row is None:
            raise RejectedDelivery("not_connected")
        if str(row["connection_id"]) != connection_id:
            raise RejectedDelivery("connection_changed")
        try:
            key = secret_box.open_sealed(self._private_key, row["secret_ciphertext"], self.organization_id,
                                         row["connection_id"], row["secret_key_id"])
            config, key = check_connection(row["config"], key)
        except (secret_box.SecretError, ConfigError, AttributeError):
            raise RejectedDelivery("secret_unavailable") from None
        return config, key

    def _rows(self, execution_key, consent_ids):
        """Action id after creating one pending row per approved person (kept if this is a second attempt)."""
        with self._tx() as c:
            action_id = c.scalar(text("SELECT id FROM outbound_actions WHERE execution_key=:key AND status='sending'"),
                                 {"key": execution_key})
            if action_id is None:
                raise RejectedDelivery("rejected")
            c.execute(text("""INSERT INTO bulk_email_recipients(id, organization_id, action_id, consent_id)
              SELECT gen_random_uuid(), :org, :action, x::uuid FROM unnest(CAST(:ids AS text[])) AS x
              ON CONFLICT (organization_id, action_id, consent_id) DO NOTHING"""),
              {"org": self.organization_id, "action": action_id, "ids": consent_ids})
        return action_id

    def _begin(self, execution_key, action_id, consent_id):
        """Sealed address after marking the row 'sending' (committed), or None if this person is skipped."""
        with self._tx() as c:
            # Two batches of one organization never pick the same person at the same moment.
            c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('bulk-consent:' || :id, 0))"), {"id": consent_id})
            status = c.scalar(text("""SELECT status FROM bulk_email_recipients WHERE action_id=:action AND consent_id=:id
              FOR UPDATE"""), {"action": action_id, "id": consent_id})
            if status != "pending":
                return None
            recent = c.scalar(text("""SELECT EXISTS(SELECT 1 FROM bulk_email_recipients WHERE consent_id=:id
              AND action_id<>:action AND status IN ('sending','sent','unknown') AND updated_at > now() - interval '24 hours')"""),
              {"id": consent_id, "action": action_id})
            row = None if recent else c.execute(text("SELECT * FROM outbound_consent_address(:key, :id)"),
                                                {"key": execution_key, "id": consent_id}).mappings().first()
            if row is None:
                self._mark(c, action_id, consent_id, "skipped", "recent_email" if recent else "not_granted")
                return None
            self._mark(c, action_id, consent_id, "sending")
            return row

    @staticmethod
    def _mark(c, action_id, consent_id, status, code=None, message_id=None):
        c.execute(text("""UPDATE bulk_email_recipients SET status=:status, error_code=:code, provider_message_id=:msg,
          updated_at=clock_timestamp() WHERE action_id=:action AND consent_id=:id"""),
          {"status": status, "code": code, "msg": message_id, "action": action_id, "id": consent_id})

    def _finish(self, action_id, consent_id, status, code=None, message_id=None):
        with self._tx() as c:
            self._mark(c, action_id, consent_id, status, code, message_id)

    def _skip_rest(self, action_id, code):
        with self._tx() as c:
            c.execute(text("""UPDATE bulk_email_recipients SET status='skipped', error_code=:code, updated_at=clock_timestamp()
              WHERE action_id=:action AND status='pending'"""), {"action": action_id, "code": code})

    def send(self, execution_key, payload):
        try:
            data = check_payload(payload)
        except ValueError:
            raise RejectedDelivery("invalid_payload") from None
        if not self._base_url or not hash_key_ready():
            raise RejectedDelivery("not_connected")
        config, key = self._connection(execution_key, data["connection_id"])
        action_id = self._rows(execution_key, data["consent_ids"])
        started, counts, stop, uncertain = self._clock(), {"sent": 0, "failed": 0, "unknown": 0}, None, 0
        with self._client_factory() as client:
            client.headers["api-key"] = key
            client.headers["accept"] = "application/json"
            for consent_id in data["consent_ids"]:
                if self._clock() - started > self._budget:
                    stop = "time_budget"
                    break
                row = self._begin(execution_key, action_id, consent_id)
                if row is None:
                    continue
                status, code, message_id = self._send_one(client, execution_key, config, data, consent_id, row)
                self._finish(action_id, consent_id, status, code, message_id)
                counts[status] += 1
                if code in STOP_STATUSES.values() or code == "redirect_refused":
                    stop = code
                    break
                uncertain = uncertain + 1 if status == "unknown" or code == "connect_failed" else 0
                if uncertain >= MAX_UNCERTAIN_IN_ROW:
                    stop = "provider_unavailable"
                    break
        if stop:
            self._skip_rest(action_id, stop)
        if stop and counts["sent"] == 0 and counts["unknown"] == 0:
            raise RejectedDelivery(stop)
        if counts["sent"] == 0 and counts["unknown"] > 0:
            raise UnknownDelivery()
        return f"brevo:{counts['sent']}/{len(data['consent_ids'])}"

    def _send_one(self, client, execution_key, config, data, consent_id, row):
        try:
            address = secret_box.open_sealed(self._private_key, row["address_sealed"], self.organization_id,
                                             consent_id, row["address_key_id"])
            address = consents.normalize("email", address)
        except (secret_box.SecretError, consents.Invalid):
            return "failed", "secret_unavailable", None
        url = self._base_url + consents.unsubscribe_path(self.organization_id, consent_id)
        plain, rich = compose(data, config["sender_name"], url)
        body = {"sender": {"email": config["sender_email"], "name": config["sender_name"]},
                "to": [{"email": address}], "subject": data["subject"], "textContent": plain, "htmlContent": rich,
                "headers": {"List-Unsubscribe": f"<{url}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
                            "idempotencyKey": f"{execution_key}-{consent_id}"},
                "tags": ["one-bulk"]}
        try:
            r = client.post(API, json=body)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            return "failed", "connect_failed", None
        except httpx.HTTPError:
            return "unknown", "delivery_unknown", None
        if 300 <= r.status_code < 400:
            return "failed", "redirect_refused", None
        if r.status_code in STOP_STATUSES:
            return "failed", STOP_STATUSES[r.status_code], None
        if r.status_code >= 500:
            return "unknown", "delivery_unknown", None
        if r.status_code >= 400:
            return "failed", "recipient_refused", None
        try:
            message_id = r.json().get("messageId")
        except (ValueError, AttributeError):
            message_id = None
        return "sent", None, message_id[:255] if isinstance(message_id, str) else None

"""Real e-mail channel over SMTP for owner-approved outbound actions (ONE-042, ADR-0005).

Off unless the worker has OUTBOUND_EMAIL_ENABLED=1 and a complete SMTP_* configuration. The
password lives only in the worker's environment, never in the database, the API or a log.

Delivery rules:
- one recipient, plain text, no attachments, no CC/BCC; the payload is checked again here;
- TLS is mandatory (port 465 implicit TLS, or 587 with STARTTLS), the certificate is verified and
  the TCP connection goes to an address that egress.resolve_public checked (public only);
- anything that fails before the message body is handed over (connect, TLS, login, sender,
  recipient, a refused DATA) is a definite refusal: nothing was accepted, the action ends
  failed with a short code and is never retried automatically;
- a failure while or after the body is handed over may have delivered the message: SMTP has
  neither an idempotency key nor a lookup, so the action ends needs_reconciliation and is never
  re-sent. The owner checks the mailbox and records sent or failed on the web.
"""
import re
import smtplib
import socket
import ssl
from email.message import EmailMessage
from email.utils import formataddr, formatdate, parseaddr

import egress
from channels import RejectedDelivery, UnknownDelivery

MAX_TO = 254
MAX_SUBJECT = 150
MAX_BODY = 5000
DEFAULT_SUBJECT = "Thông tin từ cửa hàng"
PORTS = (465, 587)
TIMEOUT_SECONDS = 30
DEFAULT_DAILY_LIMIT = 30
MAX_DAILY_LIMIT = 500
EMAIL = re.compile(r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
                   r"@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}", re.ASCII)
# C0/C1 controls except tab and newline (body), and every control in one-line fields.
_BODY_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f  ]")
_LINE_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f  ]")
PAYLOAD_KEYS = {"to", "subject", "body", "source"}
SOURCE_KEYS = {"report_id", "draft_index", "kind", "lead_id"}  # lead_id: ONE-057 PR2 lead replies


class ConfigError(ValueError):
    """SMTP settings are missing or unsafe; the channel stays off."""


def valid_address(value):
    return (isinstance(value, str) and len(value) <= MAX_TO and EMAIL.fullmatch(value) is not None
            and len(value.split("@", 1)[0]) <= 64)


def check_payload(payload):
    """Return the normalised payload of an outbound.email action, or raise ValueError.

    Used when the owner prepares a send, when the owner approves it and right before sending.
    """
    if not isinstance(payload, dict) or not set(payload) <= PAYLOAD_KEYS or not {"to", "body"} <= set(payload):
        raise ValueError("email payload must have to and body only")
    to, body = payload["to"], payload["body"]
    subject = payload.get("subject", "")
    if not valid_address(to):
        raise ValueError("invalid recipient")
    if not isinstance(subject, str) or len(subject) > MAX_SUBJECT or _LINE_CONTROLS.search(subject):
        raise ValueError("invalid subject")
    if not isinstance(body, str) or not body.strip() or len(body) > MAX_BODY or _BODY_CONTROLS.search(body):
        raise ValueError("invalid body")
    source = payload.get("source")
    if source is not None and (not isinstance(source, dict) or not set(source) <= SOURCE_KEYS):
        raise ValueError("invalid source")
    return {"to": to, "subject": subject.strip(), "body": body}


def daily_limit(env):
    raw = (env.get("OUTBOUND_DAILY_LIMIT") or "").strip()
    if not raw:
        return DEFAULT_DAILY_LIMIT
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_DAILY_LIMIT
    return min(max(value, 0), MAX_DAILY_LIMIT)


def load_config(env):
    """SMTP settings from the worker environment, or ConfigError. The password is never echoed."""
    host = (env.get("SMTP_HOST") or "").strip().lower().rstrip(".")
    user = (env.get("SMTP_USER") or "").strip()
    password = env.get("SMTP_PASSWORD") or ""
    name, sender = parseaddr((env.get("SMTP_FROM") or "").strip())
    try:
        port = int((env.get("SMTP_PORT") or "465").strip())
    except ValueError:
        raise ConfigError("SMTP_PORT must be 465 or 587") from None
    if port not in PORTS:
        raise ConfigError("SMTP_PORT must be 465 or 587")
    if not host or "." not in host or any(ch in host for ch in "/:@ "):
        raise ConfigError("SMTP_HOST must be a public host name")
    if not user or not password or "\n" in user or "\r" in user:
        raise ConfigError("SMTP_USER and SMTP_PASSWORD are required")
    if not valid_address(sender) or _LINE_CONTROLS.search(name):
        raise ConfigError("SMTP_FROM must be an e-mail address")
    return {"host": host, "port": port, "user": user, "password": password,
            "from_name": name.strip()[:100], "from_addr": sender}


def build_message(execution_key, payload, config):
    data = check_payload(payload)
    message = EmailMessage()
    message["From"] = formataddr((config["from_name"], config["from_addr"])) if config["from_name"] else config["from_addr"]
    message["To"] = data["to"]
    message["Subject"] = data["subject"] or DEFAULT_SUBJECT
    message["Date"] = formatdate(localtime=False)
    # The execution key is stable for the action, so a receiving server or the owner can match it.
    message["Message-ID"] = f"<{execution_key}@{config['from_addr'].split('@', 1)[1]}>"
    message.set_content(data["body"], charset="utf-8")
    return message, data["to"]


class _PinnedSMTP(smtplib.SMTP):
    """SMTP that connects to an address checked by egress.resolve_public; TLS still checks the name."""

    def __init__(self, host, port, address, timeout):
        self._address = address
        super().__init__(host, port, timeout=timeout)

    def _get_socket(self, host, port, timeout):
        return socket.create_connection((self._address, port), timeout)


class _PinnedSMTPSSL(smtplib.SMTP_SSL):
    def __init__(self, host, port, address, timeout, context):
        self._address = address
        super().__init__(host, port, timeout=timeout, context=context)

    def _get_socket(self, host, port, timeout):
        sock = socket.create_connection((self._address, port), timeout)
        return self.context.wrap_socket(sock, server_hostname=self._host)


class SmtpChannel:
    """No idempotency key and no lookup: an ambiguous failure is never re-sent (outbound.deliver)."""

    name = "email"
    supports_idempotency = False
    supports_lookup = False

    def __init__(self, config, *, resolve=egress.resolve_public, smtp_factory=None, ssl_context=None):
        self.config = config
        self._resolve = resolve
        self._factory = smtp_factory
        self._context = ssl_context or ssl.create_default_context()

    def _open(self):
        host, port = self.config["host"], self.config["port"]
        try:
            address = self._resolve(host, port)[0]
        except egress.EgressError:
            raise RejectedDelivery("egress_refused") from None
        if self._factory is not None:
            return self._factory(host, port, address, self._context)
        if port == 465:
            return _PinnedSMTPSSL(host, port, address, TIMEOUT_SECONDS, self._context)
        return _PinnedSMTP(host, port, address, TIMEOUT_SECONDS)

    def send(self, execution_key, payload):
        try:
            message, recipient = build_message(execution_key, payload, self.config)
        except ValueError:
            raise RejectedDelivery("invalid_payload") from None
        smtp = None
        # Stage 1: nothing has been handed over yet; every failure is a definite refusal.
        try:
            smtp = self._open()
            smtp.ehlo()
            if self.config["port"] == 587:
                if not smtp.has_extn("starttls"):
                    raise RejectedDelivery("tls_unavailable")
                smtp.starttls(context=self._context)
                smtp.ehlo()
            smtp.login(self.config["user"], self.config["password"])
            code, _ = smtp.mail(self.config["from_addr"])
            if code != 250:
                raise RejectedDelivery("sender_refused")
            code, _ = smtp.rcpt(recipient)
            if code not in (250, 251):
                raise RejectedDelivery("recipient_refused")
        except RejectedDelivery:
            _close(smtp)
            raise
        except smtplib.SMTPAuthenticationError:
            _close(smtp)
            raise RejectedDelivery("auth_failed") from None
        except ssl.SSLError:
            _close(smtp)
            raise RejectedDelivery("tls_failed") from None
        except (smtplib.SMTPException, OSError):
            _close(smtp)
            raise RejectedDelivery("connect_failed") from None
        # Stage 2: the body goes out. Only an explicit refusal of DATA proves nothing was accepted.
        try:
            code, _ = smtp.data(message.as_bytes())
        except smtplib.SMTPDataError:
            _close(smtp)
            raise RejectedDelivery("data_refused") from None
        except Exception:  # noqa: BLE001
            _close(smtp)
            raise UnknownDelivery() from None
        _close(smtp)
        if 400 <= code <= 599:
            # An explicit error reply to the end of DATA: the server did not accept the message.
            raise RejectedDelivery("data_refused")
        if code != 250:
            raise UnknownDelivery()
        return message["Message-ID"].strip("<>")[:255]

    def lookup(self, execution_key):
        raise NotImplementedError


def _close(smtp):
    """Best effort: the outcome is already decided, a failed QUIT changes nothing."""
    if smtp is None:
        return
    for step in (smtp.quit, smtp.close):
        try:
            step()
            return
        except Exception:  # noqa: BLE001, S112
            continue


def channels_from_env(env, fakes):
    """Channel registry for the worker. Real e-mail wins over fakes; bad settings leave e-mail off."""
    if env.get("OUTBOUND_EMAIL_ENABLED", "0") == "1":
        try:
            return {"email": SmtpChannel(load_config(env))}, None
        except ConfigError as exc:
            return {}, str(exc)
    if env.get("OUTBOUND_FAKE_HANDLER", "0") == "1":
        return dict(fakes), None
    return {}, None

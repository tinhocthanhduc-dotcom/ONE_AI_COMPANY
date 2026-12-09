"""Fake outbound channels for tests; these classes never contact real services."""
from threading import Lock
from typing import Protocol


class UnknownDelivery(Exception):
    """The provider may have accepted the request despite a lost response."""


class RejectedDelivery(Exception):
    """The provider definitively rejected the request without accepting it."""

    # Short, fixed codes only (ONE-042): stored in outbound_actions.last_error_code.
    CODES = frozenset({"rejected", "invalid_payload", "egress_refused", "tls_unavailable", "tls_failed",
                       "auth_failed", "sender_refused", "recipient_refused", "connect_failed", "data_refused",
                       # ONE-046 WordPress
                       "not_connected", "secret_unavailable", "role_too_broad", "redirect_refused",
                       "rest_unavailable", "not_found", "schedule_passed",
                       # review #111 L1
                       "connection_changed",
                       # ONE-049 Facebook Page
                       "token_not_page", "permission_missing", "rate_limited",
                       # ONE-053 Brevo bulk e-mail
                       "quota_exceeded", "provider_unavailable", "time_budget",
                       # ONE-066 Messenger replies
                       "channel_disabled", "window_closed"})

    def __init__(self, code="rejected"):
        super().__init__(code)
        self.code = code if code in self.CODES else "rejected"


class Channel(Protocol):
    name: str
    supports_idempotency: bool
    supports_lookup: bool

    def send(self, execution_key, payload): ...
    def lookup(self, execution_key): ...


class FakeIdempotent:
    supports_idempotency = True
    supports_lookup = False

    def __init__(self, name="email", *, lose_first_response=False):
        self.name = name
        self.lose_first_response = lose_first_response
        self.attempts = 0
        self.received = {}
        self._lock = Lock()

    def send(self, execution_key, payload):
        with self._lock:
            self.attempts += 1
            self.received.setdefault(execution_key, payload)
            if self.lose_first_response and self.attempts == 1:
                raise UnknownDelivery()
            return str(execution_key)

    def lookup(self, execution_key):
        raise NotImplementedError


class FakeNoLookup:
    supports_idempotency = False
    supports_lookup = False

    def __init__(self, name="email", *, lose_response=False):
        self.name = name
        self.lose_response = lose_response
        self.received = []
        self._lock = Lock()

    def send(self, execution_key, payload):
        with self._lock:
            self.received.append((execution_key, payload))
            if self.lose_response:
                raise UnknownDelivery()
            return str(execution_key)

    def lookup(self, execution_key):
        raise NotImplementedError


class FakeLookupOnly(FakeNoLookup):
    supports_lookup = True

    def __init__(self, name="email", *, lose_response=False, lookup_result="not_found"):
        super().__init__(name, lose_response=lose_response)
        self.lookup_result = lookup_result
        self.lookups = 0

    def lookup(self, execution_key):
        self.lookups += 1
        return self.lookup_result

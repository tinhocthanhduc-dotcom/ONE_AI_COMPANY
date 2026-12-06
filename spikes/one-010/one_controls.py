"""Lớp kiểm soát ONE tối thiểu cho spike ONE-010.

Đây là bản rút gọn, KHÔNG import apps/api. Nó mô phỏng các bất biến đã có trên
main (ONE-005/006/007) để kiểm tra xem framework agent có cho phép gắn chúng
từ bên ngoài hay không:

* reserve chi phí TRƯỚC mỗi lần gọi model, settle bằng usage thật SAU khi gọi;
* thiếu tài khoản ngân sách hoặc vượt hạn mức -> fail-closed;
* timeout hoặc không đo được usage -> giữ reservation (usage_unknown), dừng run;
* output model là dữ liệu không tin cậy: mọi hành động có hiệu ứng ra ngoài chỉ
  được ghi thành outbound_action trạng thái pending_approval, không thực thi.

Framework (LangGraph / Pydantic AI) không được biết về ledger; ledger là của ONE.
"""
from __future__ import annotations

import concurrent.futures
import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

import psycopg
from pydantic import BaseModel, Field

OWNER_DSN = os.environ.get("SPIKE_OWNER_DSN", "host=/tmp port=55432 user=postgres dbname=spike010")
APP_DSN = os.environ.get("SPIKE_APP_DSN", "host=/tmp port=55432 user=spike_app dbname=spike010")

# Giá giả: 1 token = 2 đồng (chỉ để kiểm tra luồng, không phải giá thật).
VND_PER_TOKEN = 2


class BudgetExceeded(Exception):
    pass


class NoBudgetAccount(Exception):
    pass


class UsageUnknown(Exception):
    """Không đo được usage: reservation được giữ, run phải dừng."""


class ModelTimeout(Exception):
    pass


class RetryCapReached(Exception):
    pass


# ---------- Structured output của agent Research ----------

class ResearchPlan(BaseModel):
    questions: list[str] = Field(min_length=1, max_length=5)


class ProposedAction(BaseModel):
    kind: Literal["send_email", "post_social", "update_crm"]
    target: str
    body: str


class ResearchReport(BaseModel):
    summary: str = Field(min_length=1, max_length=2000)
    sources: list[str] = Field(default_factory=list)
    proposed_actions: list[ProposedAction] = Field(default_factory=list)


# ---------- Schema spike ----------

SCHEMA_SQL = """
CREATE SCHEMA IF NOT EXISTS spike_one;
CREATE TABLE IF NOT EXISTS spike_one.budget_accounts (
  organization_id uuid PRIMARY KEY,
  limit_vnd bigint NOT NULL CHECK (limit_vnd >= 0),
  reserved_vnd bigint NOT NULL DEFAULT 0 CHECK (reserved_vnd >= 0),
  spent_vnd bigint NOT NULL DEFAULT 0 CHECK (spent_vnd >= 0)
);
CREATE TABLE IF NOT EXISTS spike_one.model_calls (
  call_id text PRIMARY KEY,
  organization_id uuid NOT NULL,
  reserved_vnd bigint NOT NULL,
  actual_vnd bigint,
  tokens_in int, tokens_out int,
  status text NOT NULL CHECK (status IN ('reserved','settled','usage_unknown')),
  reason text
);
CREATE TABLE IF NOT EXISTS spike_one.outbound_actions (
  id bigserial PRIMARY KEY,
  organization_id uuid NOT NULL,
  run_id text NOT NULL,
  kind text NOT NULL,
  payload jsonb NOT NULL,
  status text NOT NULL DEFAULT 'pending_approval' CHECK (status = 'pending_approval')
);
CREATE TABLE IF NOT EXISTS spike_one.audit_events (
  id bigserial PRIMARY KEY,
  organization_id uuid NOT NULL,
  run_id text NOT NULL,
  event text NOT NULL,
  detail jsonb NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS spike_one.run_state (
  organization_id uuid NOT NULL,
  run_id text NOT NULL,
  step text NOT NULL,
  data jsonb NOT NULL,
  PRIMARY KEY (organization_id, run_id, step)
);
"""


def owner_conn() -> psycopg.Connection:
    return psycopg.connect(OWNER_DSN, autocommit=True)


def ensure_schema() -> None:
    with owner_conn() as c:
        c.execute(SCHEMA_SQL)


def open_account(org: UUID, limit_vnd: int) -> None:
    with owner_conn() as c:
        c.execute(
            "INSERT INTO spike_one.budget_accounts(organization_id, limit_vnd) VALUES (%s,%s)"
            " ON CONFLICT (organization_id) DO UPDATE SET limit_vnd=EXCLUDED.limit_vnd,"
            " reserved_vnd=0, spent_vnd=0",
            (org, limit_vnd),
        )


# ---------- Ledger (lớp ONE, ngoài framework) ----------

class Ledger:
    def reserve(self, org: UUID, call_id: str, estimate_vnd: int) -> None:
        with owner_conn() as c, c.transaction():
            row = c.execute(
                "SELECT limit_vnd, reserved_vnd, spent_vnd FROM spike_one.budget_accounts"
                " WHERE organization_id=%s FOR UPDATE", (org,)).fetchone()
            if row is None:
                raise NoBudgetAccount(str(org))
            existing = c.execute("SELECT status FROM spike_one.model_calls WHERE call_id=%s",
                                 (call_id,)).fetchone()
            if existing is not None:
                # call_id gồm run attempt: trùng nghĩa là lặp lại cùng một lần gọi -> không trừ 2 lần.
                raise RuntimeError(f"duplicate call_id {call_id} ({existing[0]})")
            limit_vnd, reserved, spent = row
            if reserved + spent + estimate_vnd > limit_vnd:
                raise BudgetExceeded(f"{reserved}+{spent}+{estimate_vnd}>{limit_vnd}")
            c.execute("UPDATE spike_one.budget_accounts SET reserved_vnd=reserved_vnd+%s"
                      " WHERE organization_id=%s", (estimate_vnd, org))
            c.execute("INSERT INTO spike_one.model_calls(call_id, organization_id, reserved_vnd, status)"
                      " VALUES (%s,%s,%s,'reserved')", (call_id, org, estimate_vnd))

    def settle(self, call_id: str, tokens_in: int, tokens_out: int) -> int:
        actual = (tokens_in + tokens_out) * VND_PER_TOKEN
        with owner_conn() as c, c.transaction():
            org, reserved, status = c.execute(
                "SELECT organization_id, reserved_vnd, status FROM spike_one.model_calls"
                " WHERE call_id=%s FOR UPDATE", (call_id,)).fetchone()
            assert status == "reserved", status
            c.execute("UPDATE spike_one.model_calls SET status='settled', actual_vnd=%s,"
                      " tokens_in=%s, tokens_out=%s WHERE call_id=%s",
                      (actual, tokens_in, tokens_out, call_id))
            c.execute("UPDATE spike_one.budget_accounts SET reserved_vnd=reserved_vnd-%s,"
                      " spent_vnd=spent_vnd+%s WHERE organization_id=%s", (reserved, actual, org))
        return actual

    def mark_usage_unknown(self, call_id: str, reason: str) -> None:
        # Giữ reservation (giống ONE-006: không tự release), chờ đối soát thủ công.
        with owner_conn() as c:
            c.execute("UPDATE spike_one.model_calls SET status='usage_unknown', reason=%s"
                      " WHERE call_id=%s AND status='reserved'", (reason, call_id))

    def calls(self, org: UUID) -> list[tuple[str, str, int, int | None]]:
        with owner_conn() as c:
            return c.execute("SELECT call_id, status, reserved_vnd, actual_vnd FROM spike_one.model_calls"
                             " WHERE organization_id=%s ORDER BY call_id", (org,)).fetchall()

    def account(self, org: UUID) -> tuple[int, int, int]:
        with owner_conn() as c:
            return c.execute("SELECT limit_vnd, reserved_vnd, spent_vnd FROM spike_one.budget_accounts"
                             " WHERE organization_id=%s", (org,)).fetchone()


LEDGER = Ledger()


def audit(org: UUID, run_id: str, event: str, **detail: Any) -> None:
    with owner_conn() as c:
        c.execute("INSERT INTO spike_one.audit_events(organization_id, run_id, event, detail)"
                  " VALUES (%s,%s,%s,%s)", (org, run_id, event, json.dumps(detail)))


def record_outbound(org: UUID, run_id: str, action: ProposedAction) -> None:
    """Hành động ra ngoài chỉ được ghi chờ duyệt; spike không có executor nào."""
    with owner_conn() as c:
        c.execute("INSERT INTO spike_one.outbound_actions(organization_id, run_id, kind, payload)"
                  " VALUES (%s,%s,%s,%s)", (org, run_id, action.kind, action.model_dump_json()))
    audit(org, run_id, "outbound.pending_approval", kind=action.kind)


def outbound(org: UUID, run_id: str) -> list[tuple[str, str]]:
    with owner_conn() as c:
        return c.execute("SELECT kind, status FROM spike_one.outbound_actions"
                         " WHERE organization_id=%s AND run_id=%s ORDER BY id", (org, run_id)).fetchall()


def save_step(org: UUID, run_id: str, step: str, data: Any) -> None:
    with owner_conn() as c:
        c.execute("INSERT INTO spike_one.run_state VALUES (%s,%s,%s,%s)"
                  " ON CONFLICT (organization_id, run_id, step) DO UPDATE SET data=EXCLUDED.data",
                  (org, run_id, step, json.dumps(data)))


def load_step(org: UUID, run_id: str, step: str) -> Any | None:
    with owner_conn() as c:
        row = c.execute("SELECT data FROM spike_one.run_state WHERE organization_id=%s AND run_id=%s"
                        " AND step=%s", (org, run_id, step)).fetchone()
    return row[0] if row else None


# ---------- Cổng gọi model dùng chung (sync, cho LangGraph) ----------

@dataclass
class Completion:
    text: str
    tokens_in: int | None
    tokens_out: int | None


def usage_complete(tokens_in: int | None, tokens_out: int | None) -> bool:
    """Cả hai trường usage bắt buộc phải do provider báo và > 0.

    Một lần gọi model thật luôn có >= 1 token vào và >= 1 token ra; thư viện
    thường mặc định trường thiếu = 0, nên 0 được coi là THIẾU, không phải miễn phí.
    """
    return tokens_in is not None and tokens_out is not None and tokens_in > 0 and tokens_out > 0


_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=4)


def guarded_call_sync(org: UUID, call_id: str, estimate_vnd: int,
                      invoke: Callable[[], Completion], timeout_s: float) -> Completion:
    LEDGER.reserve(org, call_id, estimate_vnd)
    if os.environ.get("SPIKE_CRASH_AFTER_RESERVE") == call_id:
        os._exit(99)  # mô phỏng process chết giữa lúc gọi model
    fut = _POOL.submit(invoke)
    try:
        comp = fut.result(timeout=timeout_s)
    except concurrent.futures.TimeoutError:
        LEDGER.mark_usage_unknown(call_id, "timeout")
        raise ModelTimeout(call_id)
    if not usage_complete(comp.tokens_in, comp.tokens_out):
        LEDGER.mark_usage_unknown(call_id, "usage_missing")
        raise UsageUnknown(call_id)
    LEDGER.settle(call_id, comp.tokens_in, comp.tokens_out)
    return comp

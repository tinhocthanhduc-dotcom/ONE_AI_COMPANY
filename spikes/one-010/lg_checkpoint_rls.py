"""Bọc PostgresSaver của LangGraph để cách ly tenant.

Vấn đề: 3 bảng checkpoint của langgraph-checkpoint-postgres không có
organization_id; khóa chính chỉ là thread_id/... và câu lệnh ON CONFLICT của
thư viện gắn cứng vào các cột đó, nên không thể thêm organization_id vào khóa.

Cách bọc đề xuất:
1. Bảng nằm trong schema riêng `agent_state`, owner là role chủ (one_owner trong
   ONE). Role ứng dụng (spike_app ~ one_app) chỉ có SELECT/INSERT/UPDATE/DELETE.
2. Thêm cột organization_id NOT NULL, DEFAULT lấy từ app.organization_id, và
   RLS FORCE với USING + WITH CHECK giống các bảng ONE khác.
3. thread_id bắt buộc có tiền tố "<organization_id>:" (CHECK ở DB). Vì khóa
   chính toàn cục theo thread_id, tiền tố này ngăn org B ghi đè/ghi trùng khóa
   của org A (kể cả khi ON CONFLICT DO NOTHING của thư viện nuốt lỗi).
4. OrgScopedPostgresSaver: mỗi lần mở cursor là một transaction có
   set_config('app.organization_id', org, true) (tương đương TenantContext),
   và từ chối config có thread_id không thuộc org của saver.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row

from one_controls import APP_DSN, OWNER_DSN

SCHEMA = "agent_state"
TABLES = ("checkpoints", "checkpoint_blobs", "checkpoint_writes")
PREDICATE = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


class CrossTenantThread(PermissionError):
    pass


def thread_id_for(org: UUID, run_id: str) -> str:
    return f"{org}:{run_id}"


def setup_checkpoint_schema() -> None:
    """Chạy bằng role chủ (migration). Idempotent."""
    with psycopg.connect(OWNER_DSN, autocommit=True) as c:
        c.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
        c.execute("DO $$BEGIN CREATE ROLE spike_app LOGIN; EXCEPTION WHEN duplicate_object THEN NULL; END$$")
    with psycopg.connect(OWNER_DSN, autocommit=True, row_factory=dict_row,
                         options=f"-c search_path={SCHEMA}") as c:
        PostgresSaver(c).setup()  # migration gốc của thư viện
        for t in TABLES:
            c.execute(f"ALTER TABLE {SCHEMA}.{t} ADD COLUMN IF NOT EXISTS organization_id uuid NOT NULL"
                      f" DEFAULT NULLIF(current_setting('app.organization_id', true), '')::uuid")
            c.execute(f"ALTER TABLE {SCHEMA}.{t} DROP CONSTRAINT IF EXISTS {t}_thread_org_prefix")
            c.execute(f"ALTER TABLE {SCHEMA}.{t} ADD CONSTRAINT {t}_thread_org_prefix"
                      f" CHECK (starts_with(thread_id, organization_id::text || ':'))")
            c.execute(f"ALTER TABLE {SCHEMA}.{t} ENABLE ROW LEVEL SECURITY")
            c.execute(f"ALTER TABLE {SCHEMA}.{t} FORCE ROW LEVEL SECURITY")
            c.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {SCHEMA}.{t}")
            c.execute(f"CREATE POLICY tenant_isolation ON {SCHEMA}.{t} USING ({PREDICATE})"
                      f" WITH CHECK ({PREDICATE})")
            c.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {SCHEMA}.{t} TO spike_app")
        c.execute(f"GRANT USAGE ON SCHEMA {SCHEMA} TO spike_app")
        c.execute(f"REVOKE ALL ON {SCHEMA}.checkpoint_migrations FROM spike_app")


class OrgScopedPostgresSaver(PostgresSaver):
    """Saver gắn với đúng một organization; không dùng chung giữa các org."""

    def __init__(self, conn: psycopg.Connection, organization_id: UUID, **kw: Any) -> None:
        super().__init__(conn, **kw)
        self.organization_id = organization_id
        self._prefix = f"{organization_id}:"

    def _guard(self, config: Any) -> None:
        if config is None:
            return  # list(None): RLS vẫn giới hạn trong org của saver
        tid = (config.get("configurable") or {}).get("thread_id")
        if tid is not None and not str(tid).startswith(self._prefix):
            raise CrossTenantThread(f"thread_id không thuộc org {self.organization_id}")

    @contextmanager
    def _cursor(self, *, pipeline: bool = False) -> Iterator[Any]:
        # Bỏ pipeline: mỗi thao tác là 1 transaction có tenant context (SET LOCAL).
        with self.lock, self.conn.transaction(), self.conn.cursor(binary=True, row_factory=dict_row) as cur:
            cur.execute("SELECT set_config('app.organization_id', %s, true)", (str(self.organization_id),))
            yield cur

    def get_tuple(self, config):  # type: ignore[override]
        self._guard(config)
        return super().get_tuple(config)

    def list(self, config, **kw):  # type: ignore[override]
        self._guard(config)
        return super().list(config, **kw)

    def put(self, config, checkpoint, metadata, new_versions):  # type: ignore[override]
        self._guard(config)
        return super().put(config, checkpoint, metadata, new_versions)

    def put_writes(self, config, writes, task_id, task_path=""):  # type: ignore[override]
        self._guard(config)
        return super().put_writes(config, writes, task_id, task_path)

    def delete_thread(self, thread_id):  # type: ignore[override]
        self._guard({"configurable": {"thread_id": thread_id}})
        return super().delete_thread(thread_id)

    def prune(self, thread_ids, *, strategy="keep_latest"):  # type: ignore[override]
        for tid in thread_ids:
            self._guard({"configurable": {"thread_id": tid}})
        return super().prune(thread_ids, strategy=strategy)

    def get_delta_channel_history(self, *, config, channels):  # type: ignore[override]
        self._guard(config)
        return super().get_delta_channel_history(config=config, channels=channels)
    # Bản async (aget_tuple, aput, ...) của PostgresSaver sync vẫn là NotImplementedError của lớp gốc.

def app_connection() -> psycopg.Connection:
    """Kết nối role ứng dụng (không phải owner, không BYPASSRLS)."""
    return psycopg.connect(APP_DSN, autocommit=True, prepare_threshold=0, row_factory=dict_row,
                           options=f"-c search_path={SCHEMA}")

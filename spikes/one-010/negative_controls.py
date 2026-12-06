"""Đối chứng âm cho test cross-tenant: phải ĐỎ khi bỏ RLS hoặc bỏ CHECK tiền tố thread_id.

Chạy: python negative_controls.py   (cần cùng Postgres với tests; tự khôi phục schema sau khi chạy)
"""
import sys
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE / "tests")]

import psycopg

import one_controls as one
from lg_checkpoint_rls import TABLES, setup_checkpoint_schema


def weaken(mode: str) -> None:
    with psycopg.connect(one.OWNER_DSN, autocommit=True) as c:
        for t in TABLES:
            if mode == "no_rls":
                c.execute(f"ALTER TABLE agent_state.{t} NO FORCE ROW LEVEL SECURITY")
                c.execute(f"ALTER TABLE agent_state.{t} DISABLE ROW LEVEL SECURITY")
            else:
                c.execute(f"ALTER TABLE agent_state.{t} DROP CONSTRAINT {t}_thread_org_prefix")


def cleanup() -> None:
    with psycopg.connect(one.OWNER_DSN, autocommit=True) as c:
        for t in TABLES:
            c.execute(f"DELETE FROM agent_state.{t} WHERE NOT starts_with(thread_id, organization_id::text || ':')")
    setup_checkpoint_schema()


def main() -> int:
    import test_langgraph as tl
    one.ensure_schema()
    setup_checkpoint_schema()
    ok = True
    for mode in ("no_rls", "no_prefix_check"):
        weaken(mode)
        try:
            tl.test_cross_tenant_checkpoint_isolation(f"neg-{uuid.uuid4().hex[:8]}")
            print(f"{mode}: test vẫn XANH -> đối chứng âm THẤT BẠI")
            ok = False
        except BaseException as e:  # noqa: BLE001 - pytest.fail là BaseException
            print(f"{mode}: test ĐỎ như mong đợi ({type(e).__name__}: {str(e)[:80]})")
        finally:
            cleanup()
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

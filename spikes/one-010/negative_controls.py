"""Đối chứng âm cho test cross-tenant: phải ĐỎ khi bỏ RLS hoặc bỏ CHECK tiền tố thread_id.

Chạy: python negative_controls.py   (cần cùng Postgres với tests; tự khôi phục schema sau khi chạy)
"""
import sys
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE / "tests")]

import psycopg
import pytest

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


# Mỗi thay đổi phải làm test đỏ ĐÚNG ở assertion tương ứng; lỗi khác (kết nối, setup...)
# không được tính là bằng chứng.
EXPECTED = {
    "no_rls": (AssertionError, "RLS:"),
    "no_prefix_check": (pytest.fail.Exception, "DID NOT RAISE CheckViolation"),
}


def main() -> int:
    import test_langgraph as tl
    one.ensure_schema()
    setup_checkpoint_schema()
    ok = True
    for mode, (exc_type, marker) in EXPECTED.items():
        weaken(mode)
        try:
            tl.test_cross_tenant_checkpoint_isolation(f"neg-{uuid.uuid4().hex[:8]}")
            print(f"{mode}: test vẫn XANH -> đối chứng âm THẤT BẠI")
            ok = False
        except exc_type as e:
            if marker in str(e):
                print(f"{mode}: test ĐỎ đúng chỗ ({type(e).__name__}: {str(e).splitlines()[0][:90]})")
            else:
                print(f"{mode}: đỏ nhưng sai assertion -> không tính ({str(e)[:90]})")
                ok = False
        except Exception as e:  # noqa: BLE001 - lỗi không liên quan = đối chứng thất bại
            print(f"{mode}: lỗi không liên quan -> không tính ({type(e).__name__}: {str(e)[:90]})")
            ok = False
        finally:
            cleanup()
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

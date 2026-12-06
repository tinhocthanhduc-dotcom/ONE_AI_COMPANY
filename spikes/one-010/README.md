# Spike ONE-010: LangGraph vs Pydantic AI

Mã thử nghiệm, **không** dùng trong `apps/api`, **không** chạy trong CI bắt buộc, xóa được cả thư mục.
Không gọi model thật (fake provider), không dữ liệu thật, không cần mạng.

Báo cáo: [`docs/research/ONE-010-agent-engine-spike.md`](../../docs/research/ONE-010-agent-engine-spike.md).

## Thành phần

| File | Vai trò |
|---|---|
| `one_controls.py` | Lớp ONE rút gọn: ledger reserve/settle/usage_unknown, audit, outbound chờ duyệt, schema output |
| `fake_provider.py` | Fake model dùng chung: ok, malformed, slow, no_usage, inject |
| `lg_checkpoint_rls.py` | Bọc checkpoint LangGraph: schema `agent_state`, `organization_id` + RLS FORCE, CHECK tiền tố thread_id, saver gắn 1 org |
| `lg_research.py` | Agent Research 2 bước bằng LangGraph (interrupt chờ duyệt) |
| `pa_research.py` | Agent Research 2 bước bằng Pydantic AI (`GuardedModel`, tool `requires_approval`) |
| `tests/` | 30 test (17 LangGraph, 13 Pydantic AI) |

## Chạy lại

Cần PostgreSQL 16 có superuser `postgres` qua socket `/tmp`, cổng 55432 (đổi bằng `SPIKE_OWNER_DSN` / `SPIKE_APP_DSN`).

```bash
initdb -D /tmp/pg010 -U postgres --auth=trust
pg_ctl -D /tmp/pg010 -o "-p 55432 -k /tmp" start
psql -h /tmp -p 55432 -U postgres -c "create database spike010"
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest tests -q
# chứng minh không có kết nối mạng ra ngoài (telemetry), cần quyền root:
unshare -n .venv/bin/python -m pytest tests -q -p no:cacheprovider
```

Test tự tạo role `spike_app` (không superuser, không BYPASSRLS, không owner bảng) để đọc/ghi checkpoint.

Đối chứng âm (test cross-tenant phải đỏ khi bỏ RLS hoặc bỏ CHECK tiền tố `thread_id`):

```bash
.venv/bin/python negative_controls.py
```

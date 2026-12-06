# Data contract v0.1 — ONE OS lõi

- Ticket: ONE-001 (#4) · Ngày: 06/12/2026 · Áp dụng cho ONE-002 → ONE-007
- Quyết định nền: `docs/adr/ADR-0001-tenant-isolation-trust-boundaries.md`
- Tài liệu này là hợp đồng: migration ở ONE-002 phải khớp; muốn đổi thì sửa tài liệu này trong cùng PR và nêu lý do.

## 1. Quy ước chung
- Khóa chính `id` UUID (v7 nếu thư viện hỗ trợ, nếu không v4). Không dùng id tăng dần lộ ra API.
- Mọi bảng nghiệp vụ có `organization_id UUID NOT NULL`, unique `(organization_id, id)` và FK ghép `(organization_id, <x>_id)` tới bảng cha. Ngoại lệ có ghi rõ ở cột "Tenant".
- Thời gian `timestamptz`, lưu UTC; hiển thị theo `Asia/Ho_Chi_Minh`.
- Tiền: `amount_minor BIGINT` (đơn vị nhỏ nhất, VND không có phần lẻ nên = đồng) + `currency CHAR(3)` mặc định `VND`. Không dùng float.
- `created_at`, `updated_at` trên mọi bảng có thể sửa. Bảng append-only chỉ có `created_at`.
- Xóa: soft delete (`deleted_at`) cho dữ liệu nghiệp vụ; không xóa vật lý audit_events, usage_ledger, approvals.

## 2. Phân loại dữ liệu
| Mức | Ý nghĩa | Quy tắc |
|---|---|---|
| P – Public | Có thể công khai | Không hạn chế |
| I – Internal | Nội bộ tổ chức | Chỉ thành viên tenant; được gửi model nếu cần |
| C – Confidential | Tài chính, chiến lược, giá vốn | Theo role; gửi model chỉ trường cần thiết, có audit |
| R – Restricted | PII, secret, token | Không ghi log; không gửi model trừ khi policy cho phép rõ ràng; secret không lưu trong DB nghiệp vụ (chỉ lưu tham chiếu) |

## 3. Bảng lõi
| Bảng | Mục đích | Tenant | Trường chính | Phân loại | Ai được ghi | Bất biến |
|---|---|---|---|---|---|---|
| organizations | Tenant gốc | Là tenant (id = organization_id) | id, name, slug, status(active/suspended), created_at | I | Founder/hệ thống | slug unique toàn cục; suspended thì mọi ghi nghiệp vụ bị chặn |
| users | Danh tính người dùng | Toàn cục (không thuộc tenant) | id, email, display_name, status, created_at | R (email) | Hệ thống auth | email unique (lower); user không đọc được danh sách user khác ngoài membership chung |
| business_units | Đơn vị kinh doanh trong tổ chức | Có | id, organization_id, name, status | I | owner/admin | name unique theo organization |
| memberships | Người dùng ∈ tổ chức + role | Có | id, organization_id, user_id, role(owner/admin/operator/viewer), status, business_unit_id? | I | owner (admin không tạo được owner) | unique (organization_id, user_id); mỗi tổ chức luôn ≥1 owner active; không tự đổi role của chính mình |
| agents | Hồ sơ Agent ("nhân sự số") | Có | id, organization_id, business_unit_id?, role_key(ceo/research/finance/auditor/...), allowed_tools[], monthly_budget_minor, status, policy_version_id | I | owner/admin | allowed_tools ⊆ danh mục tool đã đăng ký; Agent không sửa được bản ghi của chính nó |
| tasks | Công việc giao cho người/Agent | Có | id, organization_id, business_unit_id?, title, input(JSONB), state, assignee_type(user/agent), assignee_id, created_by, idempotency_key, priority, due_at | I/C theo input | operator+ tạo; hệ thống đổi state | unique (organization_id, idempotency_key); state chỉ đổi theo bảng chuyển trạng thái §4 |
| task_runs | Một lần thực thi task | Có | id, organization_id, task_id, attempt, worker_id, lease_expires_at, status, started_at, finished_at, error_code, cost_reserved_minor, cost_actual_minor | I | Worker | unique (task_id, attempt); attempt ≤ max_retries+1; chỉ một run "running" mỗi task |
| approvals | Phê duyệt hành động | Có | id, organization_id, task_id, action_type, action_hash, policy_version_id, requested_by, decided_by, decision(approved/rejected), expires_at, decided_at | C | Người có quyền duyệt | decided_by ≠ requested_by; Agent không được là decided_by; hết hạn hoặc action_hash/policy đổi → vô hiệu; append-only sau khi quyết định |
| policy_versions | Phiên bản chính sách | Có | id, organization_id, version, document(JSONB), created_by, created_at | C | owner | append-only; version tăng dần theo tổ chức |
| budget_accounts | Hạn mức chi phí | Có | id, organization_id, scope(org/business_unit/agent), scope_id, period(day/month), limit_minor, reserved_minor, spent_minor | C | owner (limit); hệ thống (reserved/spent) | reserved + spent ≤ limit (kiểm tra nguyên tử); không âm |
| usage_ledger | Sổ chi phí từng lần gọi | Có | id, organization_id, task_run_id, provider, model, kind(reserve/actual/release), amount_minor, tokens_in, tokens_out, created_at | C | Hệ thống | append-only; mỗi reserve phải có actual hoặc release; tổng ledger khớp budget_accounts khi đối soát |
| audit_events | Nhật ký kiểm toán | Có (sự kiện hệ thống dùng organization_id của tổ chức bị tác động) | id, organization_id, actor_type(user/agent/system), actor_id, action, target_type, target_id, request_id, ip_hash, metadata(JSONB đã redact), created_at | C | Chỉ INSERT bởi ứng dụng | append-only (REVOKE UPDATE/DELETE); metadata không chứa mức R |
| artifacts | Sản phẩm của task (file, bản nháp, báo cáo) | Có | id, organization_id, task_id, kind, storage_ref, sha256, size_bytes, classification, created_by | theo classification | Worker/người dùng | storage_ref không phải URL công khai; sha256 khớp nội dung |

## 4. Bảng chuyển trạng thái task
| Từ | Sang được |
|---|---|
| draft | ready, cancelled |
| ready | running, cancelled |
| running | review, done, failed, blocked, ready (khi lease hết hạn, attempt còn) |
| review | changes, done |
| changes | ready, cancelled |
| blocked | ready, cancelled |
| failed | ready (chỉ người, tạo attempt mới), cancelled |
| done, cancelled | (kết thúc, không chuyển tiếp) |

Mọi chuyển trạng thái ghi một audit_event. Nhãn GitHub trong GOVERNANCE (ready/running/review/changes/blocked/done) ánh xạ 1-1 với các trạng thái trên.

## 5. Luồng dữ liệu ra ngoài
| Đích | Dữ liệu được gửi | Điều kiện |
|---|---|---|
| Model provider | Mức I; mức C chỉ trường cần thiết | Reserve chi phí trước; không gửi R trừ policy cho phép; ghi usage_ledger |
| Email/Zalo/kênh khách hàng | Nội dung đã duyệt | Approval hợp lệ + audit |
| GitHub | Không có dữ liệu tenant | Dev Control tách biệt |
| Log/monitoring | Mức I đã redact | Không có R, không có token |

## 6. Lưu giữ (đề xuất, cần Founder duyệt)
- audit_events, usage_ledger, approvals: tối thiểu 24 tháng.
- task input/artifacts: theo tổ chức, mặc định 12 tháng sau khi task kết thúc.
- Khi tổ chức chấm dứt: xuất dữ liệu cho khách, xóa trong 30 ngày, giữ audit/ledger theo nghĩa vụ kế toán.

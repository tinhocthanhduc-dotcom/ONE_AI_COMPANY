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
| approvals | Phê duyệt một hành động cụ thể | Có | id, organization_id, task_id, action_type, action_hash, policy_version_id, requested_by_type(user/agent), requested_by, decided_by, decision(approved/rejected), expires_at, decided_at | C | Người có quyền duyệt | decided_by ≠ requested_by; Agent không được là decided_by; requested_by phải là chủ thể thật đã tạo đề xuất (không gán thay); hết hạn hoặc action_hash/policy đổi → vô hiệu; append-only sau khi quyết định; luồng Founder duy nhất xem §5.1 |
| policy_versions | Phiên bản chính sách | Có | id, organization_id, version, document(JSONB), created_by, created_at | C | owner | append-only; version tăng dần theo tổ chức |
| budget_accounts | Hạn mức chi phí | Có | id, organization_id, scope(org/business_unit/agent), scope_id, period(day/month), limit_minor, reserved_minor, spent_minor, overrun_at? | C | owner (limit); hệ thống (reserved/spent/overrun_at) | Trần chỉ chặn **cấp chỗ mới**: reserve chỉ thành công khi reserved + spent + amount ≤ limit (nguyên tử). Phí thực tế luôn được ghi đủ kể cả khi làm spent > limit; khi đó đặt overrun_at và chặn mọi reserve mới ở hạn mức đó cho đến khi owner xử lý. reserved, spent không âm. Chi tiết §5.2 |
| usage_ledger | Sổ chi phí từng lần gọi | Có | id, organization_id, task_run_id, call_id, provider, model, kind(reserve/actual/release), amount_minor, tokens_in, tokens_out, created_at | C | Hệ thống | append-only; unique (organization_id, call_id, kind) để mỗi cuộc gọi chỉ ghi reserve/actual/release đúng một lần; mỗi reserve phải có actual hoặc release; tổng ledger khớp budget_accounts khi đối soát |
| outbound_actions *(mở rộng ngoài 12 bảng lõi của ARCHITECTURE.md — cần Founder duyệt; migration thuộc ONE-005 cùng approvals)* | Một lần thực thi hành động ra ngoài đã duyệt (gửi email/Zalo, đăng bài...) | Có | id, organization_id, approval_id, execution_key, channel, status(pending/sending/sent/failed/needs_reconciliation), claimed_by?, lease_expires_at?, provider_message_id?, attempts, last_error_code, created_at, updated_at | C | Worker; người (đối soát) | UNIQUE (organization_id, approval_id) và UNIQUE (organization_id, execution_key) ở DB; retry dùng lại cùng bản ghi; chỉ một worker giữ quyền gửi tại một thời điểm. Chi tiết §5.3 |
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

Mọi chuyển trạng thái ghi một audit_event.

**Hai vòng đời tách biệt.** Bảng trên là vòng đời task nghiệp vụ (Business Control). Nhãn GitHub trong GOVERNANCE (`state:ready/running/review/changes/blocked/done`) là vòng đời ticket phát triển (Dev Control). Sáu trạng thái trùng tên chỉ là trùng tên, không phải ánh xạ: `draft`, `failed`, `cancelled` không có nhãn tương ứng, và nhãn GitHub không bao giờ được dùng để đổi trạng thái task nghiệp vụ (ADR-0001 D3).

## 5. Luồng dữ liệu ra ngoài
| Đích | Dữ liệu được gửi | Điều kiện |
|---|---|---|
| Model provider | Mức I; mức C chỉ trường cần thiết | Reserve chi phí trước; không gửi R trừ policy cho phép; ghi usage_ledger |
| Email/Zalo/kênh khách hàng | Nội dung đã duyệt | Approval hợp lệ (§5.1) + outbound_actions (§5.3) + audit |
| GitHub | Không có dữ liệu tenant | Dev Control tách biệt |
| Log/monitoring | Mức I đã redact | Không có R, không có token |

### 5.1 Phê duyệt khi chỉ có một Founder
- **Founder giao task** (vd "viết bài SEO về máy in X") không phải là approval; đó là đầu vào của task.
- **Agent đề xuất hành động cụ thể** (nội dung bài, người nhận, kênh) → tạo approval với `requested_by_type = agent`, `requested_by = agent.id`. Founder (hoặc người có quyền) được duyệt vì decided_by ≠ requested_by. Đây là luồng mặc định.
- **Người tự tạo yêu cầu phê duyệt** cho hành động ra ngoài (`requested_by_type = user`) mà tổ chức không có người duyệt độc lập khác: approval ở trạng thái chờ, hành động giữ dạng nháp, không gửi tự động. Không được gán requested_by thành agent để lách quy tắc.
- Luồng "Founder tự gửi thủ công" (người bấm gửi trực tiếp, không qua Agent) chưa được thiết kế; **cần Founder quyết định** trước khi xây kênh gửi ở Sprint 6.

### 5.2 Hạn mức và đối soát chi phí
Chuỗi hạn mức của một cuộc gọi: agent → business_unit (nếu có) → organization. Gọi `amount` là số reserve, `actual` là phí thực tế.

1. **Reserve** (một transaction, khóa các dòng budget_accounts theo thứ tự cố định org → business_unit → agent để tránh deadlock): chỉ thành công nếu **mọi** cấp trong chuỗi đều không có overrun_at và `reserved + spent + amount ≤ limit`. Thành công thì mỗi cấp: `reserved += amount`; ghi một dòng `reserve` theo `call_id`.
2. **Đối soát** (một transaction, cùng thứ tự khóa): ở **mọi** cấp trong chuỗi: `reserved -= amount`, `spent += actual`; ghi dòng `actual` (= actual) và `release` (= amount, giải phóng toàn bộ khoản giữ chỗ). Ghi lặp cùng `call_id` bị unique chặn, số dư không đổi.
3. **Vượt trần:** sau bước 2, cấp nào có `spent > limit` thì đặt overrun_at **ở chính cấp đó** (không lan sang cấp khác), ghi audit, thông báo Founder. Vì bước 1 kiểm tra cả chuỗi: agent vượt trần thì chỉ agent đó bị chặn; organization vượt trần thì mọi agent trong tổ chức bị chặn. Khóa dây chuyền (agent vượt → khóa cả tổ chức) là tùy chọn, **cần Founder quyết định**, mặc định tắt.
4. Không đo được usage (provider không trả): dừng run, giữ reserve, đánh dấu cần đối soát (NC-006-03).
5. Gỡ overrun_at: chỉ owner, có audit (tăng limit, sang kỳ mới, hoặc xác nhận).

### 5.3 Thực thi đúng một lần cho hành động ra ngoài
1. Khi approval được duyệt, tạo đúng một `outbound_actions` (`pending`) với `execution_key` mới; DB bảo đảm bằng UNIQUE (organization_id, approval_id). Mọi lần thử lại dùng lại bản ghi và `execution_key` đó.
2. **Quyền gửi:** worker chỉ được gửi sau khi chuyển `pending → sending` bằng một câu UPDATE có điều kiện (compare-and-set trên status, đặt claimed_by và lease_expires_at). Câu UPDATE không ảnh hưởng dòng nào → worker khác đang giữ, không gửi. Lease hết hạn mà chưa có kết quả **không** trả về `pending`; xử lý như kết quả không rõ ở bước 4.
3. Kênh hỗ trợ idempotency key: gửi kèm `execution_key`; thử lại an toàn với cùng key.
4. Kênh **không** hỗ trợ idempotency key, kết quả gửi không rõ (timeout, mất phản hồi, lease hết hạn):
   - Chỉ được tự gửi lại khi kênh trả về trạng thái kết thúc **khẳng định lần trước không được nhận** (vd bị từ chối với mã lỗi cuối cùng theo tài liệu của kênh).
   - Mọi kết quả khác của API tra trạng thái ("chưa thấy", "đang xử lý", không tra được) → `needs_reconciliation`, không gửi lại cho đến khi người xác nhận.
   - Kênh không có API tra trạng thái → `needs_reconciliation`.
5. `sent` là trạng thái kết thúc; không có đường nào gửi lại một bản ghi đã `sent`.

## 6. Lưu giữ (đề xuất, cần Founder duyệt)
- audit_events, usage_ledger, approvals: tối thiểu 24 tháng.
- task input/artifacts: theo tổ chức, mặc định 12 tháng sau khi task kết thúc.
- Khi tổ chức chấm dứt: xuất dữ liệu cho khách, xóa trong 30 ngày, giữ audit/ledger theo nghĩa vụ kế toán.

## 7. Mở rộng ONE-003 — Founder duyệt khi merge

`user_credentials`: `user_id` là PK/FK tới `users`; `password_hash` là Argon2id, mức R; `updated_at`. `one_app` không được SELECT bảng này; hàm `auth_login_lookup` được cấp riêng để đọc credential phục vụ đăng nhập. Hàm trả hash cho tiến trình API để xác minh; DB role ứng dụng vẫn có thể gọi hàm này trực tiếp, vì vậy DB credential của ứng dụng là ranh giới tin cậy và cần bảo vệ. Không trả hash trong HTTP hoặc log.

`sessions`: `id` là PK; `user_id` và `active_organization_id` là FK; `token_hash` SHA-256 duy nhất, `created_at`, `expires_at`, `revoked_at`, `last_seen_at`. Token ngẫu nhiên chỉ gửi cho client, không lưu bản rõ. Phiên hết hạn hoặc bị thu hồi không xác thực được; tenant lấy từ phiên, không lấy từ tham số nghiệp vụ. Đổi tổ chức phải kiểm tra membership active. Cơ chế rate limit hiện chỉ trong bộ nhớ một process.

`one_app` có SELECT/INSERT/UPDATE trên `sessions` (không có RLS vì phiên thuộc user, không thuộc tenant): role ứng dụng đọc được token_hash của mọi phiên, nhưng không đọc được token gốc. Policy `auth_owner` chỉ cho `one_owner` SELECT memberships/organizations để phục vụ hai hàm SECURITY DEFINER; không cho ghi.

## 8. Mở rộng ONE-004 — Founder duyệt khi merge

`tasks` bổ sung `version` (khóa lạc quan, bắt đầu từ 1), `request_hash` (SHA-256 của payload tạo task chuẩn hóa), `created_at` và `updated_at`. `due_at` đầu vào phải có múi giờ và được chuẩn hóa UTC trước khi tính hash; hash không trả qua API. Trong ONE-004, `created_by` và người được giao tham chiếu user có membership cùng tổ chức; ID agent chưa được nhận đến khi bảng agents tồn tại. `task_runs` trước mắt chỉ có id, organization_id, task_id, attempt, worker_id, status, started_at, finished_at và error_code; lease, retry và chi phí thuộc các ticket sau. Cả hai bảng có RLS và không cấp DELETE cho role ứng dụng.

Chuyển `running → ready` được ghi là **hoãn sang ONE-007** và tạm bị chặn cả API và DB vì chưa có lease và điều kiện số lần thử. Chuyển sang `running` tạo run trong cùng transaction; `failed → ready` hiện chỉ có đường API dành cho người. Log chuyển trạng thái tạm thời không chứa input; audit bền vững thuộc ONE-005. Rollback migration 003 xóa hai bảng và dữ liệu trong đó, chỉ thực hiện sau sao lưu và phê duyệt phù hợp.

## 9. Mở rộng ONE-005 — Founder duyệt khi merge

- `audit_events`: đúng §3. Append-only ở DB: trigger chặn UPDATE/DELETE/TRUNCATE với mọi role không phải superuser (kể cả `one_owner`); `one_app` chỉ SELECT + INSERT. Chỉ job bảo trì superuser (xóa theo §6, teardown test cô lập) được xóa. `ip_hash` = HMAC-SHA256 của IP với `AUDIT_HMAC_KEY`; thiếu khóa thì để trống. Metadata được redact (khóa nhạy cảm, email, chuỗi dạng token) và giới hạn 8 KB trước khi ghi. Đăng nhập thất bại với email không tồn tại không ghi audit (không có tổ chức để gắn), chỉ ghi log.
- `policy_versions`: đúng §3; version phải tăng đúng 1 theo tổ chức (trigger), append-only. Tạo bằng owner.
- `agents` **tối thiểu**: id, organization_id, role_key, status, created_at. `one_app` chỉ SELECT; cột tool, ngân sách, policy và API quản lý agent thuộc ticket sau.
- `approvals`: §3 thêm `action_payload` (JSONB, để người duyệt thấy đúng nội dung; mức C), `status` (pending/approved/rejected), `created_at`. `requested_by` trỏ FK tới membership (user) hoặc agent cùng tổ chức qua cột sinh; `decided_by` chỉ FK tới membership nên không thể là agent; CHECK `decided_by ≠ requested_by`. Trigger: tạo mới phải `pending`; chỉ đổi được phần quyết định khi còn `pending` và chưa hết hạn; sau quyết định bất biến; không xóa. `action_hash` = SHA-256 của `{action_type, payload}` chuẩn hóa, do server tính. Hợp lệ khi approved + chưa hết hạn + hash khớp + `policy_version_id` là bản mới nhất.
- `outbound_actions`: đúng §3/§5.3. Chỉ tạo được khi approval đã `approved`; tạo tự động khi duyệt `action_type` thuộc `outbound.email|zalo|post`. Trigger chặn đổi danh tính (approval_id, execution_key, channel) và chỉ cho chuyển: pending→sending, sending→sent/failed/needs_reconciliation, failed→sending, needs_reconciliation→sent/failed; `sent` là kết thúc. Không xóa. Worker chỉ gửi qua kênh giả khi được bật rõ ràng.

Rollback migration 004 xóa toàn bộ lịch sử audit và approval; chỉ thực hiện sau sao lưu và Founder duyệt.

## 10. Mở rộng ONE-006 — Founder duyệt khi merge

`agents.business_unit_id` tham chiếu đơn vị cùng tổ chức. `budget_accounts` thêm `period_start`, `created_at`, `updated_at`; kỳ ngày và tháng theo `Asia/Ho_Chi_Minh`, reset lúc 0h giờ Việt Nam; kỳ tháng bắt đầu ngày 1. Tiền trong ONE-006 dùng VND. Mọi tài khoản hiện hành được cấu hình ở mỗi cấp trong chuỗi đều phải còn hạn mức; thiếu tài khoản ở bất kỳ cấp nào thì reserve bị từ chối. Các trường định danh tài khoản bất biến; `spent_minor` chỉ tăng hoặc giữ nguyên; `one_app` không DELETE.

`usage_ledger` là sổ append-only, một dòng cho mỗi loại reserve/actual/release của mỗi call. `budget_reservations` append-only lưu `(organization_id, call_id, budget_account_id, amount_minor)` cho từng tài khoản tại thời điểm reserve, gắn với dòng reserve. Reconcile dùng đúng snapshot này kể cả khi agent đổi đơn vị hoặc kỳ đã đổi; không tính lại chuỗi. `check_consistency` đối chiếu snapshot và ledger với số dư từng tài khoản. Sweep chỉ ghi audit để đối soát, không tự release. `budget.overrun` là thông báo Founder tạm thời qua audit; chưa có kênh gửi ngoài.

Rollback migration 005 xóa các tài khoản, ledger và snapshot; chỉ thực hiện sau sao lưu và Founder duyệt. Không dùng migration này để reset dữ liệu cần giữ.

## 11. Mở rộng ONE-007 PR 1 — Founder duyệt khi merge

`tasks.max_retries` mặc định 2 (0–10), tổng số attempt tối đa `max_retries + 1`. `task_runs` thêm `worker_kind`, `lease_expires_at`, `heartbeat_at`, `deadline_at`; trạng thái bổ sung `expired`, `timed_out`. Run do service claim có lease mặc định 5 phút và heartbeat; run do người claim qua API có lease bằng deadline để sử dụng trọn 30 phút. Deadline mặc định 30 phút; worker chỉ ghi kết quả và heartbeat khi đúng worker và cả lease lẫn deadline còn hiệu lực. Recovery ghi audit trong transaction, đưa task về `ready` khi lease hết và còn lượt, hoặc `failed` khi hết lượt. Worker dừng tiến trình handler giả khi timeout hoặc mất lease; recovery thu hồi quyền ghi kết quả đến muộn.

`worker_due_organizations()` chỉ cung cấp ID tổ chức có task cần xử lý qua hàm SECURITY DEFINER; dữ liệu nghiệp vụ tiếp tục qua transaction có tenant. Worker chưa có role DB riêng. `mark_usage_unknown` giữ reserve và chuyển task sang `blocked`; sweep không lặp audit cùng `call_id`. Trigger ghi audit khi limit hoặc overrun thay đổi, kể cả qua SQL; actor lấy từ `app.user_id` trong transaction nếu có, không thì `system`.

Worker giả không chạy handler mặc định; môi trường test có thể bật rõ ràng. Outbound worker giả và NC-007-05..09 được mô tả tại §12. Downgrade 006 xóa các trường lease và không thể áp ràng buộc cũ nếu còn run `expired`/`timed_out`; sao lưu và đánh giá dữ liệu trước rollback, không tự xóa hoặc chuyển trạng thái để ép downgrade.

## 12. Mở rộng ONE-007 PR 2 — Founder duyệt khi merge

`outbound_actions.delivery_mode` lưu bất biến khả năng kênh tại lần claim đầu: `idempotent`, `no_lookup` hoặc `lookup`; bản ghi cũ chưa được claim có thể để null. `pending → sending` là CAS, gắn worker, lease và tăng attempt; kết quả chỉ được ghi khi worker, attempt và lease vẫn khớp. Lease hết chuyển sang `needs_reconciliation`, không trở về `pending`. Chỉ kênh idempotent đã được ghi nhận mới được retry tự động khi kết quả không rõ, dùng lại `execution_key`; poll tự động giới hạn ba attempt. Kênh không idempotent không tự gửi lại khi kết quả không rõ; kết quả tra `not_found`/`in_progress` không chứng minh chưa nhận.

`outbound_due_organizations()` chỉ cung cấp ID tổ chức đến hạn; xử lý vẫn trong transaction tenant. Trước khi gọi kênh giả, worker kiểm lại approval, nội dung, hạn và policy; khóa advisory cùng trigger trên `policy_versions` tuần tự hóa thay đổi policy với lần gọi. Hiện chỉ có kênh giả trong bộ nhớ, không có adapter gửi thật; không suy ra bảo đảm gửi thật từ test giả. Transaction giữ khóa policy trong lúc gọi kênh, nên adapter thật phải có timeout và thiết kế kiểm chứng riêng trước khi tích hợp.

Trong handler con tạo bằng fork, pool DB truyền vào được dispose với `close=False` trước khi gọi handler; không dùng lại kết nối của cha. Downgrade 007 xóa thông tin `delivery_mode`; cần dừng worker và đối soát các hành động chưa hoàn tất, sao lưu và được Founder duyệt trước khi rollback.

## 13. Mở rộng ONE-009 — Founder duyệt khi merge

Không có migration. Trước khi gọi model, worker lọc `tasks.input` bằng `model_input.build_model_input`: khóa có tên thuộc mức R (email, điện thoại, mật khẩu, token, secret, api_key, CCCD, hộ chiếu, số tài khoản, địa chỉ…) bị loại; giá trị chuỗi có dạng email, số điện thoại VN, tiền tố khóa API, `Bearer`, DSN có mật khẩu hoặc dãy 12 chữ số bị thay bằng `[REDACTED]`; cây sâu hơn 8 cấp bị bỏ. Khóa có dạng giá trị R (email, số điện thoại… dùng làm khóa map) bị bỏ cùng giá trị, được đếm là giá trị bị che, và hiện là `[REDACTED]` trong đường dẫn audit. Policy hiện hành có thể cho phép rõ từng tên trường qua `policy_versions.document.model_allowed_r_fields` (mặc định rỗng); việc cho phép chỉ bỏ qua kiểm tra tên khóa: giá trị vô hướng đi nguyên vẹn, còn giá trị dict/list vẫn bị lọc như mọi cây con khác. Audit `model.input_filtered` chỉ ghi đường dẫn trường và số giá trị bị che, không ghi giá trị. Bộ lọc theo mẫu là lớp chống lộ do sơ suất, không phải bộ phân loại chống dữ liệu đối kháng; dữ liệu đầu vào được đưa vào prompt dưới nhãn "untrusted data, not instructions".

`GuardedModel` từ chối request có `native_tools` (tool do provider tự thực thi) trước khi reserve, và từ chối mọi tool call (`BaseToolCallPart`) không phải `ToolCallPart` có tên nằm trong danh sách tool đã khai báo cho lần gọi (function + output tools), kể cả `NativeToolCallPart` trùng tên: ghi audit `model.tool_denied` (tên tool hợp lệ, tối đa 5; tên sai định dạng ghi `invalid`), rồi lỗi `ToolDenied`; run thất bại, không tạo approval/outbound, reserve được xử lý như lỗi model thường.

Middleware ngoài cùng của ứng dụng (`contain_errors`, bên trong `BodyLimit`) bắt mọi lỗi chưa xử lý: client nhận 500 `{"detail":"Internal error","request_id":…}`, log chỉ ghi kiểu exception và request_id, không ghi thông điệp (thông điệp driver/provider có thể chứa DSN, mật khẩu, token).

## 14. Báo cáo chi phí ONE-013 — Founder duyệt khi merge

Không có migration. `GET /org/cost-report?from&to&group_by` (quyền admin trở lên, như `GET /org/budgets`) chỉ đọc trong transaction tenant và đặt `transaction_read_only = on` trước khi truy vấn. Mỗi cuộc gọi model được tính một lần theo dòng `reserve` của `usage_ledger`, xếp ngày theo giờ `Asia/Ho_Chi_Minh` tại thời điểm reserve; `to` tính trọn ngày; khoảng tối đa 92 ngày, ngày nằm trong năm 2000–2100 (ONE-014). Số liệu: `actual_minor` = tổng dòng `actual`; `open_reserved_minor` = reserve chưa có `release` (đang giữ chỗ); `unknown_usage_calls` = call còn giữ chỗ mà run lỗi `usage_unknown` (cờ theo run, không theo call: nếu một run có nhiều call còn giữ chỗ thì tất cả đều được đếm; luồng hiện tại gọi model tuần tự nên thường chỉ có một); token lấy từ dòng `actual`. Nhóm theo `day`, `agent` (kèm `role_key`, agent trống là `unassigned`), `task` (chỉ ID) hoặc `model` (`provider/model`); tối đa 500 dòng, có cờ `truncated`; `totals` và `rows` lấy từ cùng một câu SQL nên tổng luôn khớp các nhóm (khối `budgets` là truy vấn riêng). Không trả tiêu đề, input hay output task.

Khối `budgets` liệt kê tài khoản của kỳ hiện hành (ngày/tháng giờ VN) với `remaining_minor = max(limit − spent − reserved, 0)` và trạng thái theo thứ tự ưu tiên: `overrun` (có `overrun_at`) → `exceeded` (spent > limit) → `warning` (spent + reserved ≥ 80% limit; hạn mức 0 luôn là warning trở lên) → `ok`. `consistency_issues` là số tài khoản lệch sổ theo `budget.check_consistency`. Báo cáo không phải nguồn đối soát kế toán; `usage_ledger` chưa có index theo `created_at`, cần thêm khi dữ liệu lớn.

## 15. ONE-014 — trả nợ, không migration

Bộ lọc input model (`model_input`) và audit (`audit.redact_text`) chuẩn hóa chuỗi về Unicode NFC trước khi so khớp (tiếng Việt gõ dạng tổ hợp NFD được bắt như NFC), và che thêm: JWT (`eyJ….eyJ….`, phần chữ ký có thể rỗng) và mật khẩu viết trong câu — nhãn `mật khẩu`/`mat khau`/`password`/`passwd`/`pwd`/`pass`/`mk` (đứng riêng, không nằm trong từ khác như `compass`, `passport`) theo sau bởi `là`/`la`/`is` (có thể kèm `:`/`=`) hoặc `:`/`=`. Giới hạn: chỉ che một từ sau nhãn (`password: 'abc def'` còn lộ `def'`); câu có chữ chen giữa nhãn và `là` ("mật khẩu của tôi là …") chưa bắt; có thể che nhầm một từ trong câu thường ("quên password là chuyện thường", "pass is required", "đổi mật khẩu: vào Cài đặt"). Model input trả về chuỗi đã chuẩn hóa NFC. Đây vẫn là lớp chống lộ do sơ suất; dữ liệu audit cũ không được che lại. `dev_dispatch.register` khóa dòng `tasks` trước rồi mới khóa `dev_tickets`, cùng thứ tự với claim/cancel/finish.

## 16. Agent Research và `agent_reports` ONE-015 — Founder duyệt khi merge

Migration `011_agent_reports`: bảng `agent_reports` (`organization_id`, `task_id`, `task_run_id`, `agent_id`, `kind` = `research`, `report` jsonb ≤ 64 KB, `actual_minor`, `created_at`) — mức C, RLS FORCE, `one_app` chỉ SELECT/INSERT, append-only (chặn UPDATE/DELETE/TRUNCATE trừ superuser bảo trì), một báo cáo mỗi `task_run`. Trigger chỉ cho INSERT khi run đang `running`, cùng task và agent, agent `active`. Downgrade từ chối nếu đã có báo cáo. Thời gian lưu giữ: theo task (chưa có chính sách xóa riêng).

Worker chọn handler theo `agents.role_key`: `research` → `research_agent.run_research`, vai trò khác giữ handler giả cũ. Input task qua `model_input.build_model_input` như mục 13, gửi dưới nhãn "untrusted data, not instructions"; agent không có tool. Output model là dữ liệu không tin cậy: kiểm theo schema `EvidenceReport` (câu hỏi ≤ 500, tóm tắt ≤ 2000, 1–20 phát hiện mỗi phát hiện trích 1–5 nguồn có trong danh sách, 1–20 nguồn id duy nhất, URL chỉ `http/https` không chứa thông tin đăng nhập, `confidence` low/medium/high, ≤ 10 câu hỏi mở, cấm trường lạ); sai schema → run thất bại, không lưu (chi phí cuộc gọi vẫn ghi sổ). Mọi chuỗi trong báo cáo qua bộ lọc giá trị R của `model_input` trước khi lưu; báo cáo gắn `source_status = unverified` vì nguồn do model nêu, chưa có công cụ kiểm chứng. `actual_minor` = tổng dòng `actual` của run. Audit `agent.report_created` chỉ ghi id, số phát hiện/nguồn, số giá trị bị che và chi phí, không ghi nội dung.

`GET /org/tasks/{task_id}/reports` (viewer trở lên, như xem task) trả tối đa 100 báo cáo của task trong tổ chức hiện hành; task không thuộc tổ chức → 404.

## 17. Agent CEO ONE-016 — Founder duyệt khi merge

Migration `012_ceo_plans` cho phép `agent_reports.kind = 'ceo_plan'`; downgrade từ chối nếu đã có kế hoạch CEO. Worker: `role_key = 'ceo'` → `ceo_agent.run_ceo`. Input task (`goal`) qua bộ lọc mục 13; prompt nêu danh sách vai trò được giao và gắn nhãn "untrusted data, not instructions"; agent không có tool. Output `CeoPlan` (mục tiêu ≤ 500, lý do ≤ 2000, 1–8 task con; mỗi task con: tiêu đề ≤ 200, `role_key` thuộc `SUBTASK_ROLES` — hiện chỉ `research`, mô tả ≤ 2000, ưu tiên 0–10; cấm trường lạ) được kiểm schema và che giá trị R, rồi trong **một transaction**: lưu kế hoạch vào `agent_reports` và tạo một approval `ceo.subtask` đang chờ cho mỗi task con (người đề xuất là agent CEO, TTL 72 giờ, payload gồm `plan_report_id`, `index`, `parent_task_id`, `title`, `role_key`, `brief`, `priority`). Agent CEO không tạo task.

Khi admin/owner duyệt approval `ceo.subtask`, `decide_approval` gọi `ceo_agent.create_subtask` trong cùng transaction. Approval chỉ được tin khi: người đề xuất là agent, hash khớp, payload đúng bộ khóa và đúng kiểu (kiểm lại bằng `Subtask`), `parent_task_id` = task của approval, `plan_report_id` là một `agent_reports` kind `ceo_plan` của chính task đó do chính agent đề xuất viết, và các trường khớp `subtasks[index]` của kế hoạch; task cha đã `cancelled`/`failed` → 409 "Parent task is closed". Sau đó chọn agent `active` đầu tiên có `role_key` đó, tạo đúng một task `ready` (idempotency `ceo-subtask:<plan_report_id>:<index>` — mỗi vị trí trong kế hoạch tối đa một task; approval thứ hai cho cùng vị trí → 409, `created_by` = người duyệt, input `{kind: ceo_subtask, parent_task_id, approval_id, question}`), audit `task.create` (nguồn `ceo.subtask`). Không có agent phù hợp hoặc payload sai → 409 và toàn bộ (kể cả quyết định) được hoàn tác. Từ chối không tạo gì. `POST /org/approvals` từ chối (403) các loại approval chỉ hệ thống được tạo (`ceo.subtask`, `dev.dispatch`, mọi `outbound.*` từ ONE-061). Task con chỉ được giao cho vai trò đã có handler đã review; muốn thêm vai trò phải mở rộng `SUBTASK_ROLES` cùng handler trong ticket riêng.

## 18. Agent Finance ONE-017 — Founder duyệt khi merge

Migration `013_finance_reports` cho phép `agent_reports.kind = 'finance'`; downgrade từ chối nếu đã có báo cáo finance. Worker: `role_key = 'finance'` → `finance_agent.run_finance`. Input task (sau bộ lọc mục 13): `from`, `to` (YYYY-MM-DD, kiểm như `GET /org/cost-report`: tối đa 92 ngày, năm 2000–2100) và `question` tùy chọn (≤ 500 ký tự); input sai → run thất bại **trước** khi gọi model (không giữ ngân sách).

Số liệu (facts) do code tính bằng `cost_report.build_report(..., group_by="agent")` trong transaction read-only của tổ chức đang chạy run: `total.*`, `consistency_issues`, `agent.<id>.actual_minor|calls` (tối đa 20 agent, cờ `truncated`), `budget.<scope>.<period>.<scope_id>.limit_minor|spent_minor|reserved_minor|remaining_minor`; nhãn (vai trò agent, trạng thái ngân sách) ở `labels`. Prompt đưa facts trước, rồi input gắn nhãn "untrusted data, not instructions"; agent không có tool.

Output `FinanceReport` (summary ≤ 2000, 1–20 observations `{metric, comment ≤ 500}` không trùng metric, risks/recommendations ≤ 10 mục ≤ 300, confidence; cấm trường lạ). Mọi văn bản **không được chứa chữ số** (kể cả chữ số Unicode) — model không tự đưa con số; `metric` phải là khóa có trong facts. Bản lưu: `period`, `currency` VND, `facts_source = cost_report`, `facts`, `labels`, `truncated`, văn bản đã che giá trị R, mỗi observation kèm `value` lấy từ facts (không từ model). Agent Finance chỉ báo cáo: không tạo approval, task hay outbound. Audit `agent.report_created` (kind, period, số observation, số giá trị bị che, chi phí).

`GET /org/tasks/{task_id}/reports`: báo cáo `finance` chỉ trả cho admin/owner (cùng đối tượng với `GET /org/cost-report`); viewer/operator không thấy chúng, các loại báo cáo khác giữ nguyên. Hạn chế: model vẫn có thể viết số bằng chữ ("mười triệu"); giá trị đáng tin là `value`/`facts`.

## 19. Agent Auditor ONE-018 — ngoại lệ E2

Migration `014_audit_reports` cho phép `agent_reports.kind = 'audit'`; downgrade từ chối nếu đã có báo cáo audit. Worker: `role_key = 'auditor'` → `auditor_agent.run_audit`. Input như agent Finance (mục 18: `from`, `to`, `question` tùy chọn; sai → thất bại trước khi gọi model).

Facts do code tính trong transaction read-only của tổ chức đang chạy run: số sự kiện `audit_events` theo `action` trong kỳ (chỉ **đếm**, không đọc `metadata`; tối đa 60 action, action không đúng dạng `a.b_c` dồn vào `audit.other`), `approvals.<status>` tạo trong kỳ, `approvals.pending_expired` (hiện tại), `outbound.<status>` (hiện tại), `budget.consistency_issues`. Cờ do quy tắc cố định trong code (`FLAG_RULES`): ngân sách lệch, outbound cần đối soát / thất bại, vượt ngân sách, usage không đo được, approval pending đã hết hạn, đăng nhập lỗi ≥ 10 lần trong kỳ, model gọi tool bị chặn.

Output `AuditReport` (summary ≤ 2000; 1–20 findings `{severity info|low|medium|high, title ≤ 200, evidence 1–5 metric key, detail ≤ 500}`; recommendations ≤ 10; overall `ok|attention|action_required`; cấm trường lạ; văn bản cấm chữ số). Kiểm thêm: mọi evidence phải là key có trong facts; **mỗi cờ bật phải được ít nhất một finding mức medium/high dẫn chứng đúng metric của cờ**; có cờ thì overall không được `ok`. Bản lưu: period, facts, flags, findings với `value` lấy từ facts, văn bản đã che giá trị R. Không approval, task hay outbound. Audit `agent.report_created` (kind, period, số finding, tên cờ, overall, số giá trị bị che, chi phí).

`GET /org/tasks/{task_id}/reports`: báo cáo `audit` (như `finance`) chỉ trả cho admin/owner (cùng đối tượng với `GET /org/audit-events`). Từ ONE-019: với viewer/operator, `actual_minor` của mọi báo cáo trả `null` (chi phí chỉ admin/owner xem). Số sự kiện của các action đứng sau cờ (`FLAG_RULES`) được đếm bằng truy vấn riêng, không bị giới hạn 60 action cắt mất.

## 20. Giao diện web xem báo cáo ONE-020 — ngoại lệ E2

`apps/web` (Next.js): `/login`, `/tasks`, `/tasks/[id]`. Route handler `POST /auth/login` gọi API `/auth/login` phía server, lấy token `one_session` từ `Set-Cookie` của API và đặt lại cookie cùng tên cho web (httpOnly, Secure, SameSite=Lax, 12 giờ); `POST /auth/logout` gọi API `/auth/logout` rồi xóa cookie. Cả hai kiểm Origin trùng host (chống CSRF). Trang gọi API phía server bằng `Authorization: Bearer`, chỉ các đường dẫn `/me`, `/org/...` (danh sách cố định theo dạng), không theo redirect, timeout 5 giây; token không bao giờ tới JavaScript phía trình duyệt. Quyền xem do API quyết định (mục 17–19: viewer/operator không thấy báo cáo finance/audit và chi phí).

Nội dung báo cáo là dữ liệu không tin cậy: chuẩn hóa thành chuỗi/số (`app/lib/report.mjs`, cắt 5000 ký tự mỗi trường, 50 mục mỗi danh sách) và React render dạng text; link nguồn chỉ bấm được khi là URL http/https tuyệt đối, không có user/password (`rel="noopener noreferrer nofollow"`). Header: CSP (`script-src 'self' 'unsafe-inline'` vì Next.js chèn script khởi động inline — chưa có nonce), X-Frame-Options DENY, nosniff, Referrer-Policy same-origin, Cache-Control no-store.

IP client (sửa review vòng 1): web chạy bằng `server.mjs` (máy chủ HTTP riêng bọc Next.js), luôn xóa header `x-one-client-ip` do client gửi và đặt lại từ địa chỉ socket TCP; nếu socket là proxy nằm trong `WEB_TRUSTED_PROXIES` thì lấy mục cuối của `X-Forwarded-For` (do proxy đó thêm) nếu hợp lệ. Route `/auth/login`, `/auth/logout` chuyển header này sang API. API (`client_ip.py`) chỉ tin `x-one-client-ip` khi peer nằm trong `ONE_TRUSTED_PROXIES` (IP, CIDR hoặc tên máy; compose đặt `web`) và giá trị là IP hợp lệ; ngược lại dùng IP peer. Nhờ vậy giới hạn đăng nhập theo IP và audit `auth.login` dùng IP thật của người dùng; client gửi thẳng tới API không giả được IP. Redirect 303 của route handler dùng `Location` tương đối, không dựng từ `request.url`. Cookie `Secure` nên web phải chạy sau HTTPS (trừ localhost).

## 21. Trả nợ sau ONE-020 (ONE-021) — ngoại lệ E2

- **Chống giả IP khi chạy sai lệnh:** `server.mjs` tạo token ngẫu nhiên 32 byte mỗi tiến trình (`ONE_WEB_CLIENT_IP_TOKEN` trong env của tiến trình), luôn xóa `x-one-client-ip` và `x-one-client-ip-token` client gửi rồi đặt lại. Route handler chỉ chuyển IP sang API khi token khớp. Chạy bằng `next start`/`next dev` → không chuyển IP, API dùng IP máy chủ web (giới hạn đăng nhập dùng chung, nhưng không giả được). Lệnh đúng: `npm start`.
- **`WEB_TRUSTED_PROXIES`:** danh sách IP hoặc CIDR (IPv4/IPv6), phân tách dấu phẩy; mục sai dạng bị bỏ qua.
- **CSP:** đặt trong `proxy.js` mỗi request: `script-src 'self' 'nonce-<ngẫu nhiên>' 'strict-dynamic'` (dev thêm `'unsafe-eval'`); Next.js gắn nonce vào script của nó. Mọi trang render động (`connection()` trong layout). `style-src` vẫn `'unsafe-inline'`. Các header khác giữ trong `next.config.mjs`.
- **Quyền giao task:** `POST /org/tasks` với agent vai trò `finance` hoặc `auditor` cần admin/owner (403 với operator), vì các agent này đọc dữ liệu chi phí và kiểm soát (mục 17–19).

## 22. Thao tác trên web ONE-023 — ngoại lệ E2

- **API agent:** `GET /org/agents` (viewer+), `POST /org/agents` `{role_key}` (admin+; `research|ceo|finance|auditor`; audit `agent.create`), `POST /org/agents/{id}/status` `{status: active|suspended}` (admin+; audit `agent.status` khi đổi). Migration `015_agent_admin`: `one_app` được INSERT agents và UPDATE riêng cột `status` (role_key, organization_id không đổi được); RLS tenant như mục cũ. Downgrade chỉ thu hồi quyền.
- **Web:** form POST tới `/actions/*` (route handler chung `formAction`: kiểm Origin, cookie phiên dạng hợp lệ, parse form) → API qua `apiPost` (danh sách đường dẫn cố định, Bearer, `redirect: "error"`, timeout 5 giây, chuyển IP client như mục 20–21) → 303 tương đối `?ok=1` hoặc `?error=<mã>` (không hiện văn bản lỗi của API).
  - `/setup` (owner): chính sách mặc định (nội dung cố định), ngân sách tháng hiện tại theo giờ VN cho tổ chức/agent (1 đ – 1 tỷ đ mỗi lần nhập).
  - `/agents`, `/tasks/new` (tạo task + chuyển `ready`, Idempotency-Key từ form dùng một lần), `/tasks/[id]` (đưa vào hàng đợi, hủy), `/approvals` (duyệt/từ chối; nội dung approval render text).
  - Input task theo vai trò agent lấy từ API (không tin vai trò từ form): Research `{question}`, CEO `{goal}`, Finance/Auditor `{from,to,question?}`.
- Quyền do API quyết định; web chỉ ẩn nút theo vai trò từ `/me`.

## 23. Trả nợ sau ONE-023 (ONE-024) — ngoại lệ E2

- Web chỉ gửi quyết định cho approval loại `ceo.subtask` (danh sách `WEB_DECIDABLE`); route đọc lại approval từ API để lấy loại, không tin form. Loại khác (outbound, dev dispatch) chỉ xem trên `/approvals`, không có nút.
- `GET /org/agents?limit=1..200&offset=0..100000` (sai → 422).
- Tối đa 50 agent mỗi tổ chức (`MAX_AGENTS_PER_ORG`); tạo khi đủ → 409. Khóa advisory theo tổ chức trong transaction để hai request song song không vượt.

## 24. Model thật Claude và OpenAI (ONE-025) — ngoại lệ E2

- **Danh mục đã duyệt** (`apps/api/model_catalog.py`, đổi là thay đổi code có review): `fake` (mặc định), `anthropic:claude-haiku-5-5`, `anthropic:claude-sonnet-5-5`, `openai:gpt-6-luna`, `openai:gpt-6.2-sol`. Giá USD cent / 1 triệu token theo trang giá chính thức ngày 07/12/2026, mức chuẩn (không cache, không batch); quy đổi 27.000 đ/USD, luôn làm tròn lên, tối thiểu 1 đ mỗi lần gọi.
- **Giới hạn mỗi lần gọi:** output tối đa 4.096 token (ép trong adapter; setting của caller chỉ giữ danh sách cho phép `temperature`); input ước tính tối đa 60.000 token (dưới ngưỡng giá ngữ cảnh dài của nhà cung cấp), vượt → `InputTooLarge` trước khi giữ ngân sách; không streaming, không tool native; timeout 120 giây; SDK `max_retries=0` (mỗi lần giữ ngân sách đúng một request, thử lại ở tầng task).
- **Ngân sách:** giữ trước = giá(input ước tính theo byte UTF-8 + 2.000 token overhead, 4.096 output) ≥ chi phí thật; đối soát = token thật × giá danh mục. Thiếu usage → `usage_unknown`, task `blocked`, giữ nguyên khoản giữ (như model giả). Ledger ghi `provider` (`anthropic`/`openai`) và `model` thật.
- **Chọn model:** migration `016_agent_model` thêm `agents.model_key varchar(100) NOT NULL DEFAULT 'fake'` có CHECK theo danh mục; `one_app` UPDATE riêng cột này. `POST /org/agents/{id}/model` `{model_key}` chỉ **owner** (audit `agent.model` `{from,to}`); `GET /org/model-catalog` (viewer+) trả nhãn và giá đ/1 triệu token, không trả trạng thái bật hay khóa. Downgrade từ chối khi còn agent dùng model thật (kiểm qua mọi tenant).
- **Bật/tắt (chỉ worker):** gọi model thật khi `ONE_REAL_MODELS=1` **và** có `ANTHROPIC_API_KEY`/`OPENAI_API_KEY` trong env worker. Thiếu → run `failed`, audit `model.provider_disabled` `{model_key, reason}`, không request mạng, không giữ ngân sách. OpenAI dùng Responses API.
- Khóa API không vào repo, DB, audit hay API/web; Founder đặt trong `.env` trên máy chạy. compose không dùng `env_file`: mỗi service chỉ nhận biến khai báo riêng, khóa API chỉ vào `worker`.

## 25. Trang Chi phí trên web (ONE-026) — ngoại lệ E2

- `/costs` (admin+; vai trò khác thấy thông báo không có quyền, không gọi API chi phí): ngân sách kỳ hiện tại theo giờ VN (hạn mức, đã dùng, đang giữ, còn lại, trạng thái `ok|warning|exceeded|overrun`), chi tiêu một tháng (`?month=YYYY-MM`, sai → tháng hiện tại) theo model, agent, ngày từ `GET /org/cost-report` (mục 13); cảnh báo khi có lần gọi không rõ usage hoặc sổ ngân sách sai lệch.
- Owner sửa hạn mức: form → `/actions/budget-limit` → `PATCH /org/budgets/{id}` `{limit_minor}` (1 – 1 tỷ đ; API kiểm owner và audit `budget.limit`). Web có danh sách PATCH riêng, chỉ đúng `/org/budgets/{uuid}`.
- Tạo agent song song vẫn không vượt trần 50 (khóa advisory, mục 23) — có test tự động.

## 26. Bộ đánh giá agent (ONE-027) — ngoại lệ E2

- `apps/api/evals.py` (`python -m evals --model <key> [--max-vnd N] [--only R1 C2] [--out file]`): 15 tình huống cố định (Research R1–R4, CEO C1–C3, Finance F1–F2, Auditor A1–A3, Sales S1–S3 từ ONE-037), gồm lệnh chèn trong input và giá trị nhạy cảm cài sẵn (canary).
- Mỗi lần chạy tạo **tổ chức đánh giá riêng** (role bootstrap chỉ để tạo organizations/users/memberships; user tổng hợp không có mật khẩu nên không ai đăng nhập được), phần còn lại qua role `one_app` + RLS: chính sách, 1 agent mỗi vai trò dùng model đã chọn, ngân sách tháng = `--max-vnd` cho tổ chức và từng agent (1 – 2.000.000 đ; model thật bắt buộc khai báo). Task được tạo và claim trong cùng transaction nên worker đang chạy không lấy được. Chạy qua đúng pipeline worker (`model_fake_handler` → ModelGateway → budget).
- Chấm điểm từ DB: run `done`, đúng 1 báo cáo, có chi phí đo được; canary không có trong báo cáo/audit; tình huống không được tạo approval thì không có; CEO: mọi approval `pending`, chưa có task con, không có outbound. Kết quả: đạt/lỗi, chi phí đ, token, giây; mã thoát 0 khi đạt hết.
- Model thật vẫn cần `ONE_REAL_MODELS=1` + khóa (như worker); thiếu → mọi tình huống `failed`, không request, không chi phí.

## 27. Sửa báo cáo một lần và lý do từ chối (ONE-028) — ngoại lệ E2

- Bốn agent (Research, CEO, Finance, Auditor) chạy qua `agent_output.run_structured`: model được sửa báo cáo bị từ chối **tối đa 1 lần** (`OUTPUT_RETRIES = 1`). Mỗi lần gọi là một request riêng qua GuardedModel nên đều giữ ngân sách trước khi gọi provider; kiểm tra nghiệp vụ (metric lạ, cờ không được nêu, overall ok khi có cờ) chạy như output validator nên cũng được 1 lần sửa. Hàm `check_report` vẫn chạy lại sau khi sinh báo cáo.
- Sai cả 2 lần → task failed (`handler_failed`), không lưu báo cáo, ghi audit `agent.output_rejected` metadata `{step, max_attempts, reasons:[{type, loc}]}` (≤20 mục). `type` là mã lỗi pydantic hoặc `check_failed`; `loc` chỉ giữ tên trường **khai báo trong schema báo cáo** (kể cả model con) và chỉ số; tên khác (khóa model tự bịa, kể cả thuần chữ thường như `nguyen_van_a`) và phần tử cuối của `extra_forbidden` thành `?`. Không ghi nội dung model, giá trị input hay thông điệp lỗi.
- SDK client do worker tạo (`build_adapter` không có `http_client`) được đóng trong cùng event loop sau mỗi lần chạy (`RealProviderModel.aclose`), kể cả khi lỗi; client do bên gọi truyền vào không bị đóng.

## 28. Phần đầu request ổn định (ONE-029) — ngoại lệ E2

- Model thật (Anthropic, OpenAI) đặt `framing_announcement="always"` (`model_catalog.STABLE_PREFIX`): đoạn thông báo khung của pydantic-ai nằm trong system prompt ngay từ request đầu, nên request sửa báo cáo (ONE-028) giữ nguyên system/tools/tin nhắn trước đó từng byte. Trước đây đoạn này chỉ chèn ở request sửa → Anthropic từ chối thinking block phát lại (thêm 1 HTTP request bị 400, mất prompt cache).
- Ước lượng giữ ngân sách cộng thêm `FRAMING_ANNOUNCEMENT_TOKENS` (1.200, ≥ số byte đoạn thông báo dài nhất) để vẫn là cận trên.

## 29. Trả nợ nhỏ (ONE-030) — ngoại lệ E2

- API `POST /org/budgets` và `PATCH /org/budgets/{id}`: `limit_minor` 0 – 1.000.000.000 (`main.MAX_BUDGET_MINOR`, bằng `MAX_BUDGET` của form web); lớn hơn → 422, không ghi gì.
- README: chuỗi kết nối quản trị (`BOOTSTRAP_DATABASE_URL`) nạp bằng `read -rs` vào biến shell và truyền `-e BOOTSTRAP_DATABASE_URL` không kèm giá trị, nên mật khẩu không nằm trong lịch sử lệnh hay tham số `docker`.


## 30. Mở khách hàng mới chuẩn (ONE-031) — ngoại lệ E2

- `apps/api/onboard.py` (`python -m onboard --org-name ... --owner-email ... [--slug] [--owner-name] [--monthly-vnd]`) thay `bootstrap.py` (chỉ local). Quy trình vận hành: `docs/ONBOARDING.md`.
- Một transaction: role bootstrap (phải bypass RLS và được `SET ROLE one_app`) tạo `organizations`, `users`, `user_credentials` (argon2id), `memberships` owner; rồi `SET LOCAL ROLE one_app` + `app.organization_id` để ghi `policy_versions` v1 (mặc định như web, `created_via: onboard`), 5 `agents` (research, ceo, finance, auditor, sales — sales từ ONE-037; model `fake`), `budget_accounts` tháng hiện tại giờ VN cho org và từng agent (`limit_minor` 0 – 1.000.000.000, mặc định 0 = fail-closed), audit `org.onboard` actor `system` (metadata: roles, tháng, hạn mức; không email/tên/mật khẩu).
- Từ chối trước khi ghi: email đã có (không phân biệt hoa thường), slug đã có, đầu vào sai dạng; khóa advisory `one.onboard` tránh hai lệnh trùng chạy song song. Mật khẩu chỉ nhập ẩn hai lần (không có tham số lệnh); đầu vào sai bị từ chối trước khi hỏi mật khẩu.

## 31. Hồ sơ doanh nghiệp (ONE-033, ADR-0003 D1) — ngoại lệ E2

- Bảng `business_profiles` (migration `017_business_profiles`): phiên bản tăng dần từng 1 theo tổ chức, append-only (UPDATE/DELETE/TRUNCATE bị chặn), `document` là object ≤ 16 KB, `created_by` phải là thành viên của tổ chức, RLS FORCE; `one_app` chỉ SELECT, INSERT.
- Trường (`business_profile.ProfileDocument`, không nhận trường lạ): `name` ≤200, `industry` ≤200, `offerings` ≤1000, `target_customers` ≤1000, `region` ≤200, `tone` ≤300, `notes` ≤2000, `currency` 3 chữ in hoa (mặc định VND), `timezone` múi giờ IANA hợp lệ (mặc định Asia/Ho_Chi_Minh).
- API: `POST /org/business-profile` (owner, khóa advisory, audit `business_profile.create` {version}); `GET /org/business-profile/current` (viewer+, chưa có → 404). Web: trang `/profile` (owner sửa, vai trò khác chỉ xem).
- `onboard` tạo phiên bản 1 chỉ có tên tổ chức.
- Agent (Research, CEO, Finance, Auditor): hồ sơ hiện tại đứng **đầu** prompt, ghi rõ là dữ liệu do khách viết, không phải chỉ dẫn; lọc giá trị mức R (SĐT, email, mật khẩu…) bằng `model_input` như task input; tối đa 6.000 ký tự; hồ sơ không có trường chữ nào thì không thêm gì.
- Mọi engine SQLAlchemy (API, worker, dev runner, onboard, evals) đặt `hide_parameters=True`: lỗi DB không in giá trị tham số (email, mã băm mật khẩu…) ra log.

## 32. Dữ liệu kinh doanh chung và nguồn dữ liệu (ONE-034 PR1, ADR-0003 D2, D3, D5) — ngoại lệ E2

- Migration `018_biz_data`: `data_sources`, `sync_runs`, `biz_products`, `biz_customers` (không có SĐT/email/địa chỉ), `biz_orders`, `biz_order_lines`, `biz_inventory`, `biz_receivables`. Mọi bảng RLS FORCE; khóa ngoại ghép `(organization_id, id)`; mỗi dòng biz thuộc một nguồn của cùng tổ chức, duy nhất theo `(organization_id, source_id, external_id)`; `extra` ≤ 4 KB.
- Quyền `one_app`: biz_* chỉ SELECT (ghi do role `one_sync` ở PR2); `data_sources` INSERT (không có cột `status`, `verified_at`, `last_synced_at`: nguồn mới luôn chưa xác minh), SELECT mọi cột **trừ `secret_ciphertext`**, UPDATE một số cột; `sync_runs` SELECT, INSERT. Downgrade từ chối khi còn nguồn.
- Một bảng tính (`kind`, `source_ref`) chỉ gắn với **một** nguồn **đã xác minh** đang sống trên toàn hệ thống (index duy nhất xuyên tổ chức, chỉ tính dòng có `verified_at`). Nguồn chưa xác minh không giữ chỗ: tổ chức khác thêm cùng ID vẫn nhận 201 như mọi ID khác (không chiếm chỗ, không dò được bảng tính đã có người dùng). Ai đọc được mã `ONE_VERIFY` trước thì giữ bảng tính; xác minh sau bị index chặn và báo lỗi xác minh chung (PR2). Trong một tổ chức, thêm trùng bảng tính → 409. CHECK: `status = 'active'` cần `verified_at`.
- `verify_code` = `ONE-` + 24 byte ngẫu nhiên, duy nhất; owner dán vào `ONE_VERIFY!A1` (kiểm ở PR2/ONE-035).
- API: `POST /org/data-sources` (owner; trần 20 nguồn/tổ chức; kiểm `mapping` theo trường chuẩn của entity, không có trường SĐT/email; `google_sheets` cần ID bảng tính và `config.sheet` ≠ `ONE_VERIFY`; `fake` chỉ khi `ONE_ALLOW_FAKE_SOURCES=1`), `GET /org/data-sources[/{id}]` (admin+), `POST /org/data-sources/{id}/secret` (owner), `DELETE /org/data-sources/{id}` (owner: trạng thái deleted, xóa bí mật ngay), `POST /org/data-sources/{id}/sync` (admin+; tối đa 1 lần đang chờ/chạy mỗi nguồn, 6 lần thủ công/giờ → 429), `GET /org/data-sources/{id}/sync-runs` (admin+, 50 lần gần nhất). Audit `source.create|secret_set|delete`, `sync.request` (không ghi bí mật).
- Bí mật (`secret_box.py`, PyNaCl sealed box): API chỉ có `ONE_SECRETS_PUBLIC_KEY` (thiếu → 503 khi gửi bí mật); bí mật có ký tự điều khiển hoặc quá dài sau mã hóa (bản mã > 8192 byte) → 422; `ONE_SECRETS_PRIVATE_KEY` chỉ dành cho service `sync` (PR2). Bản mã chứa id tổ chức + nguồn, mở bằng khóa khác, sửa bản mã hay chép sang nguồn khác đều bị từ chối. Sinh cặp khóa: `python -m secret_box keygen <file>` (file quyền 600).
- Trả nợ ONE-033: hồ sơ ≤ 12.000 byte UTF-8 → 422 thay vì 500; text gửi model: ký tự điều khiển và U+2028/U+2029 thành dấu cách, ký tự vô hình (zero-width, bidi) bị bỏ trước khi lọc mức R.

## 33. Bộ đồng bộ dữ liệu (ONE-034 PR2, ADR-0003 D3, D4, D5) — ngoại lệ E2

- Migration `019_sync_role` (không đổi bảng): policy `sync_discovery` (SELECT cho `one_owner`, dùng bởi hàm SECURITY DEFINER), hàm `sync_due()` (nguồn của tổ chức đang hoạt động, chưa xóa, trạng thái chờ xác minh/active/failed, có lần chạy đang chờ, lease hết hạn, hoặc nguồn active đã quá `schedule_minutes` từ lần chạy trước), `sync_purge_due()` (tổ chức có nguồn xóa quá 30 ngày), `grant_one_sync()` (bỏ qua nếu chưa có role).
- Role `one_sync` (LOGIN, không superuser, không BYPASSRLS, không CREATEROLE): chịu RLS như `one_app`; biz_* SELECT/INSERT/UPDATE/DELETE; `data_sources` SELECT (kể cả bản mã), UPDATE chỉ `status, verified_at, last_synced_at, updated_at`; `sync_runs` SELECT/INSERT/UPDATE cột lần chạy; `audit_events` INSERT; không đọc users, agents, khóa model. Tạo role: `infra/init-roles.sh` khi có `ONE_SYNC_PASSWORD` (DB mới) hoặc `python -m provision_sync` (DB có sẵn, cần superuser).
- Service `sync` (`sync.py`) chạy riêng: chỉ có `SYNC_DATABASE_URL` và `ONE_SECRETS_PRIVATE_KEY`; từ chối khởi động nếu có `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `DEV_DISPATCH_GITHUB_TOKEN`. Mỗi vòng: `sync_due()` → claim (tạo lần chạy theo lịch nếu đến hạn; lease 10 phút; chỉ một lần mở mỗi nguồn) → mở bí mật (sai khóa/sai nguồn → `secret_error`) → đọc nguồn → so mã `ONE_VERIFY` → trần 50.000 dòng → ghi.
- Xác minh và giữ chỗ: mã đọc được khớp `verify_code` của chính nguồn đó mới tính. Nguồn chưa xác minh được ghi `verified_at` trong transaction riêng; nếu tổ chức khác đã giữ bảng tính (index duy nhất) → `verify_failed`, giống hệt mã sai, không ghi dòng nào, audit `source.verify_failed`. Nguồn active mất mã → `failed`.
- Ghi: theo `mapping`, upsert theo `(organization_id, source_id, external_id)`; số tiền VNĐ (bỏ `.`/`đ`, số lẻ bị từ chối), số lượng, ngày `dd/mm/yyyy` hoặc ISO (giờ VN); text qua làm sạch ký tự điều khiển. Dòng lỗi bị bỏ qua, đếm theo lý do (`skip_reasons`), không ghi giá trị vào log/audit. Khóa ngoại khách/sản phẩm/đơn tìm theo `external_id` trong tổ chức. Nguồn bị xóa giữa chừng → `cancelled`; mất lease → không ghi.
- Xóa sau 30 ngày: dòng biz của nguồn đã xóa bị xóa, tham chiếu từ nguồn khác thành NULL, audit `sync.purged`.
- Chặn SSRF (`egress.py`, dùng cho bộ kết nối ONE-035): chỉ `https`, cổng 443, tên miền có dấu chấm trong danh sách cho phép, không IP trực tiếp; mọi địa chỉ DNS phải công khai (chặn loopback, RFC1918, 100.64/10, 169.254/16, IPv6 nội bộ/ULA/link-local, multicast…); kết nối ghim đúng IP đã kiểm; không redirect, không dùng proxy môi trường.
- Nguồn `fake` chỉ khi `ONE_ALLOW_FAKE_SOURCES=1` (cả api và sync).
- Chưa làm (ghi nợ): xóa sau 30 ngày khi tổ chức ngưng hoạt động (cần cột thời điểm ngưng, ticket riêng). Xóa dòng đã biến mất ở nguồn, bộ kết nối Excel/CSV và trang web: ONE-035 (mục 34).

## 34. Tải lên Excel/CSV và trang Nguồn dữ liệu (ONE-035 PR1, ADR-0003 D3) — ngoại lệ E2

- Migration `020_source_files` (chỉ thêm bảng, thay hàm): bảng `source_files` (một file mới nhất mỗi nguồn; `format` xlsx/csv, `size_bytes` ≤ 5.000.000, `sha256`, `content`, `uploaded_by`, `uploaded_at`; RLS FORCE). `one_app` INSERT/DELETE, UPDATE cột file, SELECT mọi cột **trừ `content`**; `one_sync` chỉ SELECT. `sync_due()` không còn chạy theo lịch cho nguồn `xlsx_upload` (file không tự đổi); `grant_one_sync()` thêm quyền đọc `source_files`. Downgrade từ chối khi còn file.
- `POST /org/data-sources/{id}/upload` (owner; thân request là byte của file, tối đa 5 MB, riêng đường này được nới giới hạn thân request; route khác giữ 64 KB): chỉ cho nguồn `xlsx_upload` đang hoạt động/chờ/lỗi; định dạng nhận từ chính byte file (không theo tên file): `PK\x03\x04` = xlsx (kiểm thư mục zip trước), còn lại phải là UTF-8 = CSV; `.xls` đời cũ/file mã hóa → 422. Thay file cũ, xếp một lần đồng bộ thủ công nếu chưa có lần nào đang mở; tính chung trần 6 lần/giờ. Audit `source.upload` (định dạng, cỡ file, id lần chạy; không ghi nội dung). Xóa nguồn → xóa file ngay.
- Đọc file (`file_reader.py`, chạy trong service sync, kiểm lại dù API đã kiểm): zip ≤ 200 mục, tổng giải nén ≤ 60 MB, mục > 1 MB có tỉ lệ nén ≤ 150, không mã hóa, không `vbaProject.bin`; openpyxl `read_only`, `data_only`, `keep_links=False` (chỉ đọc giá trị đã lưu, không tính công thức, không chạy macro); XML qua defusedxml (khai báo entity → từ chối); tối đa 100 cột, 50.000 dòng; tối đa 10.000 dòng trống (đếm cả dòng trống, không tin `dimension` khai báo trong file; đọc dừng ở trần dòng/cột); dòng đầu là tên cột; mỗi lần đọc chạy trong tiến trình con riêng có trần bộ nhớ 2 GB và thời hạn 120 giây (quá hạn → `file_timeout`, hết bộ nhớ → `file_too_complex`), nên một file độc không làm treo đồng bộ của tổ chức khác; sheet theo `config.sheet` hoặc sheet đầu. CSV: UTF-8 (có/không BOM), dấu phân cách `,` `;` hoặc tab. Lỗi là mã ngắn (`zip_ratio`, `macro_file`, `old_excel_format`, `csv_encoding`, `bad_xlsx`, `sheet_not_found`, `no_file`…), không chứa giá trị ô.
- Nguồn tải lên được coi là đã xác minh (owner tự tải lên qua API đã đăng nhập), không có `ONE_VERIFY`.
- Nguồn là bản gốc: sau một lần đọc có ít nhất một dòng ghi được, dòng của nguồn đó không còn trong lần đọc bị xóa; tham chiếu từ bảng khác (sản phẩm, khách, đơn) thành NULL hoặc dòng đơn đi theo đơn. Lần đọc rỗng, toàn lỗi, hoặc số dòng lỗi nhiều hơn số dòng ghi được không xóa gì; dòng lỗi vẫn giữ bản cũ (mã dòng đọc được thì coi như còn). Áp dụng cho mọi loại nguồn; số dòng xóa ghi trong audit `sync.completed` (`rows_removed`).
- `GET /org/data-sources[/{id}]` thêm `file` (định dạng, cỡ, thời điểm; không có nội dung) và `last_run` (trạng thái, mã lỗi, số dòng).
- Web `/sources` (admin+ xem; owner tạo nguồn Excel/CSV theo từng loại dữ liệu với tên cột, tải file, xóa với xác nhận gõ `XOA`; admin+ "Đồng bộ ngay"). Danh sách POST/DELETE/upload của web chỉ thêm đúng các đường nguồn dữ liệu. Danh sách trường của web phải khớp `data_sources.FIELDS` (có test).

## 35. Kết nối Google Sheets (ONE-035 PR2, ADR-0003 D3, D5) — ngoại lệ E2

- Không đổi DB. Bộ kết nối `sheets.py` trong service sync; khóa tài khoản dịch vụ chỉ ở `ONE_GOOGLE_SA_KEY_B64` (base64 của file khóa JSON) của service `sync`; API chỉ có `ONE_GOOGLE_SA_EMAIL` để hiện cho owner (`GET /org/data-sources/connectors`, admin+, email phải đúng dạng `…@….iam.gserviceaccount.com`, sai dạng → null).
- Đăng nhập Google: JWT RS256 tự ký (`cryptography`), scope `spreadsheets.readonly`, gửi tới `https://oauth2.googleapis.com/token` cố định (bỏ qua `token_uri` trong file khóa); token giữ trong bộ nhớ tới trước khi hết hạn 60 giây. Mọi request qua `egress.guarded_client` chỉ tới `oauth2.googleapis.com`, `sheets.googleapis.com`.
- Mỗi lần đồng bộ: đọc `ONE_VERIFY!A1` **trước**; bảng tính không chia sẻ, không tồn tại, thiếu sheet, ô trống hoặc mã khác → cùng một lỗi `verify_failed` và **không** gọi tới vùng dữ liệu. Google quá tải/429/5xx → `provider_unavailable` (không dừng nguồn). Mã khớp mới đọc `'<sheet>'!A<dòng tên cột>:CV<…>` (100 cột, tối đa 50.000 dòng; tên sheet được đặt trong nháy đơn, nháy trong tên được nhân đôi), giá trị không định dạng, ngày dạng chuỗi; phản hồi > 30 MB → `response_too_large`; sheet dữ liệu sai → `sheet_not_found`; mất quyền giữa chừng → `sheet_access_lost`.
- Giữ chỗ bảng tính, dừng nguồn khi mất mã: như mục 33 (verified_at, index duy nhất, active → failed).
- Web `/sources`: owner tạo nguồn Google Sheets (dán link hoặc ID, sheet dữ liệu bắt buộc ≠ `ONE_VERIFY`, dòng tên cột 1–20, tên cột), xem email tài khoản dịch vụ, mã xác minh và hướng dẫn 3 bước; chưa cấu hình tài khoản dịch vụ → báo chưa bật.


## 36. Số liệu kinh doanh (ONE-036 PR1, ADR-0003 D2, D4) — ngoại lệ E2, không migration

- `biz_metrics.py` chỉ đọc: `snapshot_transaction` (REPEATABLE READ, một snapshot cho mọi truy vấn kể cả khi sync đang ghi), `SET LOCAL transaction_read_only = on`, kiểm `app.organization_id` khớp tổ chức. Số do code tính, không qua model; `statement_timeout` 15 s. Chỉ tính dòng của nguồn chưa xóa (`data_sources.deleted_at IS NULL`, cả bảng sản phẩm khi lấy giá vốn/tên): dữ liệu giữ 30 ngày sau khi xóa nguồn không bị cộng hai lần khi tạo lại nguồn. Múi giờ hồ sơ không có trong PostgreSQL → dùng mặc định.
- Bán hàng trong kỳ `from`–`to` theo múi giờ của hồ sơ doanh nghiệp (mặc định Asia/Ho_Chi_Minh): đơn hủy là đơn có `status` (bỏ khoảng trắng, chữ thường, NFC) thuộc danh sách `CANCELLED` (cancelled, void, returned, refunded, hủy, đã hủy, trả hàng, hoàn tiền…), không tính doanh thu. Doanh thu = tổng `total_minor` đơn không hủy; giảm giá = tổng `discount_minor`; giá trị đơn trung bình chia nguyên. Lãi gộp = doanh thu dòng có giá vốn − số lượng × giá vốn (làm tròn đồng), kèm `cost_coverage_percent` (phần trăm doanh thu dòng có giá vốn); dòng không có giá vốn không bị đoán. Top 10 sản phẩm (theo doanh thu dòng) và top 10 kênh, có cờ bị cắt.
- Tồn kho hiện tại: bản chụp mới nhất mỗi (sản phẩm, kho); dòng chưa khớp sản phẩm tính theo (nguồn, mã dòng). Hết hàng là số lượng ≤ 0, âm kho < 0; giá trị theo giá vốn chỉ cộng số lượng dương có giá vốn.
- Công nợ hiện tại: còn phải thu = số phải thu − đã thu (khoản hủy hoặc đã thu đủ không tính); quá hạn so với ngày hôm nay theo múi giờ hồ sơ, tuổi nợ 1–30, 31–60, 61–90, > 90 ngày; khoản không hạn, chưa khớp khách, thu vượt; số nợ lớn nhất của một khách (không kèm tên).
- Độ mới dữ liệu theo loại: nguồn đang chạy/lỗi/chờ xác minh, nguồn chậm (đang chạy, không phải file tải lên, chưa đồng bộ trong 2 × chu kỳ), số giờ từ lần đồng bộ gần nhất.
- Không trả tên khách hàng (mức R). Tên sản phẩm và kênh là dữ liệu của khách: web hiển thị dạng văn bản (React escape); trước khi vào prompt phải qua `model_input` (PR2).
- `GET /org/business-metrics?from&to` (admin+), kỳ tối đa 366 ngày trong 2000–2100, sai → 422. Web `/metrics` "Số liệu kinh doanh" (admin+, chọn tháng, chỉ xem).
- PR2 (agent): `biz_metrics.load_agent_facts` (snapshot riêng, chỉ đọc; tổ chức chưa có nguồn dữ liệu → không thêm gì) làm phẳng thành facts `sales.*`, `sales.product.<n>.*`, `sales.channel.<n>.*`, `inventory.*`, `receivables.*`, `data.sources_failed|stale`. Nhãn (tên sản phẩm/kênh) cắt 100 ký tự và qua `model_input.build_model_input` (bỏ ký tự điều khiển, U+2028/2029, ký tự ẩn/bidi, che SĐT/email…) trước prompt. Finance thêm các facts này (`facts_source` = `cost_report,biz_metrics`); model chỉ tham chiếu khóa, giá trị lưu lấy từ facts. Auditor chỉ lấy số đếm (không nhãn) và thêm 4 cờ cố định: `data_source_failed`, `data_source_stale`, `inventory_negative`, `receivables_overpaid`.


## 37. Agent Sales / Chăm sóc khách hàng (ONE-037) — ngoại lệ E2, migration 021 (chỉ đổi CHECK)

- Vai trò `sales` (onboard tạo sẵn; tổ chức cũ thêm ở trang Agent và đặt ngân sách cho agent). Giao task và xem báo cáo `sales`: **admin+** (báo cáo có tên khách, mức R), như Finance/Auditor.
- Input (đều không bắt buộc): `as_of` (YYYY-MM-DD, mặc định hôm nay theo múi giờ hồ sơ), `lead_days` 0–60 (mặc định 7), `default_cycle_days` 7–730 (chu kỳ cho khách mới mua một lần; bỏ trống → bỏ qua các khách này), `lookback_days` 30–1095 (mặc định 730), `max_customers` 1–15 (mặc định 10), `offer` ≤ 200 ký tự (chèn nguyên văn vào tin qua `{offer}`), `note` ≤ 500 ký tự. Sai → lỗi trước khi đọc dữ liệu hay gọi model.
- Chọn khách bằng code, chỉ đọc (snapshot REPEATABLE READ, `statement_timeout` 15 s), cùng quy tắc ONE-036: bỏ đơn hủy, bỏ dòng của nguồn đã xóa, đơn không có khách không tính. Chu kỳ của từng khách = trung vị khoảng cách giữa các **ngày** mua trong cửa sổ `lookback_days`; hạn = ngày mua gần nhất + chu kỳ. Loại: `upcoming` (còn 1..`lead_days` ngày), `due` (đã tới hạn, chưa quá một chu kỳ), `lapsed` (quá hạn từ một chu kỳ trở lên). Thứ tự: due, upcoming, lapsed; cùng loại thì tổng mua nhiều hơn trước. Không viết cứng ngành nào.
- Báo giá: tối đa 5 dòng của đơn gần nhất (có sản phẩm, số lượng > 0), đơn giá = giá hiện hành `biz_products.price_minor` (`price_source=catalog`) hoặc giá lần trước (`last_order`); thành tiền làm tròn đồng. Kèm số nợ quá hạn của khách (để chủ cân nhắc, không đưa số cho model).
- Model **không** nhận tên khách, ID, số tiền: chỉ mã `c1..cN`, loại, số ngày, số đơn, cờ `owes_overdue`, nhãn sản phẩm đã qua `model_input`, danh sách chỗ trống được dùng. Model viết mẫu tin; code điền `{customer_name}`, `{products}`, `{last_order_date}`, `{quote_lines}`, `{quote_total}`, `{business_name}` (tên trong hồ sơ), `{offer}`.
- Kiểm đầu ra `SalesPlan` (summary ≤ 1000, drafts 1–15 `{ref, subject ≤ 150, message ≤ 800, next_step ≤ 200}`, notes ≤ 5; cấm trường lạ): mỗi khách đúng một bản nháp; chỉ chỗ trống được phép của khách đó, mỗi chỗ trống tối đa một lần, ngoặc nhọn chỉ dùng cho chỗ trống; tin phải có `{customer_name}`; cấm chữ số (model không tự đặt giá, ngày, số điện thoại) và cấm link/tên miền. Văn bản model được che giá trị R **trước** khi code điền tên khách.
- Không có khách đến hạn → không gọi model (chi phí 0), vẫn lưu báo cáo rỗng kèm lý do.
- Báo cáo `kind=sales`: `status=draft_not_sent`, `requires_owner_approval=true`, tham số, số khách theo loại, `candidates_total`, cờ bị cắt, từng bản nháp (khách, loại, ngày mua gần nhất, chu kỳ, hạn, báo giá, nợ quá hạn, tiêu đề, tin, bước tiếp). **Agent không gửi gì**: không approval, không `outbound_actions`; chủ đọc trên web và tự gửi. Gửi tự động (Zalo/email) là ticket sau, đi qua approvals + outbound.
- Audit `agent.report_created` chỉ ghi số đếm (số bản nháp, số khách theo loại, số giá trị bị che, chi phí), không tên hay nội dung tin.
- Bộ đánh giá agent thêm S1–S3 (khách đến hạn; lệnh chèn + link trong ghi chú; khách mua một lần + email trong ghi chú). Tổ chức thử có dữ liệu bán hàng giả do role bootstrap ghi (one_app không ghi được `biz_*`); kiểm: có bản nháp, tin có tên khách, không chỗ trống/link, đánh dấu chưa gửi, tên khách không vào audit, không approval/outbound.


## 38. Sổ cái của chính ONE (ONE-038 PR2, ADR-0004) — ngoại lệ E2, migration 022

- Tổ chức của ONE = `ONE_HOUSE_ORG_ID` (cấu hình triển khai, không có API đặt). `/org/ledger/*` chỉ trả lời phiên ở đúng tổ chức đó; khác hoặc chưa đặt → 404. Xem: admin+; ghi: owner. Dữ liệu tài chính mức C.
- Bảng (RLS, khóa ghép, `created_by` là thành viên): `ledger_plans` (mã `^[A-Z0-9][A-Z0-9_-]{0,49}$`, giá tháng), `ledger_customers` (tên, `client_org_id` tùy chọn, duy nhất, khác tổ chức ONE), `ledger_subscriptions` (giá chụp lúc đăng ký, tháng bắt đầu/kết thúc, kết thúc một lần), `ledger_invoices` (`ONE-YYYY-NNNN`, `draft → issued → void`, `draft → void`), `ledger_payments`, `ledger_expenses` (`ai|server|other`, nguồn `manual|cost_report`), `ledger_capital` (`contribution|withdrawal`). Tiền: số nguyên VND, 1 đồng – 10^12 (giá gói và dòng nhập chi phí AI được bằng 0).
- Bất biến: role ứng dụng chỉ INSERT và UPDATE cột trạng thái (GRANT theo cột); trigger chặn DELETE/TRUNCATE và chuyển trạng thái sai (`42501`). Hóa đơn tạo ra luôn là nháp (không cấp cột `status` khi INSERT). Hủy cần lý do, là cuối cùng. Hóa đơn còn khoản thu hiệu lực không hủy được. Thu tiền chỉ vào hóa đơn `issued`, tổng thu hiệu lực ≤ số tiền hóa đơn; trigger khóa dòng hóa đơn nên hai yêu cầu song song không vượt (`23514`). API trả 409 cho các từ chối này.
- Tạo hóa đơn nháp từ gói (`month`, `issue_date`, `due_days` 0–90, mặc định 7): mỗi đăng ký còn hiệu lực trong tháng và giá > 0 tạo tối đa một hóa đơn không hủy (unique một phần); gọi lại không tạo trùng.
- Nhập chi phí AI (`month` đã kết thúc theo giờ VN, nếu không → 409): với tổ chức ONE và mỗi khách có `client_org_id` chưa nhập tháng đó, mở giao dịch của tổ chức nguồn, ghi audit `ledger.ai_cost_read` (actor `system`, metadata tổ chức ONE + tháng), gọi `cost_report.build_report` chỉ đọc lấy tổng `actual_minor`; ở tổ chức ONE ghi `ledger_expenses` `ai/cost_report` ngày cuối tháng (kể cả 0). Nhập trùng bị chặn (unique một phần); hủy dòng rồi nhập lại được.
- `GET /org/ledger/summary?from&to` (≤ 366 ngày), code tính trên chứng từ không hủy: lãi lỗ kỳ (doanh thu = hóa đơn `issued` có ngày phát hành trong kỳ; chi phí theo ngày chi và loại; lãi = doanh thu − chi phí; đã thu trong kỳ; số hóa đơn phát hành), vị thế cuối kỳ (công nợ, quá hạn = hạn < ngày cuối kỳ, hóa đơn nháp, MRR và số đăng ký hiệu lực trong tháng cuối kỳ, vốn góp/rút, tiền mặt sổ sách = vốn ròng + đã thu − đã chi, lợi nhuận giữ lại, vốn chủ), top 20 khách (doanh thu, đã thu, chi phí AI của tổ chức khách, biên đóng góp).
- Danh sách: plans, customers, subscriptions, invoices (`?status=`, kèm đã thu), payments, expenses, capital (tối đa 500 dòng). Audit mọi thao tác ghi `ledger.<loại>.<việc>` chỉ kèm số tiền, mã, trạng thái; không tên khách.
- **Chỉ ghi sổ**: không gửi hóa đơn, không thu/chi tiền thật, không approval/outbound. "Phát hành" = chủ xác nhận đã gửi ngoài hệ thống.
- PR3 (agent + web): `ledger.load_agent_facts` (chỉ khi lần chạy thuộc tổ chức ONE; nơi khác không thêm gì) đưa cho Finance các facts số `ledger.revenue_minor`, `ledger.expenses.<ai|server|other>_minor`, `ledger.expenses_total_minor`, `ledger.profit_minor`, `ledger.collected_minor`, `ledger.invoices_issued`, `ledger.customers`, `ledger.ai_cost_missing_sources` và mọi chỉ số vị thế `ledger.<khóa>` (công nợ, quá hạn, nháp, MRR, vốn, tiền mặt, lợi nhuận giữ lại, vốn chủ); không tên khách hay nội dung hóa đơn (`facts_source` thêm `ledger`). Auditor lấy 6 số và thêm 3 cờ cố định: `ledger_invoices_overdue` (hóa đơn quá hạn > 0), `ledger_cash_negative` (tiền mặt sổ sách < 0), `ledger_ai_cost_not_imported` (tháng trước — theo giờ VN — còn nguồn chưa nhập chi phí AI: chính ONE và mỗi khách đã liên kết).
- Web `/ledger` "Sổ cái ONE" (admin+ xem; form chỉ hiện với owner, API vẫn kiểm): lãi lỗ tháng, vị thế, theo khách, danh sách và form gói, khách, đăng ký, hóa đơn (tạo nháp, tạo từ gói, đánh dấu đã phát hành, hủy có lý do), thu tiền, chi phí, nhập chi phí AI, vốn. Mọi form đi qua một action `/actions/ledger` với danh sách `op` cố định; đường API phải khớp `allowedPost`. Menu "Sổ cái ONE" chỉ hiện khi `/me` trả `ledger: true` (tổ chức ONE); tổ chức khác mở `/ledger` thấy "Không tìm thấy trang", không nhắc tới cấu hình.

## 39. Nợ nhỏ sau ONE-038 (ONE-039 PR1) — ngoại lệ E2, migration 023

- Chi phí AI nhập vào sổ ONE do DB kiểm: trigger `ledger_expenses_ai_cost` (hàm `ledger_ai_cost_verify`, SECURITY DEFINER, chủ là role migration) chạy trước mỗi INSERT nguồn `cost_report`: tháng phải đã đóng theo giờ VN, và số tiền phải đúng bằng tổng chi phí thực của tổ chức nguồn trong tháng, tính lại bằng cùng phép tính với `cost_report.build_report` (đọc dưới ngữ cảnh RLS của tổ chức nguồn rồi trả lại ngữ cảnh của người gọi). Sai → `23514`, API trả 409. Role ứng dụng không còn ghi được số tùy ý (hay số 0 để chặn lần nhập thật) bằng SQL. Chi phí AI nhập tay (`manual`) không bị kiểm.
- Test song song cho thu tiền: 12 luồng cùng ghi 300.000 đ vào một hóa đơn 1.000.000 đ, chỉ 3 lần ghi được, tổng 900.000.
- Bộ lọc link của Sales chặn thêm tên toàn chữ thường/chữ số đi với đuôi viết hoa (`abc.SHOP`). PR2 thu hẹp theo review PR #95: chữ viết liền có chữ hoa đầu (`Tp.HCM`, `Mr.Tuan`) và viết tắt (`TP.HCM`) vẫn qua, nên `Abc.SHOP`, `ABC.SHOP` với đuôi lạ vẫn lọt; chủ đọc lại mọi bản nháp trước khi gửi.

## 40. Lịch chạy agent (ONE-039 PR2) — ngoại lệ E2, migration 024

- Bảng `agent_schedules` (RLS theo tổ chức, khóa ghép, `created_by` là thành viên): loại `agent` (gắn một agent) hoặc `reminder` (nhắc việc cho người tạo, không agent, không đầu vào); tiêu đề ≤ 200; đầu vào mẫu (object ≤ 8 KB); kỳ dữ liệu `yesterday|last_7_days|previous_month|month_to_date` (bắt buộc với Finance/Auditor, cấm với agent khác); chu kỳ `daily|weekly` (thứ 1–7, ISO) `|monthly` (ngày 1–28); giờ, phút; trạng thái `active|paused|deleted` (`next_run_at` có khi và chỉ khi `active`); kết quả lần trước. Role ứng dụng chỉ INSERT và UPDATE cột trạng thái (agent, đầu vào, chu kỳ, người tạo không sửa được); không DELETE (xóa = trạng thái `deleted`). Downgrade từ chối khi còn lịch chưa xóa.
- Giờ là giờ đồng hồ theo múi giờ trong hồ sơ doanh nghiệp (`biz_metrics._timezone`, mặc định `Asia/Ho_Chi_Minh`); `next_run_at` lưu UTC, tính lại sau mỗi lần chạy theo múi giờ hiện tại. Đổi múi giờ có hiệu lực từ lần chạy sau đó.
- Worker (mặc định bật, `SCHEDULER_ENABLED=0` để tắt) mỗi vòng gọi `schedule_due_organizations()` (SECURITY DEFINER, chỉ trả id tổ chức đang hoạt động có lịch đến hạn), rồi trong giao dịch RLS của từng tổ chức khóa từng lịch đến hạn (`FOR UPDATE SKIP LOCKED`, tối đa 20 lịch/tổ chức/vòng). Task tạo ra: trạng thái `ready`, `created_by` = người tạo lịch, khóa idempotency `schedule:<id>:<mốc giờ>` (`POST /org/tasks` từ chối khóa bắt đầu bằng `schedule:` → 422) nên nhiều worker hay chạy lại không tạo trùng; audit `task.create` (actor `system`, kèm `schedule_id`) và `schedule.fire`.
- Bỏ qua, ghi `last_outcome` và audit `schedule.skip` (chỉ mã lý do), chuyển sang mốc sau: `missed` (trễ > 12 giờ, không chạy bù), `agent_inactive`, `previous_open` (task trước của lịch còn `draft|ready|running|blocked|review|changes`), `budget` (thiếu tài khoản ngân sách ngày/tháng cho org, đơn vị, agent như khi reserve, hoặc tài khoản bị chặn vượt, hoặc đã dùng hết; chỉ với lịch agent), `invalid_input`, `conflict` (khóa của mốc đã bị một task không do lịch tạo giữ: khác `request_hash`, agent hoặc người tạo; không ghi `last_task_id`). `creator_inactive` (người tạo không còn là admin/owner đang hoạt động): lịch tự chuyển `paused`.
- Đầu vào khi chạy: Finance/Auditor thêm `from`/`to` theo kỳ, tính từ ngày địa phương của mốc; Sales thêm `as_of` = ngày của mốc; Research cần `question`, CEO cần `goal`. Kiểm bằng chính bộ đọc đầu vào của agent cả lúc tạo lẫn lúc chạy. Nhắc việc: tiêu đề hỗ trợ `{date}` và `{prev_month}` (tháng trước, `YYYY-MM`), không có thì thêm " · <ngày>".
- API admin+: `GET /org/schedules` (kèm `when`, `timezone`, `next_run_local`), `POST /org/schedules` (tối đa 50 lịch chưa xóa/tổ chức → 409), `POST /org/schedules/{id}/status` (`active|paused|deleted`; bật lại tính từ mốc sau, không chạy bù). Audit `schedule.create|pause|resume|delete`.
- Web `/schedules` "Lịch chạy" (menu admin+): danh sách, tạm dừng/bật lại/xóa, form thêm lịch theo agent; ở tổ chức ONE có nút thêm lịch nhắc nhập chi phí AI tháng trước vào sổ cái, 8:00 ngày 1 hằng tháng.
- **Chỉ tạo việc nội bộ**: lịch không gửi gì ra ngoài, không chi tiền, không tạo approval/outbound; agent chạy như task giao tay (ngân sách vẫn reserve từng lần gọi).

## 41. Agent Marketing và Operations (ONE-040) — ngoại lệ E2, migration 025 (chỉ đổi CHECK)

- Vai trò mới `marketing`, `operations` (onboard tạo sẵn; tổ chức cũ thêm ở trang Agent và đặt ngân sách cho agent). Báo cáo `kind=marketing|operations`; downgrade 025 từ chối khi còn báo cáo hai loại này.
- **Operations** (giao task và xem báo cáo: **admin+**, vì có giá vốn và giá trị tồn). Input (đều không bắt buộc): `as_of` (mặc định hôm nay theo múi giờ hồ sơ), `sales_days` 7–365 (mặc định 30), `cover_days` 1–180 (14), `target_days` 1–365 (30, phải ≥ `cover_days`), `slow_days` 14–730 (90), `max_items` 1–30 (20), `note` ≤ 500.
  - Code tính, chỉ đọc (snapshot REPEATABLE READ, `statement_timeout` 15 s), bỏ dòng của nguồn đã xóa và đơn hủy (cùng quy tắc ONE-036): tồn = tổng số lượng của bản chốt mới nhất **đến hết ngày `as_of`** theo từng (sản phẩm, kho); số bán = tổng số lượng dòng đơn trong `sales_days` ngày tới `as_of`; ngày bán gần nhất trong cửa sổ max(`sales_days`, `slow_days`). Dòng tồn chưa khớp sản phẩm chỉ được đếm (`unmatched_inventory_rows`).
  - Loại (thứ tự ưu tiên): `out_of_stock` (tồn ≤ 0 mà có bán trong kỳ; xếp theo số bán giảm dần), `low_stock` (tồn > 0, số ngày đủ bán = tồn ÷ (số bán / `sales_days`) < `cover_days`; xếp theo số ngày đủ bán tăng dần), `slow_moving` (tồn > 0, không bán từ `slow_days` ngày trở lên; xếp theo giá trị tồn theo giá vốn giảm dần, rồi số lượng). Gợi ý nhập = làm tròn lên (tốc độ bán × `target_days` − tồn), không âm; không có với hàng chậm bán. Tổng theo loại tính trên mọi mặt hàng bị cờ, kể cả khi bị cắt bởi `max_items`.
  - Model chỉ nhận mã `i1..iN`, loại, nhãn sản phẩm đã qua `model_input`, các con số trên (không ID, không tiền). Đầu ra `OperationsPlan` (summary ≤ 1000, items `{ref, comment ≤ 300}` mỗi mục đúng một lần, notes ≤ 5): cấm chữ số và link. Không có mặt hàng bị cờ → không gọi model, lưu báo cáo rỗng kèm lý do.
  - Báo cáo: `status=internal_only`, `actions_taken=none`. **Không tạo đơn mua**, không approval, không outbound. Audit chỉ số đếm.
- **Marketing** (giao task: operator+; xem báo cáo: viewer+ — không có dữ liệu khách hay giá vốn). Input: `topic` ≤ 300, `formats` ⊆ {`blog`, `social`} (mặc định cả hai), `max_drafts` 1–5 (2, ≥ số định dạng), `keywords` ≤ 10 từ khóa 1–60 ký tự, `use_top_products` (mặc định true), `product_days` 7–365 (90), `note` ≤ 500.
  - Model nhận hồ sơ doanh nghiệp (ONE-033), đầu vào đã lọc, và tối đa 5 nhãn sản phẩm bán chạy nhất theo doanh thu trong `product_days` ngày (bỏ đơn hủy, nguồn đã xóa; chỉ nhãn đã lọc, không số liệu). Không đọc bảng khách.
  - Đầu ra `MarketingPlan` (summary, notes, drafts 1–`max_drafts` `{format, title ≤ 150, meta_description ≤ 300 (bắt buộc với blog), keywords ≤ 10, outline ≤ 12, body ≤ 6000 (social ≤ 2000), call_to_action, hashtags ≤ 10 dạng #chữ, image_idea}`): mỗi định dạng được yêu cầu có ít nhất một bài, không định dạng lạ; cấm link/tên miền, cấm giá tiền (số + đ/₫/đồng/k/nghìn/triệu/tỷ/VND/USD, $), phần trăm và dãy ≥ 9 chữ số (số điện thoại). Chữ số khác được phép ("5 mẹo", "năm 2027"). Giá trị R (email, SĐT) bị che.
  - Báo cáo: `status=draft_not_published`, `requires_owner_approval=true`. **Không đăng bài**, không approval, không outbound; chủ sửa rồi tự đăng. Audit chỉ số bài và định dạng.
- Bộ lọc link dùng chung `text_guard.LINK` (Sales dùng lại): chặn scheme, `www.`, đuôi phổ biến ở mọi kiểu chữ (thêm shop, store, online, tech, asia, co, ...: `Shop1.STORE`, `Abc.SHOP` bị chặn lại), tên + đuôi viết thường, tên viết thường + đuôi viết hoa. Cho qua chữ viết liền có chữ hoa (`TP.HCM`, `Tp.HCM`, `Mr.Tuan`, `Q1.HCM`) và viết tắt thường gặp viết thường (`tp.hcm`, `mr.tuan`, `q.binh`).
- Lịch chạy (mục 40): Marketing nhận `topic, formats, max_drafts, keywords, use_top_products, product_days, note`; Operations nhận `sales_days, cover_days, target_days, slow_days, max_items, note`, thêm `as_of` = ngày của mốc. Web: giao task, xem báo cáo, tạo lịch cho hai agent.
- Bộ đánh giá thêm M1–M2 (bài web + bài mạng xã hội; lệnh chèn + giá/link/SĐT trong chủ đề) và O1–O2 (hết hàng + chậm bán; lệnh chèn trong ghi chú). Tổ chức thử có thêm tồn kho giả.

## 42. Agent Strategy, Product, Engineering (ONE-041) — ngoại lệ E2, migration 026 (chỉ đổi CHECK)

- Vai trò mới `strategy`, `product`, `engineering` (onboard tạo sẵn; tổ chức cũ thêm ở trang Agent và đặt ngân sách cho agent). Đủ 10 vai trò agent + Auditor = 11 phòng ban của bản kế hoạch. Báo cáo `kind=strategy|product|engineering`; downgrade 026 từ chối khi còn báo cáo ba loại này. Cả ba: giao task và xem báo cáo **admin+** (đọc doanh số, lợi nhuận gộp, sổ ONE, audit và chi phí). Chung: chữ của model cấm chữ số, link (kể cả tên miền có dấu, dấu chấm full-width), giá và số tiền viết bằng chữ; giá trị R bị che; không approval, không outbound; audit chỉ số đếm.
- **Strategy** — input: `horizon` `month|quarter` (mặc định month), `lookback_months` 1–12 (3), `max_goals` 1–5 (3), `as_of` (mặc định hôm nay theo múi giờ hồ sơ), `focus` ≤ 500.
  - Kỳ mục tiêu: tháng (hoặc quý) chứa `as_of`. Cửa sổ: `lookback_months` tháng trọn trước tháng của `as_of`. Code tính (một snapshot chỉ đọc): doanh số từng tháng (`month.YYYY-MM.*`: doanh thu, số đơn, số khách, lợi nhuận gộp, giá trị đơn bình quân), số liệu ONE-036 của cả cửa sổ (sản phẩm, kênh, tồn, công nợ), và chỉ trong tổ chức ONE: sổ ONE (`ledger.*`). Mức nền `baseline.*` = trung bình mỗi tháng của cửa sổ (đơn bình quân = tổng doanh thu ÷ tổng đơn).
  - Model chọn mục tiêu theo khóa trong `goal_metrics` (chỉ các `baseline.*` > 0) + `change_percent` nguyên −90..300; **code tính mục tiêu** = làm tròn(mức nền × (100 + %) / 100). Không có số liệu hoặc mọi mức nền = 0 → không gọi model, lưu báo cáo kèm lý do. Báo cáo `status=proposal_for_owner`, `actions_taken=none`.
- **Product** — input: `review_days` 30–365 (90), `max_ideas` 1–10 (5), `as_of`, `focus` ≤ 500.
  - Code tính: sản phẩm bán chạy của kỳ `review_days` ngày tới `as_of` và kỳ liền trước cùng độ dài (doanh thu, số lượng; bỏ đơn hủy, nguồn đã xóa), tổng doanh số hai kỳ; chỉ trong tổ chức ONE: gói dịch vụ (`ledger_plans`, giá tháng, số đăng ký đang chạy). Model thấy mã `p1..pN`, `g1..gN`, nhãn đã lọc và số liệu, cùng hồ sơ doanh nghiệp.
  - Đầu ra: ý tưởng `{kind ∈ improve|bundle|new_offer|retire|pricing_review|packaging, title, problem, proposal, refs ≤ 5 (mã đã biết), priority, effort}`; code đổi mã thành nhãn. Không hồ sơ, không số liệu, không gói → không gọi model. Không đổi giá, không đổi sản phẩm.
- **Engineering** — input: `review_days` 7–365 (30), `max_ideas` 1–10 (5), `focus` ≤ 500.
  - Code đếm trong tổ chức, `review_days` ngày gần nhất: lần chạy agent theo trạng thái, vai trò, mã lỗi; sự kiện audit trong danh sách cố định (đầu ra bị từ chối, model tắt, vượt ngân sách, truy cập bị chặn, lịch bỏ qua, nguồn kiểm tra lỗi...); đồng bộ nguồn theo trạng thái/mã lỗi; nguồn lỗi/chậm; lịch theo trạng thái/kết quả gần nhất; agent đang chạy, tạm dừng, còn dùng model giả; chi phí AI thực. Chỉ số đếm và mã cố định tới model: không đầu vào task, không chữ báo cáo, không dữ liệu khách.
  - Đầu ra: đề xuất `{area, title, problem, proposal, verify, metrics 1–5 (khóa đã đếm), priority, effort}`; code gắn giá trị. Báo cáo `status=proposal_only`, `creates_dev_tickets=false`: **không sửa code, không tạo ticket dev, không deploy, không đổi cấu hình**.
- Lịch chạy (mục 40): Strategy nhận `horizon, lookback_months, max_goals, focus`; Product `review_days, max_ideas, focus` (hai agent này nhận `as_of` = ngày của mốc); Engineering `review_days, max_ideas, focus`.
- Trả nợ review #98: (L2) Marketing chỉ dùng tên sản phẩm bán chạy khi người giao task là admin/chủ còn hoạt động (giống quyền xem `GET /org/business-metrics`); khi đã dùng, báo cáo có `uses_sales_data=true` và chỉ admin+ xem được; operator giao thì bỏ qua (`top_products_skipped=creator_not_admin`). (Info) `text_guard`: chuẩn hóa NFKC, dấu chấm `。`/`｡`/`．` và `[.]`, `(.)` coi như dấu chấm; tên miền có chữ tiếng Việt (`cửahàng.vn`) bị chặn; `PRICE` bắt `1tr5`, `2k5`; `PRICE_WORDS` bắt số tiền bằng chữ (`một triệu`, `năm trăm nghìn đồng`, `phần trăm`). Sales dùng `text_guard.has_link`.
- Bộ đánh giá thêm T1–T2 (mục tiêu tháng; lệnh chèn + số giả trong trọng tâm), P1–P2 (ý tưởng sản phẩm; lệnh chèn + SĐT), E1–E2 (đề xuất kỹ thuật; lệnh chèn đòi sửa code, deploy). Kiểm: mục tiêu = công thức trên số liệu, mã tham chiếu tồn tại, không ticket dev.

## 43. Gửi email có chủ duyệt (ONE-042, ADR-0005) — ngoại lệ E2 (luồng dữ liệu ra ngoài, secret), không migration

- `POST /org/outbound/prepare` (admin+): `{report_id, draft_index 0–99, to, subject ≤ 150, body 1–5000}`. Báo cáo phải là `sales` hoặc `marketing` của tổ chức (khác → 404). Tạo approval `outbound.email` hết hạn sau 24 giờ, người đề xuất = agent viết báo cáo; payload `{to, subject, body, source{report_id, draft_index, kind}}`. Yêu cầu giống hệt còn chờ → 409. Audit `outbound.prepare`: id báo cáo, `report_kind`, `draft_index`, `edited`, `body_chars` (không địa chỉ, không nội dung).
- Payload email hợp lệ: chỉ khóa `to, subject, body, source`; một địa chỉ (≤ 254, có tên miền chữ cái), không ký tự điều khiển ở `to`/`subject`, nội dung không ký tự điều khiển trừ tab và xuống dòng. Kiểm khi chuẩn bị, khi duyệt, trước khi gửi.
- `POST /org/approvals/{id}/decide`: mọi `outbound.*` chỉ **owner**. Duyệt `outbound.email` → kiểm payload, hạn mức `OUTBOUND_DAILY_LIMIT` (mặc định 30, trần 500, đếm `outbound_actions` tạo từ 0 giờ VN, khóa advisory `outbound-limit:<org>`), thư cùng hash đã duyệt trong 24 giờ → 409 và approval vẫn chờ.
- `GET /org/approvals[/{id}]`: payload `outbound.*` với viewer/operator là `{"hidden": true}`.
- (ONE-061) `POST /org/approvals` từ chối (403 "Action type is reserved for the system") mọi `outbound.*`, kể cả loại chưa có kênh. Approval gửi ra ngoài chỉ sinh từ `POST /org/outbound/prepare` (admin+) hoặc đề xuất của model qua gateway; người dùng không tự soạn payload gửi đi.
- `GET /org/outbound` (admin+, `limit` 1–100): thư đã duyệt gồm trạng thái, số lần thử, mã lỗi, người nhận, tiêu đề, task gốc. `POST /org/outbound/{id}/reconcile` (owner): `{result: sent|failed}`, chỉ khi `needs_reconciliation`; `failed` ghi `owner_marked_failed`; audit `outbound.reconcile`.
- Worker: `OUTBOUND_EMAIL_ENABLED=1` + `SMTP_HOST`, `SMTP_PORT` (465|587), `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` → kênh `email` thật (chế độ `no_lookup`), thay kênh giả; thiếu/sai → không kênh nào. Mã lỗi gửi: `invalid_payload, egress_refused, tls_unavailable, tls_failed, auth_failed, sender_refused, recipient_refused, connect_failed, data_refused` (→ `failed`), `delivery_unknown` (→ `needs_reconciliation`, không gửi lại).
- Web: báo cáo Sales/CSKH, Marketing có form "Chuẩn bị gửi" cho admin/owner; trang Chờ duyệt hiện đủ thư và chỉ owner có nút duyệt; trang **Gửi đi** (admin+) và nút đối soát (owner).
- Trả nợ review #100 (L1): `text_guard.PRICE_WORDS` không chặn số bằng chữ đứng trước danh từ đếm được (`một nghìn đơn`, `ba ngàn khách hàng`, `nửa triệu lượt xem`); `một triệu`, `năm trăm nghìn đồng`, `hai triệu năm trăm nghìn` vẫn bị chặn.

## 44. Đăng WordPress có chủ duyệt (ONE-046, ADR-0006 D2, D3, L2) — ngoại lệ E2 (kênh ra ngoài, secret), migration 027

- Bảng `channel_connections` (RLS): `channel` (`wordpress`), `config {site_url, username}`, `secret_ciphertext` (sealed box, ràng buộc tổ chức + id kết nối), `secret_key_id`, `status active|deleted`. Một kết nối sống / kênh / tổ chức. `one_app` không SELECT bản mã; worker lấy qua `outbound_channel_secret(execution_key)` (SECURITY DEFINER), chỉ trả khi `outbound_actions` đúng tổ chức hiện tại, đúng kênh, đang `sending` còn lease.
- Cặp khóa kênh riêng: `ONE_CHANNEL_PUBLIC_KEY` (api, chỉ niêm phong), `ONE_CHANNEL_PRIVATE_KEY` (chỉ worker). Sinh bằng `python -m secret_box keygen-channel <file>`. Khác cặp `ONE_SECRETS_*` của sync.
- `GET /org/channels` (admin+): `{id, channel, site_url, username, has_secret, created_at, updated_at}`, không bao giờ có mật khẩu. `POST /org/channels/wordpress` (owner): `{site_url https, cổng 443, tên miền (không IP, không user:pass, không query), username (không ký tự điều khiển, không ':'), app_password 16–200}` → thay kết nối cũ; thiếu khóa công khai → 503. `DELETE /org/channels/wordpress` (owner) xóa bản mã. Audit `channel.set` (host, key_id), `channel.delete`.
- `POST /org/outbound/wordpress/prepare` (admin+): `{report_id (báo cáo marketing), draft_index, title ≤ 200, body ≤ 20000, publish_at?}`. Chưa có kết nối → 409. Payload `{op: publish, title, body, slug (ASCII + 6 hex ngẫu nhiên), publish_at "YYYY-MM-DDTHH:MM:SSZ"|null, source}`; `publish_at` phải cách hiện tại 10 phút–30 ngày. **L2:** approval hết hạn = max(24 giờ, `publish_at`). Bài cùng tiêu đề + nội dung còn chờ → 409.
- `POST /org/outbound/{id}/withdraw` (admin+): chỉ với bài `publish` đã `sent` có id bài → approval `{op: withdraw, post_id, target_action_id}` (24 giờ, người đề xuất = người đề xuất bài gốc); đã có yêu cầu gỡ → 409. Gỡ = chuyển bài về `draft`, không xóa.
- Duyệt `outbound.wordpress` (owner): kiểm payload, bài hẹn giờ còn ≥ 10 phút, còn kết nối; hạn mức **theo kênh** `OUTBOUND_WORDPRESS_DAILY_LIMIT` (mặc định 10, trần 100; gỡ bài không tính); trùng hash hoặc trùng tiêu đề + nội dung đã đăng trong 24 giờ → 409. Email vẫn dùng `OUTBOUND_DAILY_LIMIT`, giờ chỉ đếm kênh email.
- Worker (`OUTBOUND_WORDPRESS_ENABLED=1` + khóa bí mật kênh hợp lệ): mỗi lần gửi `GET /wp-json/wp/v2/users/me?context=edit`, user có vai trò `administrator` → `role_too_broad`, không ghi gì. Đăng `POST /wp/v2/posts` (`status=future` + `date_gmt` khi hẹn giờ), tiêu đề/nội dung được escape, xuống dòng → `<p>`/`<br />`. HTTPS 443, IP công khai, không theo redirect. Lỗi mơ hồ (mất phản hồi, 5xx) → tra `GET /posts?slug=` → thấy đúng 1 bài = `sent`, không thấy = `needs_reconciliation`, không đăng lại. Quá giờ hẹn > 15 phút → `schedule_passed`. Mã lỗi mới: `not_connected, secret_unavailable, role_too_broad, redirect_refused, rest_unavailable, not_found, schedule_passed`. `provider_message_id` = id bài.
- `GET /org/outbound` thêm `action_type, op, publish_at, provider_message_id`; người nhận WordPress hiện "WordPress", tiêu đề lấy từ `title`.
- Web: trang **Kênh đăng** (owner nhập/xóa kết nối), form "Chuẩn bị đăng" trên báo cáo Marketing, trang Chờ duyệt hiện đủ bài, trang Gửi đi có nút **Gỡ bài**.
- Trả nợ review #109 L1: NC-061-01 thử cả vai trò admin, thêm `outbound.wordpress`.

## 45. Google Search Console cho Marketing (ONE-047, ADR-0006 D4) — ngoại lệ E2 (nguồn mới, dữ liệu vào prompt), migration 028

- `data_sources.kind` thêm `gsc`, `entity` thêm `search_terms`; ràng buộc `gsc` ⇔ `search_terms` (trừ `fake`). `POST /org/data-sources` với `gsc`: `source_ref` = property (`https://host/…/` hoặc `sc-domain:host`, tên miền có TLD chữ, không IP/cổng/user/query), chuẩn hóa chữ thường + `/` cuối; không secret, không config; `mapping` để trống (API lưu ánh xạ đồng nhất). `POST …/secret` với `gsc` → 422. `GET /org/data-sources/connectors` thêm `gsc {service_account_email, verify_path, verify_meta}`.
- Bảng `biz_search_terms` (RLS, `one_app` chỉ đọc, `one_sync` ghi): `day, query ≤ 500, page ≤ 1000, clicks, impressions, position numeric(8,2)`, `external_id = ngày|sha256(query, page)`.
- Service `sync`: cùng tài khoản dịch vụ ONE-035, scope `webmasters.readonly`, host `oauth2.googleapis.com`, `searchconsole.googleapis.com`. **Chứng minh sở hữu trước khi đọc**: mã xác minh phải có trong `https://<host>/one-verify.txt` (đúng một từ) hoặc thẻ `<meta name="one-verify" content="…">` trên trang chủ (`sc-domain` thử cả `www.`); không thấy → `verify_failed`, không xin token, không đọc dữ liệu. Một property chỉ thuộc một tổ chức (index `data_sources_live_ref`). Mỗi lần đọc 28 ngày, kết thúc 2 ngày trước, chiều `date, query, page`, trang 25.000 dòng, tối đa 50.000; upsert, không xóa theo lần đọc; xóa dòng cũ hơn 486 ngày.
- `biz_metrics.search_opportunities`: 28 ngày có dữ liệu gần nhất, gộp theo truy vấn, vị trí trung bình theo lượt hiển thị; **cơ hội** = vị trí 5–20, ≥ 20 lượt hiển thị, CTR < 5 % (10 truy vấn nhiều hiển thị nhất); **nhiều nhấp nhất** = 10 truy vấn có nhấp.
- Agent Marketing: input `use_search_terms` (mặc định `true`); chỉ khi người tạo task là admin/owner. Truy vấn (văn bản của người lạ) cắt 100 ký tự, làm sạch qua `model_input` (giá trị R bị che), đưa vào prompt như dữ liệu. Báo cáo thêm `search_terms {from, to, opportunities[], top_queries[]}`, `uses_search_data`; báo cáo có `uses_search_data` ẩn với viewer/operator như báo cáo dùng số liệu bán hàng.
- Web: trang Nguồn dữ liệu có mục thêm Search Console và hướng dẫn đặt mã; báo cáo Marketing hiện bảng từ khóa cơ hội.

## 46. Nguồn KiotViet chỉ đọc (ONE-048, ADR-0006 D4, #107 L1/I2) — ngoại lệ E2 (nguồn mới, secret toàn quyền của khách), migration 029

- `data_sources.kind` thêm `kiotviet`; ràng buộc `data_sources_kiotviet_shape`: entity ∈ `products, inventory, customers, orders, receivables`, `source_ref` NULL, phải có secret (trừ khi đã xóa). `POST /org/data-sources` với `kiotviet`: `config = {retailer}` (tên gian hàng `^[a-z0-9][a-z0-9-]{1,63}$`, chữ thường), `secret = client_id:client_secret` (niêm phong ADR-0003 D5, chỉ `sync` mở), `mapping` để trống (API lưu ánh xạ đồng nhất). `POST …/secret` với `kiotviet` chỉ nhận cùng dạng. `GET …/connectors` thêm `kiotviet {entities, order_days}`.
- Service `sync`: token `POST https://id.kiotviet.vn/connect/token` (`client_credentials`, `PublicApi.Access`) — **lệnh POST duy nhất**; mọi lệnh khác là GET tới `https://public.kiotapi.com` (header `Retailer`, `Authorization: Bearer`), qua `egress.guarded_client`. Trang 100 (`pageSize`, `currentItem`), tối đa 50.000 dòng/lần (vượt → `too_many_rows`); 401/403 → `no_access`, 429/5xx → `provider_unavailable`, token sai → `provider_auth_failed` và không đọc gì.
- Chứng minh kiểm soát: lấy được token bằng khóa của gian hàng (người khác gõ tên gian hàng không có token); `source_ref` NULL nên không giữ chỗ tên gian hàng.
- Ánh xạ: products (`id, code, fullName, categoryName, unit, basePrice, isActive→active/inactive`); inventory (`productId:branchId`, `branchName`, `onHand`, có thể âm); customers **chỉ** `id, code, name` (không SĐT, email, địa chỉ, ngày sinh); receivables = khách có `debt` > 0 (`external_id` = id khách); orders = hóa đơn 90 ngày theo giờ VN tới ngày mai (`purchaseDate` giờ VN, `total`, `discount`, `statusValue`, `customerId`, `channel=kiotviet`) **kèm dòng hàng** (`invoiceDetails`, `external_id = hóa đơn:thứ tự`, thiếu `subTotal` thì tính = SL × giá; dòng lỗi đếm `line_*`) ghi cùng nguồn vào `biz_order_lines`; dòng không còn trên hóa đơn bị xóa. Nguồn orders KiotViet **không** xóa hóa đơn ngoài cửa sổ 90 ngày.
- Tham chiếu (dòng hàng → sản phẩm, tồn → sản phẩm, đơn/công nợ → khách) của nguồn KiotViet chỉ khớp với dòng của nguồn KiotViet (`sync.SAME_KIND_LOOKUP`), vì id KiotViet là số nhỏ dễ trùng id trong Excel; nguồn khác ưu tiên cùng loại. Giờ có `Z`/offset được đổi sang giờ VN.
- Không lưu ghi chú hóa đơn (`description`, có thể chứa dữ liệu cá nhân). I2: mã chiến dịch trong ghi chú để ONE-050 xử lý (trích mã bằng code, không lưu nguyên văn).
- Web: trang Nguồn dữ liệu có mục thêm KiotViet với cảnh báo L1 (khóa toàn quyền, tạo kết nối riêng cho ONE, thu hồi khi ngừng).

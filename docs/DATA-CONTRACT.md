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
- ONE-062 (vá review #111): tiêu đề/thân bài escape cả `[` `]` (`&#91;` `&#93;`) nên không shortcode nào chạy; payload `publish`/`withdraw` bắt buộc `connection_id` (kết nối đang sống lúc prepare; withdraw lấy theo bài gốc) — duyệt hoặc gửi khi kết nối đã đổi → 409 `WordPress connection changed` / `connection_changed`, không gọi site; worker từ chối (`role_too_broad`) nếu `users/me?context=edit` không trả `capabilities` hoặc có quyền quản trị (`manage_options`, `edit_users`, `install_plugins`, …) dù tên vai trò là gì; withdraw đã `failed` được duyệt lại (không tính trùng hash).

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

## 47. Nguồn Sapo chỉ đọc (ONE-048 PR2, ADR-0006 D4) — ngoại lệ E2 (nguồn mới, secret của khách), migration 030

- `data_sources.kind` thêm `sapo`; ràng buộc `data_sources_sapo_shape`: entity ∈ `products, inventory, customers, orders` (Sapo API không có công nợ khách → không có `receivables`), `source_ref` NULL, phải có secret. `config = {store}` (tên cửa hàng `^[a-z0-9][a-z0-9-]{1,62}$`, nhận cả `xxx.mysapo.net`), `secret = api_key:api_secret` của **ứng dụng riêng** quyền **Chỉ đọc** Sản phẩm/Đơn hàng/Khách hàng (niêm phong ADR-0003 D5, chỉ `sync` mở). `POST …/secret` chỉ nhận cùng dạng. `connectors` thêm `sapo {entities, order_days, domain}`.
- Service `sync`: chỉ GET `https://<store>.mysapo.net/admin/{products,customers,orders}.json`, Basic auth, qua `egress.guarded_client` (chỉ đúng host đó); trang 250 theo `since_id`, tối đa 50.000 dòng; 401 → `provider_auth_failed`, 402/403/404/423 → `no_access`, 429/5xx → `provider_unavailable`, 3xx → `redirect_refused`. Chứng minh kiểm soát = khóa ứng dụng của cửa hàng dùng được.
- Ánh xạ: products = **phiên bản** (`variant.id`, `sku`, tên sản phẩm + tên phiên bản trừ "Default Title", `product_type`, giá); inventory = phiên bản có quản lý tồn (`inventory_quantity`, kho "Sapo"); customers **chỉ** `id` + họ tên (`fields=id,first_name,last_name`); orders = đơn 90 ngày (`status=any`, `created_on_min`), `created_on` đổi sang giờ VN, `total_price`, `total_discounts`, trạng thái = `cancelled` nếu đã hủy, không thì `financial_status`, `channel=sapo`, **kèm dòng hàng** (`external_id = đơn:id dòng`, sản phẩm = `variant_id`, thành tiền = SL × giá). Không lưu ghi chú đơn. Tham chiếu chỉ khớp dòng của nguồn Sapo (`SAME_KIND_LOOKUP`); orders không xóa đơn ngoài cửa sổ (`SHOP_KINDS`).
- Chưa thử với cửa hàng thật: tên miền `mysapo.net` và hạn mức gọi API theo tài liệu/kinh nghiệm; lỗi 429 chỉ làm lượt đồng bộ thất bại, lượt sau chạy lại.

## 48. Đăng Facebook Page có chủ duyệt (ONE-049, ADR-0006 D2, D3, điểm chốt 3, #107 L1/L2) — ngoại lệ E2 (kênh ra ngoài, secret), migration 031

- `channel_connections.channel` thêm `facebook_page` (một kết nối sống/tổ chức). `POST /org/channels/facebook` (owner): `{page_id (số 5–25 chữ số), page_name ≤ 100, access_token}`; token niêm phong bằng `ONE_CHANNEL_PUBLIC_KEY`, không trả lại; `DELETE /org/channels/facebook`. `GET /org/channels` thêm `page_id`, `page_name`.
- `POST /org/outbound/facebook/prepare` (admin): `{report_id (marketing), draft_index, message ≤ 5000 văn bản thuần, publish_at?}` → approval `outbound.facebook_page` (`requested_by` = agent viết báo cáo) với payload `{op:"publish", message, publish_at, connection_id, nonce, source}`; hẹn giờ 20 phút–29 ngày; TTL = max(24h, tới `publish_at`). Chặn yêu cầu đang chờ có cùng nội dung.
- `POST /org/outbound/{id}/withdraw` nhận cả bài Facebook đã đăng: payload `{op:"withdraw", post_id:"<page>_<post>", target_action_id, connection_id}` = **xóa** bài (Facebook không có nháp), owner duyệt riêng, không tính hạn mức.
- Duyệt (chỉ owner): kiểm payload + lịch, kết nối đang sống phải trùng `connection_id`, hạn mức `OUTBOUND_FACEBOOK_DAILY_LIMIT` (mặc định 10, tối đa 50, giờ VN, không tính gỡ), chống trùng hash và cùng nội dung trong 24h (trừ bài đã `failed`).
- Worker (`OUTBOUND_FACEBOOK_ENABLED=1` + `ONE_CHANNEL_PRIVATE_KEY`): chỉ `graph.facebook.com` (v25.0) qua egress guard, token ở header `Authorization: Bearer` (không ở URL). Trước mọi lệnh ghi: `GET /me` phải trả đúng Page ID (token cá nhân → `token_not_page`); kết nối đổi → `connection_changed`. Đăng: `POST /{page}/feed` (`published=false` + `scheduled_publish_time` khi còn ≥ 11 phút; gần hơn thì đăng ngay; quá giờ > 15 phút → `schedule_passed`). Lỗi mơ hồ (timeout/5xx/thiếu id) → đọc `scheduled_posts`/`feed`, đúng 1 bài cùng nội dung thì ghi đã đăng, không thì `needs_reconciliation`. Gỡ: chỉ xóa id bắt đầu bằng `<page_id>_`, lỗi mơ hồ thì kiểm bài còn hay không. Mã lỗi Graph: 190/102 → `auth_failed`, 10/200–299 → `permission_missing`, 4/17/32/613 → `rate_limited`.
- Quyền app Meta (L1, đối chiếu Pages API v25.0): `pages_show_list`, `pages_manage_posts`, `pages_read_engagement`; app riêng của từng khách ở chế độ phát triển (điểm chốt 3a).

## 49. Lịch nội dung tháng + mã chiến dịch + đo kết quả (ONE-050 PR1, ADR-0006 D5, #107 I2) — mức A (nội bộ), migration 032

- Bảng `content_plan_items` (RLS theo tổ chức): `month` (ngày 1), `planned_on` (trong tháng), `channel` (`wordpress` | `facebook_page`), `topic` ≤ 300, `keyword` ≤ 200, `campaign` (`ONE-` + 8 ký tự `[2-9A-HJ-NP-Z]`, duy nhất trong tổ chức), `status` (`planned` | `skipped`). `one_app`: SELECT, INSERT; UPDATE chỉ `planned_on, topic, keyword, status, updated_at`.
- `POST /org/content-plan` (admin+): `{month: "YYYY-MM" (tháng này tới +2), web_per_week 0–7, facebook_per_week 0–14}` → **code** chia đều các ngày còn lại theo tuần, chủ đề từ từ khóa cơ hội GSC (`biz_metrics.search_opportunities`, website trước) và sản phẩm bán chạy 90 ngày (Facebook trước); nhãn qua `model_input` (bỏ nhãn bị che như số điện thoại), một dòng, cắt độ dài. Mỗi tháng một lịch (409). Không model, không gửi gì.
- `POST /org/content-plan/items/{id}` (admin+): `{planned_on? (cùng tháng), topic?, keyword? ("" = xóa), status?}`. `GET /org/content-plan?month=` (admin+, vì có doanh thu, sản phẩm bán chạy, từ khóa – review #122 M1).
- Mọi bài WordPress/Facebook mới có `campaign` trong payload (kiểm định dạng ở `check_payload`; approval cũ không có vẫn hợp lệ). `plan_item_id?` khi prepare: mục phải cùng kênh, `planned`, chưa có bài đang chờ/đã duyệt (bài bị từ chối/hết hạn/`failed` thì được soạn lại); mã của mục vào payload, `source.plan_item_id` ghi nguồn.
- Facebook `link?` (≤ 500): chỉ https, cổng 443, không user/mật khẩu, host = site WordPress đã kết nối (hoặc `www.`); bỏ `utm_*` cũ, thêm `utm_source=facebook&utm_medium=social&utm_campaign=<mã thường>`, nối vào cuối bài trước khi owner duyệt (owner thấy toàn văn).
- Đơn có mã: trường tùy chọn `campaign` của `orders` (cột ghi chú Excel/Sheets; `description` hóa đơn KiotViet; `note` đơn Sapo) → `sync.map_row` chỉ giữ mã `ONE-XXXXXXXX` đầu tiên tìm thấy, ghi `biz_orders.extra = {"campaign": mã}`; ghi chú gốc không lưu. Nguồn KiotViet/Sapo tạo trước ONE-050 vẫn đọc mã (sync thêm trường khi chạy).
- Kết quả trong `GET`: `state` (planned/skipped/awaiting_approval/approved/sent/failed/needs_reconciliation/rejected/expired), `went_out_on`, `orders_with_code` + `revenue_with_code_minor` (đơn không hủy của nguồn còn sống, cùng tổ chức), `search` (WordPress: nhấp/hiển thị GSC của trang có đường dẫn kết thúc bằng slug bài, cửa sổ 7 và 30 ngày từ ngày đăng; `complete=false` khi dữ liệu GSC chưa phủ hết cửa sổ). "Đơn có mã" là chắc chắn; trang web ghi rõ không suy ra nhân quả.
- PR2: xem §51. Agent Marketing/Strategy đọc bảng kết quả: ticket sau.

## 50. Tiền về tài khoản ONE qua SePay/Casso (ONE-051, ADR-0006 D4, #107 M3) — ngoại lệ E2 (webhook công khai, luồng tiền), migration 033

- Bảng `bank_transactions` (RLS theo tổ chức, chỉ tổ chức ONE ghi): `provider` (`sepay` | `casso`), `provider_txn_id` (chữ số ≤ 20, **duy nhất** theo tổ chức + nhà cung cấp → chống lặp), `amount_minor` 1…10¹², `occurred_on` (ngày giao dịch giờ VN), `content` ≤ 500 (nội dung chuyển khoản, đã bỏ ký tự điều khiển), `account_tail` (4 số cuối tài khoản nhận), `status` (`received` → `matched` | `unmatched` | `rejected`; `unmatched` → `assigned` | `ignored`; `matched`/`assigned` → `assigned` chỉ khi khoản thu cũ đã hủy), `reason`, `note` (lý do bỏ qua), `invoice_id`, `payment_id` (một khoản thu cho một giao dịch). `one_app`: SELECT, INSERT không có cột trạng thái, UPDATE chỉ cột trạng thái; không xóa; trigger buộc khoản thu cùng số tiền, cùng hóa đơn, hình thức `bank`.
- `POST /webhooks/bank/{sepay|casso}` (công khai, chỉ bật khi `BANKFEED_<P>_ENABLED=1` + khóa ký ≥ 16 ký tự + `BANKFEED_ACCOUNT_NUMBER` + `ONE_HOUSE_ORG_ID`, khác → 404). Body ≤ 16 KB; 60 lần/phút mỗi IP (kiểm trước), 120 lần/phút mỗi nhà cung cấp chỉ tính request đúng chữ ký; audit từ chối tối đa 10 dòng/phút mỗi nhà cung cấp. SePay: `X-SePay-Signature: sha256=HMAC-SHA256(secret, "{X-SePay-Timestamp}.{body thô}")`; Casso v2: `X-Casso-Signature: t=<ms>,v1=HMAC-SHA512(secret, "{t}.{JSON sắp khóa, gọn}")`. Lệch giờ > 5 phút hoặc sai chữ ký → 401 + audit `bank_feed.webhook_refused`. Chỉ lưu tiền **vào** đúng tài khoản ONE; lặp lại, tiền ra, tài khoản khác → 200 `{"success": true}`, không lưu.
- Worker (khóa API chỉ ở worker): gọi `GET https://my.sepay.vn/userapi/transactions/details/{id}` (Bearer) hoặc `GET https://oauth.casso.vn/v2/transactions/{id}` (Apikey) qua `egress.guarded_client`. Nhà cung cấp chưa thấy giao dịch → hỏi lại tối đa 5 lần (giãn 2–16 phút) rồi mới `rejected` (`not_found`); số tiền khác / không phải tiền vào / nội dung nêu số hóa đơn khác → `rejected`. Không gọi được → thử lại giãn dần, sau 12 lần → `unmatched` (`confirm_failed`), không tự ghi.
- Tự ghi thu (`matched`) **chỉ khi**: nội dung có đúng một số `ONE-YYYY-NNNN` (chấp nhận viết liền/cách/chấm), hóa đơn `issued`, số tiền **bằng đúng** số còn nợ. Khoản thu: `method=bank`, `reference=<nhà cung cấp>:<id>`, người tạo = owner của tổ chức ONE, audit `actor_type=system`. Còn lại → `unmatched` với lý do (`no_invoice_code`, `many_invoice_codes`, `invoice_not_found`, `invoice_not_open`, `amount_mismatch`, `no_owner`).
- `GET /org/ledger/bank-transactions` (admin+); `POST …/{id}/assign {invoice_id}` (owner, ghi thu toàn bộ số tiền vào hóa đơn đã phát hành, vượt số còn nợ → 409); `POST …/{id}/ignore {reason}` (owner). Tổ chức khác → 404. Trang Sổ cái có mục "Tiền về tài khoản".
- PR sau: tiền về cho tổ chức khách (khớp `biz_receivables`).

## 51. Nguồn đọc Facebook Page – tương tác bài (ONE-050 PR2, ADR-0006 D3, D4, D5) — ngoại lệ E2 (nguồn mới, secret), migration 034

- `data_sources.kind` thêm `facebook_page`, `entity` thêm `post_metrics`; ràng buộc `data_sources_facebook_shape`: facebook_page ⇔ post_metrics (trừ fake), `source_ref` NULL, luôn có bản mã token (trừ đã xóa). `config = {page_id}` (5–25 chữ số), mapping danh tính, secret = token Page (`[A-Za-z0-9_-]{40,500}`) niêm phong bằng `ONE_SECRETS_PUBLIC_KEY` – chỉ service sync mở; tách khỏi token kênh đăng (`ONE_CHANNEL_*`, §48).
- Bảng `biz_post_metrics` (RLS, one_app chỉ SELECT, one_sync ghi): `external_id` = id bài `<page>_<post>`, `posted_at`, `reactions`, `comments`, `shares` (≥ 0), `views`, `clicks` (NULL = Graph không trả, không phải 0).
- Connector (chỉ GET, `graph.facebook.com` v25.0, token ở header Bearer, không theo redirect): `GET /me` phải trả đúng Page ID (khác → `token_not_page`, không đọc gì thêm) → `GET /{page}/published_posts` 90 ngày (tối đa 500 bài, phân trang bằng cursor `after`) → `GET /{post}/insights?metric=post_media_view,post_clicks&period=lifetime` cho 60 bài mới nhất; Graph từ chối metric (mã 100) → NULL. Bài không mang tiền tố `<page_id>_` bị bỏ. Lỗi: 190/102 → `provider_auth_failed`, 10/200–299 → `no_access`, 4/17/32/613/429/5xx → `provider_unavailable`, 3xx → `redirect_refused`.
- Sync: không xóa bài cũ hơn 90 ngày (giữ số cuối). Không đọc nội dung hay tên người bình luận.
- `GET /org/content-plan`: mục Facebook đã đăng có `facebook = {reactions, comments, shares, views, clicks, synced_at}` theo `outbound_actions.provider_message_id` (nguồn còn sống, bản đồng bộ mới nhất), `null` khi chưa đồng bộ.
- `post_impressions` bị Meta bỏ từ 15/11/2025 (thay bằng `post_media_view`); quyền cần: `pages_read_engagement`, `read_insights` (chưa thử với Page thật).

## 52. Sổ đồng ý nhận tin (ONE-052, ADR-0006 D6, điểm chốt 1, #107 L4) — ngoại lệ E2 (dữ liệu cá nhân, endpoint công khai, secret), migration 035

- Bảng `contact_consents` (RLS theo tổ chức): `channel` (`email` | `phone`), `address_sealed` (địa chỉ chuẩn hóa niêm phong bằng `ONE_CHANNEL_PUBLIC_KEY`, gắn tổ chức + id; `one_app` **không có quyền SELECT** cột này), `address_hash` = HMAC-SHA256(`ONE_CONTACT_HASH_KEY`, `kênh:địa chỉ chuẩn hóa`), `address_hint` (che: `a***@tên-miền`, `090****123`), `label` ≤ 200, `purpose` (`marketing`), `source` (`form`, `in_person`, `phone_call`, `website`, `import`, `other`), `consent_at`, `evidence` ≤ 500 (bắt buộc), `status` (`granted` → `withdrawn` | `bounced` | `complained`, một lần, không cấp lại), `status_at`, `status_via` (`owner` | `link` | `provider`), `erased_at/erased_by`. Duy nhất theo (tổ chức, kênh, hash, mục đích) → danh sách chặn: người đã rút/bị trả về/báo spam/đã xóa không thể thêm lại. Không DELETE (lưu bản ghi ≥ 1 năm, NĐ 91/2020); trigger chỉ cho đổi trạng thái một chiều và xóa dữ liệu một lần.
- Chuẩn hóa: email chữ thường, ≤ 254; SĐT di động VN về dạng `0[35789]xxxxxxxx` (chấp nhận +84/84, dấu cách/chấm/gạch).
- `GET /org/consents?status=&channel=` (admin+): đếm theo trạng thái + tối đa 500 dòng, không có địa chỉ đầy đủ hay hash. `POST /org/consents` (admin+) `{channel, address, label?, source, consent_on (≤ hôm nay), evidence}` → 201 / 409 đã có trong sổ / 422 / 503 thiếu khóa. `POST /org/consents/import` (admin+) cùng cách đồng ý, ≤ 500 dòng → `{created, duplicates, invalid}`. `POST …/{id}/withdraw` (admin+, khách báo cửa hàng). `POST …/{id}/erase` (owner, khách yêu cầu xóa): xóa địa chỉ/tên, đặt `withdrawn` nếu đang đồng ý, giữ hash; bằng chứng thay bằng câu cố định "Đã xóa theo yêu cầu của người được ghi" (review #132 L1, trigger chỉ cho đổi `evidence` khi xóa, đúng câu đó; migration 036). Ngày đồng ý so với ngày hôm nay theo giờ VN (L2).
- Hủy nhận công khai: `/unsubscribe/{org}/{consent_id}/{mac}`, mac = 32 hex đầu của HMAC-SHA256(`ONE_CONTACT_HASH_KEY`, `unsubscribe:org:id`), không lưu token. GET chỉ hiện trang xác nhận (máy quét thư không làm đổi gì); POST rút ngay, idempotent, hợp RFC 8058 one-click. 30 lần/phút mỗi IP; sai mac/không có → 404. Trang HTML tĩnh, `no-store`, CSP chặn mọi tài nguyên ngoài.
- Không gửi gì. ONE-053 (email hàng loạt) mở địa chỉ ở worker chỉ cho dòng `granted` trong lô owner đã duyệt, và chèn liên kết hủy nhận + header `List-Unsubscribe`/`List-Unsubscribe-Post`.

## 53. Email hàng loạt qua Brevo (ONE-053, ADR-0006 D6, điểm chốt 2, NĐ 91/2020) — ngoại lệ E2 (gửi ra ngoài, dữ liệu cá nhân, secret), migration 036

- Kênh `brevo` trong `channel_connections` (1 kết nối sống/tổ chức): `config` = `sender_email`, `sender_name`, `phone`, `address`, `website?` (thông tin người quảng cáo, Điều 19 NĐ 91/2020); khóa API Brevo (`xkeysib-…`) niêm phong bằng `ONE_CHANNEL_PUBLIC_KEY`, chỉ worker mở. `POST /org/channels/brevo` (owner) → view không có khóa; `DELETE /org/channels/brevo` (owner).
- `POST /org/outbound/email-bulk/prepare` (admin+) `{report_id (nháp Marketing), draft_index, subject ≤ 145, body ≤ 5000, consent_ids? (1–200)}` → 201 approval `outbound.email_bulk` chờ owner. Payload: `subject` (luôn bắt đầu `[QC] `, Điều 18), `body` (văn bản thuần), `footer` (khối thông tin người gửi từ kết nối, owner thấy đúng như gửi), `consent_ids` (sắp xếp, duy nhất, chỉ người `granted`, kênh email, chưa xóa, nguồn khác `website` – chưa có double opt-in), `connection_id`, `source`. Không truyền danh sách = mọi người đủ điều kiện, nếu ≤ 200 (quá → 422). 409: chưa kết nối / không còn ai / trùng yêu cầu đang chờ; 422: danh sách có người không đủ điều kiện.
- Duyệt (owner, main.py): kiểm payload, kết nối hiện tại = `connection_id`, hạn mức ngày tính **số người nhận** `OUTBOUND_BREVO_DAILY_LIMIT` (mặc định 200, tối đa 2000, giờ VN, cộng mọi lô), chống trùng hash 24 giờ.
- Bảng `bulk_email_recipients` (RLS): (action, consent) duy nhất, `status` `pending` → `sending` | `skipped`; `sending` → `sent` | `failed` | `unknown` (trigger, không lùi, không DELETE), `error_code`, `provider_message_id`. Không lưu địa chỉ. `GET /org/outbound/{id}/recipients` (admin+): đếm + từng người (chỉ địa chỉ che, nhãn).
- Hàm `outbound_consent_address(execution_key, consent_id)` (SECURITY DEFINER): trả địa chỉ niêm phong chỉ khi action của tổ chức hiện tại đang `sending` trên kênh `brevo`, còn hạn lease, consent nằm trong `consent_ids` của approval, và consent vẫn `granted`, email, chưa xóa → người rút đồng ý sau khi duyệt bị bỏ qua (`not_granted`).
- Worker (`OUTBOUND_BREVO_ENABLED=1`, cần `ONE_CHANNEL_PRIVATE_KEY`, `ONE_PUBLIC_BASE_URL` https, `ONE_CONTACT_HASH_KEY`): mỗi người một `POST https://api.brevo.com/v3/smtp/email` (header `api-key`), `to` một người, `textContent` + `htmlContent` = nội dung → khối người gửi → dòng từ chối nhận ở cuối (Điều 20), header `List-Unsubscribe: <ONE_PUBLIC_BASE_URL/unsubscribe/…>` + `List-Unsubscribe-Post: List-Unsubscribe=One-Click`. Mỗi người tối đa 1 thư/24 giờ từ mọi lô (`recent_email`; NĐ cho 3). Dòng được ghi `sending` (commit) trước khi gọi Brevo → không bao giờ gửi lại (Brevo không có idempotency được tài liệu hóa, #107 L3). 400 → `failed recipient_refused`; 401/402/403/429/3xx → dừng lô, người còn lại `skipped`; 5xx/mất phản hồi → `unknown`; 3 lần mơ hồ liền → dừng (`provider_unavailable`); quá ngân sách thời gian (≤ 180 s, lease − 60 s) → `time_budget`. Action không bao giờ thử lại; `provider_message_id` = `brevo:đã_gửi/tổng`.
- Chưa làm: webhook bounce/complaint của Brevo → `bounced`/`complained`; double opt-in cho khách tự đăng ký.

## 54. Customer Care – hộp thư CSKH, câu trả lời mẫu, agent thứ 12 (ONE-054, ADR-0006 D7, điểm chốt 5) — ngoại lệ E2 (dữ liệu khách, agent mới), migration 037

- `support_tickets` (RLS): `channel` (`zalo`, `facebook`, `email`, `phone`, `in_person`, `website`, `other`), `customer_label` ≤ 100 (tên/nick, mức R: admin+ xem, không bao giờ gửi model), `message` ≤ 2000 (email/SĐT/khóa… **che trước khi lưu** bằng mẫu `model_input`), `received_at` (≤ 90 ngày trước, không ở tương lai), `category` (`price`, `order`, `technical`, `complaint`, `warranty`, `other`), `priority` (`high` 4 giờ, `normal` 24 giờ, `low` 72 giờ → `due_at`; khiếu nại mặc định `high`; không có loại lẫn ưu tiên thì `priority` để trống, hạn theo `normal`, agent phân loại điền sau), `status` `open` → `answered` → `closed` (hoặc `open` → `closed`), không lùi, `closed` là cuối; `reply` (đã che) + `answered_at/by` ghi một lần; không DELETE.
- `support_templates` (RLS): `topic` ≤ 80, `question` ≤ 300, `answer` ≤ 1500, `approved_by` (owner); không sửa chữ, chỉ `active` → `retired` một lần; tối đa 50 mẫu đang dùng.
- API: `GET /org/support` (admin+): số liệu (`open`, `overdue`, `open_complaints`, `overdue_complaints`, nhận/đã trả lời 30 ngày, trung vị phút phản hồi đầu), ≤ 200 tin (mở trước), mẫu. `POST /org/support/tickets` (admin+), `…/{id}/answer` (admin+, `reply` tùy chọn), `…/{id}/close` (admin+), `POST /org/support/templates` (owner), `…/{id}/retire` (owner). Audit chỉ ghi id, kênh, loại, số ký tự, số giá trị bị che.
- Agent `customer_care` (admin+ giao và xem báo cáo, như Sales): input `max_tickets` 1–30 (mặc định 15), `note` ≤ 500; lịch chạy được. Đọc tin `open` theo hạn (sớm nhất trước), mẫu `active`. Nội dung tin **chỉ gửi model khi policy liệt kê `support_message` trong `model_allowed_r_fields`** (mặc định không; khi không cho phép, báo cáo chỉ có số liệu, không gọi model). Model thấy ref `t1..tN`, kênh, số giờ đã chờ, loại nhân viên đặt, nội dung đã che lại lần nữa; mẫu chỉ có chủ đề + câu hỏi (không có câu trả lời). Đầu ra: mỗi tin tối đa một trả lời: loại, ưu tiên, câu mở đầu ≤ 600 ký tự **không số, không link, không giá** (`agent_store.plain`), `template_refs` ≤ 2, `needs_owner`, lý do. Code nối nguyên văn câu trả lời mẫu vào trả lời.
- Báo cáo `customer_care`: `status = drafts_for_owner`, `drafts[]` (`ticket_id`, `channel`, `category`, `priority`, `subject`, `reply`, `templates`, `needs_owner`), `metrics`, `tickets[]` (không có nội dung tin hay tên). Sau khi lưu, code điền `category/priority/due_at` cho tin mở mà nhân viên để trống (nhân viên đặt rồi thì giữ). Không gửi gì: trả lời qua email tạo yêu cầu `outbound.email` từ báo cáo (`DRAFT_FIELDS customer_care = subject, reply`), chủ duyệt mới gửi; kênh khác nhân viên tự gửi rồi bấm "Đã trả lời". Không có chế độ tự gửi (#107 M4 chưa chốt).

## 55. Đánh giá Google Business Profile – nguồn đọc + nháp trả lời (ONE-055 PR1, ADR-0006 D4, D7) — ngoại lệ E2 (nguồn mới, secret, dữ liệu khách), migration 038

- Nguồn `google_business` → thực thể `reviews` (bảng `biz_reviews`, RLS, chỉ sync ghi): `source_ref = accounts/<số>/locations/<số>` (đã xác minh thì chỉ một tổ chức giữ, `data_sources_live_ref`), không `config`/`mapping`; secret JSON đúng 3 khóa `client_id` (`…apps.googleusercontent.com`), `client_secret`, `refresh_token` của OAuth client riêng của khách (project Google Cloud được Google duyệt Business Profile API; hồ sơ đã xác minh > 60 ngày; Google không cho service account). Khóa nguồn (`ONE_SECRETS_*`) niêm phong, chỉ sync mở.
- Sync: `POST oauth2.googleapis.com/token` (refresh_token) rồi `GET mybusiness.googleapis.com/v4/{location}/reviews` (50/trang, `updateTime desc`, tối đa 1000). Token trong header, không redirect, chỉ 2 host (egress guard). Đọc được địa điểm bằng thông tin của khách = chứng minh quyền. Lỗi: 400/401 `provider_auth_failed`, 403/404 `no_access` (gồm project chưa được Google duyệt), 429/5xx `provider_unavailable`, scope thiếu `business.manage` → `no_access`.
- `biz_reviews`: `external_id` (reviewId), `reviewed_at`, `rating` 1–5, `comment` ≤ 4096 (cắt 4000 rồi **che email/SĐT/khóa** trước khi lưu), `replied`, `replied_at`, `reply_state` (`PENDING`/`APPROVED`/`REJECTED`, chỉ khi đã trả lời). **Không lưu tên, ảnh người đánh giá.** Đánh giá của địa điểm khác bị bỏ. Đánh giá bị xóa trên Google thì xóa ở lần đọc đủ (< 1000); xóa nguồn → purge sau 30 ngày như các bảng biz khác.
- `GET /org/support` (admin+) thêm `review_metrics` (90 ngày: `total`, `average_rating`, `unanswered`, `unanswered_low` ≤ 3 sao, `replies_rejected`) và `reviews` (≤ 50 chưa trả lời: id, sao, nội dung đã che, ngày; sao thấp trước).
- Agent `customer_care`: input thêm `max_reviews` 0–30 (mặc định 10). Đánh giá chưa trả lời 90 ngày (sao thấp trước) thành ref `r1..rN`; model chỉ thấy **số sao**, nội dung đánh giá chỉ khi policy liệt kê `review_comment` trong `model_allowed_r_fields` (che lại lần nữa). Tin khách vẫn cần `support_message`: thiếu thì không gửi tin (ref `t#` trong đầu ra bị từ chối) nhưng vẫn soạn trả lời đánh giá. Đầu ra `reviews[]`: ref, trả lời ≤ 600 (không số/link/giá), `template_refs` ≤ 2, `needs_owner`, lý do; code nối nguyên văn mẫu.
- Báo cáo thêm `review_drafts[]` (`review_id`, `rating`, `reviewed_at`, `reply`, `templates`, `needs_owner`), `reviews[]` (ref, id, sao, ngày; không nội dung), `review_comments_allowed`, `review_comments_sent_to_model`, `metrics.reviews`. **ONE không đăng trả lời lên Google** ở PR1: chủ kiểm tra rồi tự dán; `review_drafts` không tạo được `outbound.email`.

## 56. Bảng điều hành tuần (ONE-056 PR1, ADR-0006 D9) — ngoại lệ E2 (số bán hàng + dữ liệu khách tổng hợp), không migration

- `GET /org/board/weekly?week_end=YYYY-MM-DD` (admin+; mặc định hôm qua theo giờ VN; ngày đã qua, trong 400 ngày, sai → 422). Một snapshot REPEATABLE READ chỉ đọc; không gọi model, không ghi gì.
- Nội dung (7 ngày kết thúc `week_end` so với 7 ngày trước): `sales.this_week/previous_week` (doanh thu, đơn, giá trị TB, lãi gộp, khách, đơn hủy) + `change_percent` (null khi tuần trước = 0); `receivables` (mở, quá hạn); `inventory` (dòng, hết/âm); `data` (nguồn lỗi/cũ); `costs` (chi phí AI tuần, % ngân sách tháng của tổ chức); `approvals` (đang chờ theo loại, hết hạn); `outbound` (đã gửi/lỗi/chưa rõ theo kênh, theo `updated_at`); `agents` (lượt chạy xong/lỗi); `support`, `reviews` (như §54, §55); `audit` (báo cáo Auditor gần nhất ≤ 8 ngày: chỉ tên cờ).
- `checks` (Auditor bằng code): doanh thu và số đơn đếm lại lần hai từ dòng `biz_orders` (lọc trạng thái hủy bằng Python), việc chờ duyệt đếm trực tiếp, `budget.check_consistency` = 0, và với các đơn có dòng hàng: tổng dòng ≈ tổng đơn (sai lệch ≤ chiết khấu + 1%). Lệch → cờ `check_mismatch` đứng đầu.
- `flags` theo luật cố định (mức 1–4) và `next_actions` ≤ 3 câu cố định theo cờ nghiêm trọng nhất. Web `/board` (link "Bảng tuần").

## 57. Phễu khách tiềm năng của chính ONE (ONE-057 PR1, ADR-0006 D9, ADR-0004 D1) — ngoại lệ E2 (dữ liệu cá nhân, endpoint công khai), migration 039

- Bảng `one_leads` (RLS, không DELETE): `business_name` ≤ 200, `contact_name` ≤ 100, `contact_channel` (`email`|`phone`) + `contact` (chuẩn hóa như §52; **mức R**: chỉ admin+ xem, không gửi model, không vào audit), `source` (`website_form`, `referral`, `event`, `inbound_call`, `outbound_research`, `other`), `industry` ≤ 100, `need` ≤ 1000 (che email/SĐT), `marketing_opt_in`, `stage` (`new` → `contacted` → `qualified` → `proposal` → `won`; `lost` từ mọi giai đoạn mở, cần `lost_reason`; `won`/`lost` là cuối; trigger chặn lùi, `42501`), `stage_at`, `next_action_on`, `note` (che), `ledger_customer_id` (chỉ khi `won`, ghi một lần), `consent_id` (một lần), `received_at`, `created_by` (NULL chỉ với form). INSERT không có cột `stage` (luôn `new`); UPDATE chỉ các cột giai đoạn/lịch/liên kết.
- Chỉ tổ chức ONE (`ONE_HOUSE_ORG_ID`); nơi khác 404. `GET /org/one-leads?stage=` (admin+): `funnel` (đếm theo giai đoạn; 90 ngày: nhận, từ form, chốt, không thành, tỉ lệ chốt, cần liên hệ lại hôm nay, mới quá 24 giờ) + ≤ 500 dòng. `POST /org/one-leads` (admin+, nguồn khác `website_form`), `…/{id}/stage` (admin+; `ledger_customer_id` chỉ owner, khách phải có trong sổ cái), `…/{id}/follow-up` (admin+), `…/{id}/consent` (admin+: lead từ form có tick đồng ý → một dòng `contact_consents` nguồn `website`, bằng chứng cố định kèm giờ gửi form; địa chỉ đã có trong sổ → 409).
- Form công khai `GET/POST /public/one/contact` (chỉ khi đặt `ONE_HOUSE_ORG_ID`): HTML tĩnh, CSP chặn tài nguyên ngoài, `no-store`; POST urlencoded ≤ 8 KB, trường bẫy `website` (điền → không lưu, trả lời như thường), 5 lần/phút/IP, tối đa 200 lead form/24 giờ (503). Không lưu IP. Audit chỉ kênh, có tick đồng ý, số giá trị bị che.
- Không gửi gì, không đặt giá: gói/giá bán ONE chưa chốt. Tiếp cận khách đi qua luồng email có chủ duyệt (ONE-042) và sổ đồng ý (§52). Web `/one-leads` ("Khách tiềm năng ONE", chỉ hiện ở tổ chức ONE).

## 58. Nháp hóa đơn điện tử cho hóa đơn của chính ONE (ONE-058 PR1, ADR-0006 mức C, ADR-0004) — ngoại lệ E2 (dữ liệu tài chính + thông tin người mua), migration 040

- `ledger_customers` thêm `legal_name` ≤ 400, `tax_code` (rỗng hoặc 10 số / 10 số-3 số), `address` ≤ 400, `invoice_email` (rỗng hoặc dạng email). Chỉ owner sửa (`POST /org/ledger/customers/{id}/invoice-info`); audit chỉ ghi trường nào có giá trị, không ghi giá trị.
- Bảng `ledger_einvoice_refs` (RLS, chỉ INSERT; không UPDATE/DELETE): `invoice_id` (một lần mỗi hóa đơn ONE, chỉ hóa đơn `draft`/`issued`), `ref` ký hiệu-số do phần mềm hóa đơn cấp (`^[A-Za-z0-9][A-Za-z0-9/._-]{0,59}$`, duy nhất trong tổ chức), `issued_on`. Ghi nhầm → hủy hóa đơn ONE và lập lại (như sổ cái).
- Chỉ tổ chức ONE (nơi khác 404). `GET /org/ledger/einvoice` (admin+): hóa đơn chưa có ref + trường cần bổ sung, người mua, ref đã ghi. `POST /org/ledger/einvoice/export` (owner): `invoice_ids` 1–100, `vat_rate` (`10`, `8`, `5`, `0`, `KCT`, `KKKNT`) và `amount_includes_vat` **bắt buộc, không mặc định**; hóa đơn hủy/đã có ref/không tồn tại → 409. Trả file .xlsx (`no-store`): sheet `HoaDon` một dòng mỗi hóa đơn (tiền chưa thuế, thuế làm tròn nửa lên, tổng; ô chữ luôn là chuỗi, không công thức), sheet `HuongDan`. Audit: số hóa đơn, thuế suất, cách tính, 16 ký tự đầu SHA-256 của file. `POST /org/ledger/invoices/{id}/einvoice-ref` (owner).
- ONE không phát hành, không ký, không gửi cho cơ quan thuế hay nhà cung cấp; không chọn thuế suất. Không qua model. Web `/einvoice` ("Hóa đơn điện tử", chỉ ở tổ chức ONE); tải file qua `/downloads/einvoice` (cùng kiểm tra Origin + phiên như form, chỉ nhận đúng loại xlsx ≤ 5 MB từ API).

## 59. Form liên hệ ONE: thông báo xử lý dữ liệu, xóa theo yêu cầu, chống spam (ONE-064, vá review #146 M1/M2/L1–L3, #148 L1) — ngoại lệ E2 (dữ liệu cá nhân, endpoint công khai), migration 041

- Form `/public/one/contact` chỉ mở khi có `ONE_HOUSE_ORG_ID`, `ONE_PRIVACY_CONTACT` (email nhận yêu cầu về dữ liệu) và `ONE_LEAD_RETENTION_MONTHS` (1–120); thiếu → 404. Trang hiện thông báo xử lý dữ liệu (Luật 91/2025): bên xử lý, loại dữ liệu, mục đích, không bán/chia sẻ/đưa vào AI, thời gian lưu, quyền xem/sửa/xóa/rút đồng ý và email liên hệ; câu ô đồng ý nằm ngay dưới.
- Bảng `one_form_versions` (RLS, chỉ thêm): `version` = `v1-` + 12 ký tự SHA-256 của thông báo + câu đồng ý, `notice`, `consent_text` nguyên văn. `one_leads.form_version` (chỉ lead form) trỏ tới phiên bản người gửi đã thấy; bằng chứng trong sổ đồng ý ghi phiên bản này. Đổi cấu hình → phiên bản mới, bản cũ giữ nguyên.
- Xóa theo yêu cầu: `POST /org/one-leads/{id}/erase` (owner) đặt `contact_name`, `need`, `note` rỗng, `contact` = `[đã xóa]`, `erased_at/erased_by`, một lần; trigger chặn mọi đổi thông tin liên hệ ngoài lần xóa này và mọi sửa sau khi xóa. Tên doanh nghiệp, giai đoạn giữ lại. Dòng sổ đồng ý (nếu có) xóa riêng ở §52.
- Chống spam: ngoài bẫy, 5/phút/IP và trần 200/ngày (nay khóa `pg_advisory_xact_lock` khi đếm), thêm tối đa `FORM_PER_IP_DAY` = 3 lead/IP/ngày giờ VN (trong bộ nhớ, khởi động lại thì đếm lại). IP: `cf-connecting-ip` (ưu tiên) hoặc `x-one-client-ip`, chỉ khi peer nằm trong `ONE_TRUSTED_PROXIES`. Cloudflare Turnstile tùy chọn: đặt cả `ONE_TURNSTILE_SITE_KEY` và `ONE_TURNSTILE_SECRET` → trang thêm widget (CSP cho phép `challenges.cloudflare.com`), POST gọi siteverify qua egress guard, lỗi hay không xác minh → 403 (fail closed); secret không ra log.
- Hóa đơn điện tử (§58): dòng giá đã gồm thuế mà thuế tính lại từ đơn giá lệch 1 đồng được đánh dấu ở cột "Cần kiểm tra"; sheet HuongDan dặn sửa tiền thuế cho tổng khớp sổ cái.

## 60. Model chạy tại chỗ (ONE-060 PR1, ADR-0006) — ngoại lệ E2 (model mới qua gateway), migration 042

- Khóa model mới `local:openai-compatible` (CHECK `agents_model_key_check` cập nhật; downgrade từ chối khi còn agent dùng). Chỉ worker: bật bằng `ONE_LOCAL_MODELS=1` (độc lập với `ONE_REAL_MODELS`), `ONE_LOCAL_MODEL_URL` dạng `http(s)://host:port/v1` (không user/mật khẩu/query), `ONE_LOCAL_MODEL_NAME`, `ONE_LOCAL_MODEL_KEY` tùy chọn. Mọi địa chỉ host phân giải ra phải là mạng nội bộ hoặc loopback (không link-local) — dữ liệu không ra ngoài; thiếu/sai → `ProviderDisabled` trước mọi request, audit `model.provider_disabled`.
- Gọi qua cùng `RealProviderModel` + `GuardedModel`: Chat Completions, `max_tokens` = 4096 (gửi trường `max_tokens` cổ điển mà vLLM/Ollama/llama.cpp đều hiểu), không retry, không stream, thiếu usage → task bị chặn. Chi phí ghi 1 đồng mỗi lần gọi (chưa tính điện/khấu hao). Chính sách trường dữ liệu gửi model (`model_allowed_r_fields`) áp dụng như model đám mây.
- `python -m evals --model local:openai-compatible --max-vnd 1000 --preset vi-simple`: 11 việc tiếng Việt thường ngày (một mỗi phòng ban, không lệnh chèn) để đo đạt/không và số giây trước khi mua máy.

## 61. Hộp thư Messenger có chủ duyệt (ONE-066 PR1, ADR-0006 D2, D3, D7) — ngoại lệ E2 (dữ liệu cá nhân + gửi ra ngoài), migration 043

- Nguồn đọc mới `facebook_messenger` → thực thể `conversations` (`biz_conversations`, ràng buộc `data_sources_messenger_shape`): `config = {page_id}`, bí mật = token Page (niêm phong bằng khóa nguồn, chỉ sync mở). Kết nối: `GET /me` phải trả đúng Page ID trước mọi lần đọc; `GET /{page}/conversations?platform=messenger` (hội thoại có tin trong 7 ngày, ≤200, 10 tin gần nhất mỗi hội thoại). Chỉ graph.facebook.com, token ở header, không theo redirect.
- Mỗi dòng: `external_id` (mã hội thoại), `customer_ref` (PSID — chỉ để trả lời; API không trả, model không thấy, không nằm trong approval/audit), `last_customer_at`, `last_page_at`, `message` (≤5 tin khách sau lần Page trả lời cuối, ≤2000 ký tự, che email/SĐT khi ghi). Không lưu tên, email, tệp đính kèm. Hội thoại nhiều hơn một người khách bị bỏ qua. Xóa khi khách không nhắn 30 ngày; nguồn bị xóa → xóa theo cơ chế purge 30 ngày.
- Agent `customer_care`: tham số `max_chats` 0–30 (mặc định 15); hội thoại chờ (khách nhắn cuối) còn ≥10 phút trong cửa sổ 24 giờ, refs `m1..mN`; nội dung chỉ gửi model khi policy có `support_message`. Báo cáo có `chats`, `chat_drafts` (`conversation_id`, `reply` ≤2000 ký tự kể cả mẫu: mẫu không vừa bị bỏ và đánh dấu cần chủ xem, `window_closes_at`), `metrics.messenger` (đang chờ, còn/quá 24 giờ). `GET /org/support` (admin) thêm `messenger_metrics` và `chats` (không có PSID).
- Gửi: `POST /org/outbound/messenger/prepare` (admin+) {report_id, draft_index, message ≤2000} → approval `outbound.facebook_message` (người đề xuất = agent; payload `op=message, conversation_id, message, connection_id, nonce, source`; TTL = tới 5 phút trước khi cửa sổ đóng). Từ chối: chưa có kết nối Facebook (409), hội thoại của Page khác (409), còn dưới 10 phút (409), đã có yêu cầu đang chờ cho hội thoại (409). Duyệt (chỉ owner): kết nối không đổi, hội thoại còn, còn trong cửa sổ, hạn mức riêng `OUTBOUND_MESSENGER_DAILY_LIMIT` (mặc định 50, tối đa 200, không tính chung với bài Facebook), chống trùng cùng nội dung cùng hội thoại 24 giờ.
- Worker (`OUTBOUND_MESSENGER_ENABLED=1` + `ONE_CHANNEL_PRIVATE_KEY`): kênh `facebook_page` mở token, `GET /me` = Page, đọc lại hội thoại (Page của nguồn = Page của kết nối, còn cửa sổ) rồi `POST /{page}/messages` JSON `{recipient:{id:PSID}, messaging_type:"RESPONSE", message:{text}}`. Mã lỗi: `channel_disabled`, `window_closed` (cả mã Graph 10/2018278), `recipient_refused` (551), `connection_changed`, `not_found`, `auth_failed`… Lỗi mơ hồ (mất kết nối, 5xx, trả về người nhận khác) → `needs_reconciliation`, không gửi lại. Bài Facebook và tin Messenger bật/tắt riêng; loại bị tắt mà đã duyệt → `failed/channel_disabled`.

## 62. Nguồn PostgreSQL chỉ đọc (ONE-067, ADR-0003 D3) — ngoại lệ E2 (kết nối tới hệ thống khách, bí mật), migration 044

- `data_sources.kind` thêm `postgres_ro`; CHECK `data_sources_postgres_ro_shape`: entity ∈ products, customers, orders, order_lines, inventory, receivables; `source_ref` NULL; luôn có bí mật (trừ khi đã xóa). Downgrade 044 từ chối khi còn nguồn loại này.
- `config` = `{host, port, database}` đúng ba khóa: host chữ thường `a-z 0-9 . _ -` (không phải `localhost`, `db`, `api`, `web`, `worker`, `sync`, `migrate`), port 1–65535, database `A-Za-z0-9_-` ≤ 63. Bí mật `role:password` (role `[a-z_][a-z0-9_]{0,62}`, mật khẩu 8–200 ký tự in được, không khoảng trắng), sealed như mọi nguồn; chính bí mật là bằng chứng sở hữu (không cần ONE_VERIFY).
- Mapping cố định = mọi trường chuẩn của entity (tên cột trong view = tên trường): products `external_id, name, code, category, unit, price, cost, status`; customers `external_id, display_name, code, segment, province`; orders `external_id, ordered_at, total, customer_external_id, status, discount, channel, campaign`; order_lines `external_id, order_external_id, quantity, unit_price, line_total, product_external_id`; inventory `external_id, quantity, product_external_id, warehouse, snapshot_at`; receivables `external_id, amount, customer_external_id, paid, due_date, status`. Cột khác trong view bị bỏ trước khi ánh xạ (không lưu SĐT, email, địa chỉ). Tiền là số nguyên đồng (numeric có phần lẻ → `bad_number`).
- Sync (`pg_source.py`): chỉ host:port trong `ONE_PG_SOURCE_HOSTS` của service sync; phân giải tên rồi từ chối loopback, link-local, multicast, địa chỉ chưa xác định và mọi địa chỉ của DB ONE (theo `SYNC_DATABASE_URL`/`SYNC_DATABASE_HOST`); nối thẳng tới địa chỉ đã kiểm (`hostaddr`). Phiên `default_transaction_read_only=on`, `statement_timeout=30s`, `idle_in_transaction_session_timeout=60s`, giao dịch READ ONLY rồi rollback. Từ chối role superuser/createrole/createdb/bypassrls/replication (`role_too_powerful`) hoặc có INSERT/UPDATE/DELETE/TRUNCATE/sở hữu bất kỳ bảng/view nào ngoài catalog (`role_can_write`). Câu duy nhất: `SELECT * FROM one_export.<entity> LIMIT 50001`, định danh cố định; > 50.000 dòng → `too_many_rows`.
- Tham chiếu (khách của đơn, sản phẩm của dòng/tồn, đơn của dòng) chỉ trỏ tới dòng cùng loại nguồn `postgres_ro` (như KiotViet/Sapo). Dòng đơn là entity riêng (`order_lines`), không đi kèm đơn. Dòng biến mất ở view bị xóa sau một lần đọc đủ tin cậy (như Excel/Sheets).
- Mã lỗi mới: `host_not_allowed`, `no_database`, `no_view`, `role_too_powerful`, `role_can_write`, `provider_timeout`, `bad_config` (cùng `provider_auth_failed`, `no_access`, `provider_unavailable`, `secret_error`, `too_many_rows`).
- Vận hành: `infra/pg-source.compose.yaml` cho riêng `sync` vào mạng Docker của hệ thống khách (biến `ONE_PG_SOURCE_NETWORK`) và đặt `SYNC_DATABASE_HOST=one-db` (alias của DB ONE chỉ trên mạng ONE) để tên `db` trùng ở hai mạng không làm sync nối nhầm.
- ONE-069 (vá review #160 L1–L3, I1): role cũng bị từ chối (`role_can_write`) khi có CREATE hoặc sở hữu schema ngoài catalog, USAGE/UPDATE trên sequence, hoặc là thành viên `pg_write_server_files`, `pg_execute_server_program`, `pg_read_server_files`, `pg_signal_backend`, `pg_write_all_data`, `pg_checkpoint`. `sslmode` mặc định: `prefer` chỉ khi địa chỉ đã kiểm nằm trong mạng IPv4 nối trực tiếp của container sync (đọc `/proc/net/route`, tức mạng Docker cùng máy), còn lại `require`; `ONE_PG_SOURCE_SSLMODE` (prefer/require/verify-ca/verify-full) ghi đè, giá trị khác bị bỏ qua. Lỗi `role "…" does not exist` → `provider_auth_failed`.

## 63. Trả lời khách tiềm năng của chính ONE theo bảng giá (ONE-057 PR2, docs/PRICING.md, ADR-0004 D1) — ngoại lệ E2 (dữ liệu cá nhân + gửi ra ngoài), không migration

- Agent `sales` ở tổ chức ONE (`ONE_HOUSE_ORG_ID`) với input `{"one_leads": true, "max_leads": 1–15 (mặc định 10)}`; tổ chức khác → task lỗi, không báo cáo. Chọn lead đang mở (new/contacted/qualified/proposal), kênh email, chưa xóa, nguồn khách tự yêu cầu liên hệ (`website_form`, `inbound_call`), đến hạn (`next_action_on` trống hoặc ≤ hôm nay), chưa có yêu cầu gửi đang chờ; địa chỉ bị Sổ đồng ý chặn (withdrawn/bounced/complained/erased, so bằng `address_hash`) bị bỏ và đếm `skipped_blocked`.
- Gói lấy từ `ledger_plans` đang bán, giá > 0; mã `<CODE>-SL` gộp thành giá khách sáng lập của gói `<CODE>`. Model chỉ thấy refs `l1..lN`/`p1..pN`, giai đoạn, nguồn, số ngày chờ, ngành (đã lọc), tên gói và ghi chú gói; nội dung yêu cầu chỉ khi policy có `lead_need` (che lại trước khi gửi). Tên doanh nghiệp, tên người, địa chỉ, giá không tới model: model viết `{contact_name}`, `{business_name}`, `{brand}`, `{plan_name}`, `{plan_price}`, `{founder_price}` (chỉ khi gói có), code điền. Không chữ số, không link; mỗi thư phải có `{contact_name}` và `{plan_name}`.
- Báo cáo `agent_reports.kind='sales'`, `report.mode='one_leads'`, `drafts[]` có `lead_id`, `plan_code`, `plan_price_minor`, `subject`, `message`. `POST /org/outbound/prepare` từ chối báo cáo này (409).
- Gửi: `POST /org/one-leads/{lead_id}/reply/prepare` (admin+, chỉ tổ chức ONE) {report_id, draft_index, subject, body} → approval `outbound.email` với `to` = địa chỉ của lead (không nhập tay), `source.lead_id`. Từ chối: bản nháp của lead khác (404), lead đóng/xóa/không phải email/nguồn không tự yêu cầu (409), địa chỉ bị chặn (409), đã có yêu cầu đang chờ cho lead (409). Khi owner duyệt: lead còn mở, cùng địa chỉ, không bị chặn; sai → 409. Audit chỉ có id, cờ sửa, số ký tự.


## 64. Việc theo quy trình (ONE-073 / C01, ADR-0007 D2, D3) — ngoại lệ E2 (migration 045, hàm SECURITY DEFINER mới)

- Bảng `cases` (RLS theo tổ chức; one_owner chỉ SELECT qua policy `case_discovery` cho hàm tìm tổ chức đến hạn): quy trình (`process_key`, `process_version` của `processes.py`), tiêu đề ≤ 200 (đã che liên hệ), trạng thái `open → done|cancelled` (không quay lại, trigger), bước hiện tại + giờ bắt đầu + hạn bước (`step_due_at`), lần kiểm dữ liệu tới (`next_check_at`), hạn tổng, phòng ban (13 khóa của `processes.DEPARTMENTS`), phụ trách (`user` là thành viên đang hoạt động operator+, hoặc `agent` đang hoạt động; kiểm bằng code), thực thể (`subject_type`, `subject_ref` ≤ 120 – mã tham chiếu, không tên/SĐT), mức leo thang 0–3, kết quả (`outcome_code`, `outcome_amount_minor`). Một Việc **mở** cho mỗi quy trình + thực thể (index duy nhất từng phần khi `subject_ref` khác rỗng; mở lần hai trả Việc đang có). Quy trình, thực thể, người tạo không sửa được (GRANT UPDATE theo cột); `version` tăng đúng 1 mỗi lần sửa; không DELETE/TRUNCATE.
- Bảng `case_events` (append-only, RLS, khóa ghép tới `cases`): `created|step|note|assign|reminder|escalate|exception|closed|cancelled|check`, bước trước/sau, người làm (`user|agent|system`), ghi chú ≤ 1000 đã che email/SĐT.
- `case_due_organizations()` (SECURITY DEFINER): tổ chức đang hoạt động có Việc mở quá hạn bước (mức < 3) hoặc tới giờ kiểm dữ liệu. `org_member_directory()` (SECURITY DEFINER, STABLE): `user_id, display_name, role, active` của thành viên **tổ chức đang đặt trong giao dịch** (không email) để hiện tên người phụ trách.
- Quy trình là code (`processes.py`): bước (phòng, mức A/A+/B/C/người, SLA, bước sau, hàm kiểm dữ liệu tùy chọn). Đợt này chỉ có quy trình `manual` "Việc giao tay" (làm → nghiệm thu → xong, hoặc nghiệm thu → làm lại). Chuyển bước chỉ sang bước khai báo trong `next`; đóng (`done`) kèm mã kết quả trong danh sách của quy trình.
- Worker (`CASES_ENABLED=1` mặc định, `0` để tắt): mỗi vòng, với từng tổ chức đến hạn, khóa từng Việc (`FOR UPDATE SKIP LOCKED`, tối đa 50/tổ chức/vòng). Bước có hàm kiểm dữ liệu → gọi trong savepoint; có kết quả → hệ thống chuyển bước/đóng (actor `system`); lỗi → ghi log mã quy trình/bước, dời lần kiểm, không dừng vòng. Quá hạn bước: lần 1 `reminder`, lần 2 `escalate` (lên CEO), lần 3 `exception` (chờ chủ, không tự động nữa); mỗi mức cho thêm 24 giờ. Chuyển bước đặt lại mức 0. Không gửi gì ra ngoài, không gọi model, không tạo approval, không chi tiền.
- API admin+ (C03 mới mở cho nhân viên): `GET /org/cases?view=open|overdue|exceptions|closed|all` (đếm, ≤ 200 Việc, người/agent giao được, quy trình mở tay được, phòng ban), `GET /org/cases/{id}` (Việc + ≤ 500 sự kiện), `POST /org/cases` (chỉ quy trình `manual_create`; hạn trong 366 ngày tới), `POST /org/cases/{id}/advance|note|assign|cancel`. Audit `case.create|step|note|assign|cancel` (người) và `case.reminder|escalate|exception` (hệ thống) chỉ chứa id, quy trình, bước, mức, số ký tự.
- Web `/cases` "Việc" (menu admin+): đếm, lọc theo nhóm, tạo Việc giao tay, trang chi tiết có dòng thời gian, chuyển bước, ghi chú, giao, hủy.

## 65. Mục tiêu tháng + KPI phòng ban (ONE-079 / C02, ADR-0007 D4) — ngoại lệ E2 (migration 046)

- Bảng `goals` (RLS theo tổ chức): tháng (ngày 1, theo múi giờ hồ sơ), khóa mục tiêu `revenue|gross_profit|overdue_debt_max`, mức (đồng, 0–10^15), ghi chú ≤ 300 (đã che email/SĐT), người đặt (thành viên), `version` tăng đúng 1 mỗi lần sửa (trigger). Một dòng / tổ chức + tháng + khóa. Không DELETE/TRUNCATE.
- Bảng `kpi_targets` (RLS): tháng, phòng, khóa KPI (`kpis.CATALOG`), chỉ tiêu (0–10^15), nguồn `formula` (CEO chia bằng công thức) hoặc `owner` (chủ tự đặt), `basis` jsonb ≤ 4 KB (quy tắc + số đầu vào, không tên khách), người đặt, `version` +1. Lần chia sau **không ghi đè** dòng `owner`. Không DELETE/TRUNCATE.
- KPI tính bằng code (`kpis.py`), không gọi model: loại `flow` (doanh thu, lãi gộp, số đơn, doanh thu khách cũ, chi phí AI) đo được mọi tháng, tháng hiện tại có lũy kế + dự phóng tuyến tính; loại `level` (Việc quá hạn, Việc chờ chủ, tin khách/khiếu nại quá hạn, mặt hàng hết kho, công nợ quá hạn và quá hạn > 30 ngày, nguồn lỗi, cờ Auditor) chỉ đo tháng hiện tại. Phòng chưa đo được (Strategy, Research, Product, Marketing, Service) ghi lý do + ticket bổ sung.
- Công thức CEO chia (dựa trên 3 tháng đủ trước tháng đang xét): doanh thu/lãi gộp/trần nợ quá hạn = mục tiêu của chủ; số đơn = mục tiêu doanh thu / giá trị đơn bình quân (làm tròn lên); doanh thu khách cũ = mục tiêu doanh thu × tỉ lệ khách cũ; chi phí AI = ngân sách tháng của tổ chức; các KPI "không để tồn" (Việc quá hạn, Việc chờ chủ, tin/khiếu nại quá hạn, nguồn lỗi, cờ Auditor) = 0.
- API: `GET /org/goals/{YYYY-MM}` admin+ (24 tháng trước đến 12 tháng tới); `POST /org/goals/{YYYY-MM}/goal|target|split` **chỉ owner** (tháng trước đến 12 tháng tới). Audit `goal.set` (khóa, mức trước/sau, số ký tự ghi chú), `kpi.target_set` (khóa, chỉ tiêu trước/sau, nguồn trước), `kpi.split` (khóa đã ghi / giữ nguyên). Không gửi gì ra ngoài, agent không đổi mục tiêu hay chỉ tiêu.
- Web `/goals` "Mục tiêu & KPI" (menu admin+): chọn tháng, mục tiêu của chủ, nút CEO chia, bảng KPI theo phòng (thực tế, dự phóng, chỉ tiêu, nguồn, trạng thái); chỉ owner thấy ô sửa.

## 66. Nhân viên người + Việc của tôi (ONE-081 / C03 PR1, ADR-0007 D7) — ngoại lệ E2 (migration 047, tài khoản người dùng mới)

- Bảng `staff_profiles` (RLS): thành viên, phòng (khóa `processes.DEPARTMENTS`, không phải `owner`), kỹ năng (≤ 10, mỗi cái ≤ 40 ký tự, bỏ trùng), sức chứa (1–100 Việc mở), người sửa, `version` +1. Một dòng / thành viên; không DELETE/TRUNCATE. Admin+ sửa qua `POST /org/staff/{user_id}`; audit `staff.profile` (phòng, sức chứa trước/sau, số kỹ năng).
- `case_events` thêm loại `accept|start|decline`, cột `due_at` (hạn bước lúc ghi) và `amount_minor` (tiền người làm ghi đã thu ở bước đó, 0–10^15).
- Quy trình: `Step.assign_to` = `creator` (vào bước này thì giao cho người tạo Việc – nghiệm thu) hoặc `last_actor` (giao lại cho người đã làm xong bước này gần nhất – làm lại); chỉ khi người đó còn là thành viên đang hoạt động operator+, nếu không giữ người cũ. Quy trình `manual`: `check` → người giao, `do` (làm lại) → người đã làm.
- "Việc của tôi" `GET /org/my/cases`, `GET /org/my/cases/{id}`, `POST /org/my/cases/{id}/accept|start|done|decline` (operator+): chỉ Việc giao cho chính người gọi (khác → 404). `done` đóng Việc ("completed") nếu bước cho phép, không thì chuyển sang bước kế đầu tiên; `decline` bắt buộc lý do, trả Việc về chưa phụ trách. Ghi chú che email/SĐT. Audit `case.accept|start|decline` và `case.step`. Không thấy dữ liệu tài chính tổng, sổ cái, chi phí AI.
- Tạo Việc với `auto_assign`: chọn nhân viên của phòng (hồ sơ + membership đang hoạt động operator+) có ít Việc mở nhất, chưa vượt sức chứa; không có ai thì để chưa phụ trách.
- KPI nhân viên `GET /org/staff/kpi/{YYYY-MM}` **chỉ owner**: số bước đã xong, đúng hạn (theo `due_at` của sự kiện), trả lại, tiền đã thu, Việc mở/quá hạn hiện tại. Tính bằng code; agent không đánh giá nhân viên. Dữ liệu người lao động: lưu theo dòng thời gian Việc (không xóa), chỉ owner xem số tổng hợp.
- Tài khoản nhân viên: `python -m staff_cli add` (vai trò bootstrap, mật khẩu gõ ẩn hai lần, argon2id; operator hoặc admin; email trùng bị từ chối); audit `staff.account_add`. Từ ONE-106 chủ tạo được trên web (mục 84).
- Web: `/my` "Việc của tôi" (menu operator+, thẻ từng Việc, nút lớn trên điện thoại), `/staff` "Nhân viên" (admin+, KPI chỉ owner), ô giao "Tự chọn nhân viên của phòng" ở trang Việc. Thông báo chỉ trên web (số việc mới trên trang). Ảnh bằng chứng để PR2.

## 67. Bản tin sáng + chốt ngày của CEO (ONE-082 / C04 PR1, ADR-0007; OPERATING-MODEL 3.1 bước 6, 11) — ngoại lệ E2 (migration 048, hàm SECURITY DEFINER mới)

- Bảng `daily_briefs` (RLS; one_owner chỉ SELECT qua policy `brief_discovery` cho hàm tìm tổ chức đến hạn): ngày (giờ VN), loại `morning|evening`, `document` jsonb ≤ 64 KB, giờ lập. Một bản / tổ chức / ngày / loại; **không UPDATE/DELETE/TRUNCATE** (lưu đúng điều công ty biết lúc đó). one_app chỉ SELECT, INSERT.
- `brief_due_organizations(kind)` (SECURITY DEFINER): tổ chức đang hoạt động đã tới giờ (sáng 07:45, chiều 17:30 giờ VN) mà chưa có bản hôm nay.
- Nội dung tính bằng code (`briefing.py`, không gọi model): sáng = 3 số chính (doanh thu, công nợ quá hạn, Việc quá hạn) so mục tiêu tháng (`kpis.build`), KPI đang chậm, Việc chờ chủ (mức 3), Việc đã báo CEO (mức 2), Việc quá hạn khác, Việc chưa phụ trách (mỗi danh sách ≤ 20: id, tiêu đề, phòng, tên người/agent phụ trách, hạn bước), số Việc còn hạn trong hôm nay theo người/phòng, số chờ duyệt, ≤ 5 câu "Nên làm" cố định theo luật. Chiều = Việc xong (và trễ theo `case_events.due_at`), bước đã chuyển, trả lại, mới, hủy trong ngày; còn quá hạn; danh sách tồn cho mai (≤ 20). Không tên/SĐT khách ngoài tiêu đề Việc (đã che liên hệ khi tạo).
- Worker (`BRIEFS_ENABLED=1` mặc định, `0` để tắt): mỗi vòng, với từng loại và tổ chức đến hạn, tính trong snapshot chỉ đọc rồi ghi `ON CONFLICT DO NOTHING`. Lỗi một tổ chức không dừng vòng.
- API admin+: `GET /org/briefs?kind=&day=` (bản đã lưu mới nhất hoặc của ngày đó + ≤ 14 ngày có bản), `GET /org/briefs/live/{kind}` (tính lúc này, không lưu). Không gửi gì ra ngoài.
- Web: `/brief` "Bản tin" (menu admin+, chỉ đọc), khung "Bản tin sáng" trên trang chủ (admin+).

## 68. CEO tóm tắt bản tin, giao việc cho mọi phòng, lọc ngoại lệ (ONE-083 / C04 PR2, ADR-0007) — E2 (migration 049)

- `agent_reports.kind` thêm `ceo_brief`. Task CEO với input `{"brief": "morning"|"evening"}` (không kèm `goal`): lấy bản tin đã lưu hôm nay (chưa có thì tính từ snapshot, không lưu), đưa model **chỉ** số đếm Việc/chờ duyệt, 3 số chính và KPI chậm (khóa, tên, đơn vị, thực tế/dự phóng/chỉ tiêu, kể cả số tiền VND tổng hợp), câu/khóa "Nên làm" và số Việc trong ngày theo phòng; **không** tiêu đề Việc, không tên người hay khách. Model trả `headline` ≤ 200, `summary` ≤ 1.200, ≤ 3 `focus` (khóa phải thuộc khóa "Nên làm" hoặc KPI chậm của chính bản tin, không lặp, lý do ≤ 300). Chữ của model **không có chữ số, giá, phần trăm, link** (`agent_store.plain`); sai thì sửa 1 lần rồi lỗi, không lưu gì. Báo cáo lưu `brief_kind`, `brief_day`, `brief_stored`, chữ của model và nhãn hành động lấy từ code.
- Quyền: báo cáo `ceo_brief` thuộc `ADMIN_ONLY_REPORT_KINDS` (viewer/operator không thấy qua `GET /org/tasks/{id}/reports`); tạo task CEO có `brief` cần admin+ (403 cho operator), cùng mức với `/org/briefs`.
- `GET /org/briefs` trả thêm `summary` (bản tóm tắt mới nhất của đúng ngày/loại, hoặc null). Web `/brief` hiện khung "CEO tóm tắt" ghi rõ do AI viết, số liệu bên dưới vẫn từ code. Lịch chạy: CEO nhận `brief` (mẫu "CEO tóm tắt bản tin sáng" 08:00 hằng ngày); trang Giao việc có ô chọn "Việc của CEO".
- `ceo_agent.SUBTASK_ROLES` mở cho 10 phòng (trừ CEO): research, finance, auditor, sales, customer_care, marketing, operations, strategy, product, engineering. Mô tả việc con ≤ 500 ký tự (research ≤ 2.000) và được đặt vào đúng ô chữ mà parser của phòng đó đọc (`question`/`note`/`focus`); Finance/Auditor nhận thêm 30 ngày gần nhất (đến hôm qua). Việc con vẫn chỉ tạo sau khi admin/owner duyệt từng cái; các agent vẫn chỉ soạn nháp, gửi ra ngoài vẫn cần chủ duyệt riêng.
- Web Chờ duyệt (admin+): chip "Ngoại lệ: Việc chờ chủ (n)" (`/approvals?type=exceptions`) liệt kê Việc mức 3 từ `GET /org/cases?view=exceptions`, mỗi thẻ dẫn tới trang Việc; không có nút quyết ở đây.

## 69. Thu nợ theo quy trình P6 (ONE-084 / C05, ADR-0007) — E2 (migration 050, hàm SECURITY DEFINER mới)

- `collection_due_organizations()` (SECURITY DEFINER, chỉ đọc `data_sources` qua policy `sync_discovery`): tổ chức đang hoạt động có nguồn công nợ (`entity = receivables`) đang chạy. Không bảng mới.
- Worker (`COLLECTIONS_ENABLED=1` mặc định, cần `CASES_ENABLED=1`): trong transaction của từng tổ chức, mở **một Việc "Thu nợ"** (process `collect`, `subject_type = receivable`, `subject_ref` = id khoản nợ) cho mỗi khoản còn nợ, không hủy, có hạn ≤ hôm nay (múi giờ Hồ sơ), từ nguồn còn sống, **chưa từng có Việc**. Việc đã hủy hay chủ đã quyết thì không mở lại. Tối đa 50 Việc / tổ chức / vòng. Tiêu đề: tên khách (đã che SĐT/email, ≤ 80 ký tự), số còn nợ, ngày hạn. Giao người phòng Tài chính ít việc nhất (nếu có hồ sơ nhân viên).
- Các bước: nhắc lần 1 (người) → chờ 3 ngày → nhắc lần 2 (người) → chờ 4 ngày → gọi khách (Bán hàng; ghi **lời hứa trả**: ngày ≤ 60 ngày tới, số tiền tùy chọn) → chờ tới hết ngày hứa → nhắc lần 3 → **chủ quyết** (gọi tiếp hoặc đóng với kết quả `paid`, `partly_paid`, `stop_credit`, `write_off`, `legal`, `not_needed`). Ở mọi bước, kiểm tra dữ liệu mỗi giờ: nguồn ghi đã thu đủ → đóng `paid`; khoản bị hủy hoặc không còn trong nguồn → đóng `not_needed`. Kiểm tra dữ liệu được phép đóng Việc ở bất kỳ bước nào; nhân viên bấm "Xong" chỉ chuyển sang bước sau, không đóng; ở bước chờ (mức A có kiểm tra) nhân viên không bấm "Xong" được (409), chỉ admin chuyển tay. Việc đã đóng của người khác trả 404.
- Lời hứa: `POST /org/my/cases/{id}/promise` (người đang phụ trách) và `POST /org/cases/{id}/promise` (admin+), chỉ ở bước có `promise_to`; ghi một sự kiện bước, số tiền hứa nằm trong ghi chú (đã che liên hệ), **không** ghi vào `amount_minor` (KPI "đã thu" chỉ cộng tiền thật), hạn bước = 23:59:59 ngày hứa (giờ VN).
- ONE **không gửi gì** cho khách, không gọi model, không ghi ngược phần mềm nguồn: nhân viên tự nhắc/gọi rồi bấm trong ONE. Nhân viên được giao chỉ thấy tên khách và số tiền của Việc mình.

## 70. Khách đến hạn mua lại theo quy trình P1 (ONE-085 / C06 PR1, ADR-0007) — E2 (migration 051, hàm SECURITY DEFINER mới)

- `source_organizations(source_entity text)` (SECURITY DEFINER, chỉ đọc `data_sources` qua policy `sync_discovery`): tổ chức đang hoạt động có nguồn đang chạy cho thực thể đó. Không bảng mới. Downgrade bị từ chối khi còn Việc `repurchase`.
- Worker (`REPURCHASE_ENABLED=1` mặc định, cần `CASES_ENABLED=1`, mỗi giờ): trong transaction của từng tổ chức, đoán chu kỳ mua của từng khách từ lịch sử đơn (cùng cách Sales `classify`), chọn khách **đến hạn** hoặc **sắp đến hạn (≤ 7 ngày)**, bỏ khách đang có Việc mở hoặc có Việc tạo trong 30 ngày qua; ưu tiên khách mua nhiều; tối đa 10 Việc mới / vòng và 30 Việc mở / tổ chức. Process `repurchase`, `subject_type = customer`. Tiêu đề: tên khách (đã che SĐT/email), chu kỳ, ngày đến hạn, tổng đã mua. Giao người phòng Bán hàng ít việc nhất.
- Các bước: liên hệ (người, 24 giờ) → chờ khách trả lời 2 ngày → nhắc lại (người) → chờ 3 ngày → gọi khách (người, 48 giờ). Mỗi giờ kiểm tra: có đơn mới không hủy của khách từ lúc mở Việc → đóng `ordered` kèm giá trị đơn.
- Bước có `staff_outcomes`: nhân viên đóng Việc bằng "Xong" kèm kết quả (`no_need`, `bought_elsewhere`, `price`, `not_reached`) và **bắt buộc ghi lý do**, không kèm số tiền; kết quả ngoài danh sách của bước, thiếu lý do hay có số tiền → 422. Bước không có danh sách thì "Xong" chỉ chuyển bước như cũ.
- ONE **không gửi gì** cho khách, không gọi model, không ghi ngược phần mềm nguồn. Nhân viên được giao chỉ thấy tên khách của Việc mình.
- Vá kèm (từ review #194): ghi chú lời hứa không đổi dấu phẩy trong câu; `POST /org/my/cases/{id}/{action}` trả 404 cho Việc của người khác.

## 71. Báo giá → chốt đơn theo quy trình P2 (ONE-086 / C06 PR2, ADR-0007) — E2 (migration 052, bảng mới)

- Bảng `case_quotes` (RLS theo tổ chức, chỉ thêm: `one_app` có SELECT, INSERT; không sửa/xóa): mỗi lần nhập báo giá cho một Việc là một phiên bản: dòng hàng (sản phẩm, mã, tên, số lượng, đơn giá, giá niêm yết và giá vốn lúc đó, tồn kho, cờ), tổng, giá vốn, lãi gộp (phần vạn), cờ, hướng đi (`approve` | `owner_price` | `owner` = giá chủ chốt), người nhập. Downgrade bị từ chối khi còn báo giá hoặc Việc `quote`.
- Process `quote` (`manual_create`, `staff_create`): nhập báo giá (người, 2 giờ; chỉ chuyển bước khi nhập báo giá, "Xong" → 409) → **chủ quyết giá** (C) hoặc **chủ duyệt** (B) → gửi báo giá (về đúng người đã soạn, họ tự gửi khách) → chờ 2 ngày → nhắc → chờ 3 ngày → gọi (đóng "không mua" kèm lý do như §70). Mỗi giờ kiểm tra: khách có đơn mới từ lúc mở Việc → đóng `ordered`. Việc không gắn khách (khách mới chưa có mã) không tự đóng. Chủ có thể trả về bước nhập để người soạn sửa, hoặc tự ghi giá đã chốt ở bước chủ quyết giá/chủ duyệt (`POST /org/cases/{id}/quote`): lưu phiên bản `owner` rồi chuyển thẳng sang gửi báo giá. Ghi chú sự kiện chỉ có số dòng và tổng, không có lãi gộp hay giá vốn (người phụ trách đọc được dòng thời gian).
- Định giá bằng code theo dữ liệu đồng bộ (sản phẩm theo id hoặc mã, nguồn còn sống): về chủ quyết giá (C) khi có dòng dưới giá niêm yết, lãi gộp dưới 10%, chưa có giá vốn, hoặc khách chưa từng mua mà tổng > 20.000.000 đ. Thiếu tồn kho chỉ là cờ thông tin. 1–20 dòng, số lượng 0–100.000.
- API: `POST /org/my/cases` (operator+, mở Việc báo giá cho chính mình, khách theo **mã khách** trong phần mềm bán hàng, không có danh sách khách; một Việc báo giá mở / khách, trùng → 409; mã sai → 422, nên nhân viên biết được một mã khách có tồn tại hay đang có báo giá mở, nhưng không thấy tên); `GET /org/my/products` (operator+, mã, tên, giá niêm yết; không giá vốn); `POST /org/my/cases/{id}/quote` (người được giao) và `POST /org/cases/{id}/quote` (admin+); `POST /org/cases` nhận `customer_code` chỉ với process `quote`. Nhân viên thấy báo giá và cờ, **không** thấy giá vốn, lãi gộp; chủ/admin thấy đủ ở trang Việc.
- ONE **không gửi gì** cho khách, không gọi model, không tạo đơn trong phần mềm nguồn.

## 72. Mực định kỳ theo quy trình P5 (ONE-087 / C07, ADR-0007) — E2 (migration 053, bảng mới)

> **Đã bỏ (ONE-094, Founder quyết 10/12/2026 21:54 giờ VN):** mực định kỳ là nghiệp vụ riêng của Thành Đức, không phải tính năng bán hàng chung của ONE. Đã gỡ API `/org/recurring-plans`, trang `/plans`, lượt worker (biến `RECURRING_ENABLED` không còn). Giữ bảng `recurring_plans` và dữ liệu (không migration xóa) và định nghĩa quy trình `ink` để Việc mở trước đó vẫn tự đóng. P1 (mua lại) không còn bỏ qua khách có gói. Thay bằng Tiến độ hợp đồng (5 mẫu, có mẫu dịch vụ định kỳ) và Doanh thu tháng, làm ở ticket sau.


- Bảng `recurring_plans` (RLS theo tổ chức, không xóa, cập nhật có `version`): một dòng / khách × sản phẩm: chu kỳ (3–365 ngày), số lượng mỗi kỳ, lần mua cuối, kỳ tới, số ngày đã mua, độ lệch khoảng cách (%), trạng thái `suggested` | `active` | `paused` | `dismissed`, nguồn chu kỳ `inferred` | `owner`, người sửa cuối. Downgrade bị từ chối khi còn gói hoặc Việc `ink`.
- Đoán (worker mỗi giờ, `RECURRING_ENABLED=1` mặc định, cần `CASES_ENABLED=1`; tổ chức có nguồn `order_lines` đang chạy qua `source_organizations`): từ dòng đơn 730 ngày (đơn không hủy, nguồn còn sống), mỗi cặp khách × sản phẩm có ≥ 3 ngày mua, trung vị khoảng cách 7–180 ngày, độ lệch tuyệt đối trung vị ≤ 50% trung vị, lần mua cuối chưa quá 2 chu kỳ → tạo gói **đề xuất**. Mỗi lượt cập nhật lần mua cuối, kỳ tới (= lần cuối + chu kỳ), số lần, số lượng; chu kỳ chỉ đổi theo dữ liệu khi chủ chưa tự đặt. Gói đã bỏ không đề xuất lại.
- **Chủ xác nhận từng gói** (Founder chọn trên thẻ quyết định 10/12/2026 10:26 giờ VN): chỉ gói `active` mới mở Việc. `GET /org/recurring-plans?status=` (admin+, có tên khách và sản phẩm), `POST /org/recurring-plans/{id}` {status `active`|`paused`|`dismissed`, `cycle_days`} (admin+; đặt chu kỳ → nguồn `owner`, kỳ tới tính lại), `POST /org/recurring-plans/infer` (admin+, đoán ngay). Audit chỉ ghi id, trạng thái, chu kỳ. Web `/plans` (menu Kinh doanh).
- Việc "Giao mực" (process `ink`, `subject_type = plan`): gói `active` có kỳ tới ≤ hôm nay + 3 ngày, lần mua cuối chưa quá 3 chu kỳ (khách đã ngưng thì thôi mở), không có Việc đang mở, không có Việc tạo trong max(7, chu kỳ/2) ngày qua; tối đa 20 Việc mới / lượt, 60 Việc mở. Giao người phòng Dịch vụ kỹ thuật ít việc nhất. Tiêu đề: tên khách (đã che SĐT/email), tên mực, số lượng, chu kỳ, ngày đến hạn. Bước: gọi khách xác nhận (người, 24 giờ; đóng bằng `no_need`/`bought_elsewhere`/`not_reached` kèm lý do) → giao và tạo đơn trong phần mềm bán hàng (người, 48 giờ) → chờ đơn 2 ngày → **chủ xem** (C) nếu vẫn chưa có đơn. Mỗi giờ kiểm tra: khách có đơn không hủy chứa đúng sản phẩm từ 1 ngày trước lúc mở Việc → đóng `delivered` kèm tiền dòng hàng; gói bị tạm dừng/bỏ (không còn `active`) → đóng `not_needed`.
- Khách có gói `active` không được mở Việc "Mời mua lại" (§70) nữa.
- ONE **không gửi gì** cho khách, không gọi model, không ghi ngược phần mềm nguồn. Bước P5 4 (báo lịch giao), 6 (thu tiền → P6), 7 (đề xuất đổi gói), 8 (gia hạn hợp đồng) chưa làm.

## 73. Thu tiền khách của chính ONE (ONE-089, kế hoạch "Quy trình của chính công ty ONE" O2) — E2 (tiền, không migration)

- Chỉ chạy trong tổ chức ONE (`ONE_HOUSE_ORG_ID`); worker mỗi giờ, `ONE_BILLING_ENABLED=1` mặc định, cần `CASES_ENABLED=1`. Không bảng mới: dùng sổ cái (§38) và Việc (`cases`).
- **Hóa đơn nháp đầu tháng** (process `one_bill`, `subject_type = ledger_month`, `subject_ref = YYYY-MM`): ngày 1–5 theo giờ VN, nếu tháng chưa có Việc này → tạo nháp cho mỗi đăng ký có phí đang chạy trong tháng (cùng quy tắc nút "Lập từ đăng ký"), ngày lập = hôm nay, hạn = +7 ngày, người tạo = chủ đầu tiên của tổ chức ONE; mở một Việc cho chủ "Phát hành hóa đơn tháng" (mức C, 3 ngày). Mỗi tháng một lần: nháp chủ hủy không bị lập lại; đăng ký thêm sau đó chủ tự bấm nút. Việc tự đóng (`issued`) khi tháng không còn nháp. Tháng không có gói nào → Việc đóng ngay. Audit `ledger.invoice.auto_draft` (tháng, số nháp).
- **Thu tiền** (process `one_collect`, `subject_type = ledger_invoice`): hóa đơn đã phát hành, còn nợ, quá hạn ≥ 3 ngày → một Việc / hóa đơn mãi mãi. Bước: nhắc lần 1 (Tài chính, 24 giờ) → chờ 4 ngày → nhắc lần 2 (CSKH, 24 giờ) → chờ 7 ngày → **chủ quyết** (C, 72 giờ: gia hạn, tạm ngưng dịch vụ, xóa nợ). Mỗi giờ kiểm sổ cái: thu đủ (ghi tay hoặc khớp chuyển khoản) → `paid`; hóa đơn hủy → `not_needed`. Không có nhân viên Tài chính → giao chủ.
- ONE **không gửi gì**, không phát hành hóa đơn, không ghi khoản thu, không tạm ngưng khách: người làm, chủ duyệt.

## 74. Mỗi lead của ONE một Việc (ONE-090, kế hoạch O1) — E2 (không migration)

- Chỉ tổ chức ONE; cùng lượt worker và cờ `ONE_BILLING_ENABLED` với §73. Lead đang mở (`new`…`proposal`, chưa xóa dữ liệu) chưa có Việc → mở một Việc "Lead <tên doanh nghiệp>" (process `one_lead`, `subject_type = one_lead`), giao người phòng Bán hàng ít việc nhất, không có thì chủ. Tiêu đề chỉ có tên doanh nghiệp (không email/SĐT/nhu cầu). Mỗi lead một Việc mãi mãi.
- Bước theo giai đoạn lead: `new` → trả lời trong 24 giờ, `contacted` → hẹn và làm demo (3 ngày), `qualified` → gửi báo giá (2 ngày), `proposal` → chờ trả lời rồi gọi chốt (3 ngày). Lead mở Việc khi đã ở giai đoạn sau thì Việc bắt đầu ở bước đó. Mỗi giờ kiểm: giai đoạn tiến → Việc nhảy bước; `won` → đóng `won`; `lost` → `lost`; dữ liệu lead bị xóa → `not_needed`. Quá hạn được nhắc/báo theo bộ máy Việc.
- Không gửi gì: thư cho lead vẫn soạn và duyệt ở trang Lead (§63).

## 75. Bản tin sáng có số của chính ONE (ONE-091, kế hoạch O6) — E2 (không migration)

- Chỉ khi tổ chức là tổ chức ONE (`ONE_HOUSE_ORG_ID`), bản tin sáng (§67, lưu và "Số liệu lúc này") có thêm khối `one`: tháng, doanh thu định kỳ (tổng giá tháng các đăng ký đang chạy), số khách trả phí / miễn phí, số đã thu cho kỳ tháng này (chỉ hóa đơn lập từ đăng ký, có kỳ tháng; hóa đơn lập tay không tính), số và tiền hóa đơn nháp, hóa đơn đã phát hành quá hạn còn nợ từ 1 ngày (số, tiền còn lại; Việc thu tiền §73 mở sau 3 ngày), lead đang mở, lead mới quá 24 giờ, lead mới 7 ngày, lead chốt trong tháng. Chỉ số đếm và tổng tiền, không tên khách, không địa chỉ liên hệ. Tổ chức khác: `one = null`.
- Việc nên làm thêm 3 câu cố định (ưu tiên sau "Chờ chủ" và "Đã báo CEO"): lead mới quá 24 giờ, hóa đơn khách ONE quá hạn, hóa đơn nháp chưa phát hành. Web `/brief` thêm bảng "Công ty ONE".

## 76. Doanh thu tháng: tăng giảm và kế hoạch tháng sau (ONE-095) — E2 (chỉ đọc, không migration)

- Founder yêu cầu 10/12/2026 21:54 giờ VN, thay cho mục mực định kỳ ở phòng Kinh doanh. Áp dụng cho mọi khách của ONE.
- `GET /org/revenue?month=YYYY-MM` (admin+, mặc định tháng hiện tại theo múi giờ hồ sơ, xem lùi 24 tháng, không xem tháng tương lai). Tính bằng code trong snapshot của tổ chức, không gọi model, không ghi gì:
  - 12 tháng tới tháng chọn: doanh thu, số đơn, số khách (đơn không hủy, nguồn còn sống). Tháng đang chạy tính tới hôm nay.
  - So sánh: tháng đang chạy so với **cùng số ngày** tháng trước; tháng đã qua so với cả tháng trước.
  - Khách và sản phẩm thay đổi nhiều nhất (5 tăng, 5 giảm). Tên khách được làm sạch như Sales (`_display`, 80 ký tự).
  - Chỉ tháng đang chạy: 3 gợi ý mục tiêu doanh thu tháng sau, làm tròn 100.000 đ. Giữ trung bình 3 tháng đủ gần nhất; tăng 10%; bằng tháng cao nhất 11 tháng qua. Kèm mục tiêu đã đặt (nếu có).
- Web `/revenue` (menu Kinh doanh). Chủ bấm "Đặt mục tiêu này" thì gửi qua `/actions/goals` → `POST /org/goals/{tháng sau}/goal` (owner, đã có từ ONE-079). Trang này không tự đặt gì.

## 77. Hợp đồng với khách: 5 mẫu, lịch giao/thu, tiến độ (ONE-096) — E2 (migration 054, bảng mới)

- Founder yêu cầu 10/12/2026 21:54 giờ VN ("theo dõi tiến độ hợp đồng", "lấy mẫu một số hợp đồng hay dùng"). Áp dụng cho mọi khách của ONE. Phần mềm bán hàng thường không có hợp đồng nên người dùng nhập trên web. Nhập Excel làm sau.
- Bảng `contracts` (RLS theo tổ chức, không xóa, cập nhật có `version`): loại `sale` (mua bán một lần) | `framework` (khung, giá trị cam kết) | `service` (dịch vụ định kỳ) | `rental` (cho thuê) | `project` (dự án theo mốc), số và tên hợp đồng, khách (`customer_id` nếu nhập mã khách có trong dữ liệu đồng bộ, hoặc tên tự ghi), giá trị, ngày ký, bắt đầu, hết hạn, trạng thái `active` | `done` | `cancelled`, ghi chú.
- Bảng `contract_items`: hạng mục `delivery` | `payment` | `milestone`, nội dung, hạn, số tiền, ngày xong, người đánh dấu. Với `service`/`rental`, lịch tạo theo số kỳ và số tháng mỗi kỳ (1–60 kỳ, 1–12 tháng). Giá trị chia đều, phần dư cộng vào kỳ cuối, ngày cuối tháng được giữ. Dịch vụ có thêm một hạng mục "thực hiện" mỗi kỳ.
- Tiến độ tính bằng code, chỉ đọc: số hạng mục giao/làm đã xong, đã thu, còn thu, hạng mục trễ hạn. Với `framework`: cộng đơn không hủy của khách từ ngày bắt đầu tới hôm nay (hoặc tới ngày hết hạn) so với cam kết, và mức lẽ ra đạt theo số ngày đã qua.
- Cảnh báo (chỉ hợp đồng đang chạy): có hạng mục trễ hạn; hết hạn trong 30 ngày (cơ hội gia hạn); hợp đồng khung dưới 80% mức lẽ ra đạt.
- API (admin+): `GET /org/contracts?status=active|done|cancelled|all`, `POST /org/contracts`, `POST /org/contracts/{id}` {status, note, ends_on}, `POST /org/contracts/{id}/items`, `POST /org/contracts/{id}/items/{item}/done` {done}. Audit chỉ ghi id, loại, số tiền, số hạng mục; không ghi tên khách, nội dung hay ghi chú. Web `/contracts` (menu Kinh doanh).
- ONE-097 (review #216): mốc có số tiền được tính vào tiền phải thu và đã thu (dự án thu tiền theo mốc). Hợp đồng đã xong hoặc đã hủy không đánh dấu hay thêm hạng mục được nữa (409).
- Không gửi gì ra ngoài, không ghi ngược về nguồn.

## 78. Khách hỏi của mọi tổ chức, gắn nguồn, Việc trả lời trong 5 phút (ONE-098) — E2 (migration 055, bảng mới)

- Founder chốt định vị 11/12/2026 08:40 giờ VN: ONE là phòng kinh doanh thuê ngoài, tính tiền theo khách mới có đơn. Đây là việc 1 của lộ trình. Áp dụng cho mọi khách của ONE (không chỉ tổ chức ONE; phễu riêng của ONE vẫn là `one_leads` §57).
- Bảng `inquiries` (RLS theo tổ chức, không xóa, cập nhật có `version`): tên (che email/SĐT), `phone` (chuẩn hóa `0…`, 10–11 số, nhận cả máy bàn), `tax_code` (10 số hoặc 10-3), `source` (`phone_call`, `zalo`, `facebook`, `website`, `google_maps`, `google_ads`, `walk_in`, `referral`, `field_visit`, `other`), chi tiết nguồn, nhu cầu (che email/SĐT), `stage` `new` → `replied` → `quoted` → `won`, hoặc `lost` có lý do; chỉ tiến, `won`/`lost` là cuối. `first_reply_at` ghi một lần ở lần chuyển đầu tiên khỏi `new` (kể cả `lost`). Cần SĐT hoặc MST (để gọi lại và để ghép đơn đầu ở ONE-099).
- Ghi khách hỏi mở ngay (cùng giao dịch) Việc process `inquiry` (`subject_type = inquiry`): bước `reply` hạn = 5 phút giờ làm việc (T2–T7 7:30–18:00 giờ VN; ngoài giờ tính từ lúc mở cửa kế tiếp), quá hạn nhắc rồi mỗi 10 phút lên một bậc (`Step.grace`, mặc định vẫn 24 giờ cho các process khác); bước `follow` 2 ngày. Việc theo giai đoạn: đã trả lời/báo giá → `follow`; `won`/`lost` → đóng cùng kết quả. Hai bước có `form = inquiry`: nhân viên không bấm "Xong" được, phải đổi giai đoạn khách hỏi. Đổi giai đoạn qua API cập nhật Việc ngay; kiểm dữ liệu mỗi phút (bước reply) / mỗi giờ (bước follow) bắt các thay đổi khác.
- API: `POST /org/inquiries` (operator+), `GET /org/inquiries?stage=&source=` (admin+, kèm SĐT/MST và tổng hợp 30 ngày theo nguồn: khách hỏi, đã trả lời, đúng 5 phút, trung vị phút trả lời tính từ lúc mở cửa, chốt, không mua), `GET /org/my/inquiries` (operator+, chỉ khách hỏi có Việc giao cho mình, đang mở hoặc đóng trong 7 ngày, kèm SĐT để gọi lại), `POST /org/inquiries/{id}/stage` (admin+, hoặc người được giao Việc; người khác 404).
- Mức R: SĐT, MST chỉ admin+ và người được giao Việc thấy; không gửi model; audit chỉ ghi id, nguồn, giai đoạn, có SĐT/MST hay không. Tiêu đề Việc là "Khách hỏi: <tên đã che>".
- Web: trang `/inquiries` (menu Kinh doanh, admin+): form ghi, bảng theo nguồn, danh sách và nút giai đoạn. `/my`: nút "Ghi khách hỏi", thẻ Việc khách hỏi hiện SĐT, MST, nhu cầu và nút giai đoạn.
- Chưa có: form công khai/nhận tự động từ Messenger, Zalo, website (PR sau); thông báo đẩy ra điện thoại nhân viên (nhân viên mở trang Việc của tôi). Không gửi gì ra ngoài.

## 79. Ghép khách hỏi với đơn đầu tiên trong phần mềm bán hàng, khách mới theo nguồn (ONE-099) — E2 (migration 056, dữ liệu cá nhân dạng băm)

- Việc 2 của lộ trình 11/12/2026. Đây là căn cứ để đếm "khách mới có đơn đầu", cơ sở tính phí theo khách mới.
- Thay đổi ADR-0003 điểm 1 (Founder chọn ghép theo SĐT/MST ngày 11/12/2026, ghi ở mục "Sửa đổi điểm 1" của ADR): khách hàng đồng bộ vẫn không có SĐT, email, địa chỉ. Riêng SĐT và MST được đọc từ nguồn chỉ để tính mã băm có khóa (`match_keys.digest`: HMAC-SHA256 với `ONE_CONTACT_HASH_KEY`, thông điệp `match:<id tổ chức>:phone:` / `match:<id tổ chức>:tax:` + số chuẩn hóa như §78; cùng một số có mã khác nhau ở mỗi tổ chức). Số gốc không lưu. Cột mới `biz_customers.phone_hash`, `tax_hash` (32 byte). Số sai định dạng thì không có mã, không phải lỗi dòng. Không có khóa thì không băm, không ghép.
- Nguồn: KiotViet (`contactNumber`, `taxCode`), Sapo (`phone`, thêm vào `fields`), Excel/Google Sheets/PostgreSQL chỉ đọc (trường tùy chọn `phone`, `tax_code` của khách hàng). Dịch vụ sync nhận thêm `ONE_CONTACT_HASH_KEY`.
- Worker mỗi 10 phút (`INQUIRY_MATCH_ENABLED`, mặc định bật, chỉ tổ chức có nguồn đơn hàng): khách hỏi chưa ghép, nhận trong 60 ngày → khách hàng (nguồn còn sống) cùng mã băm SĐT hoặc MST → đơn sớm nhất không hủy của các khách đó từ 1 ngày trước lúc ghi khách hỏi. Ghi một lần (trigger chặn sửa): thời điểm, ghép bằng gì, khách, tên khách đã che SĐT/email, đơn, ngày đơn, tổng đơn, `customer_was_new` (không có đơn không hủy nào trước mốc đó). Khách hỏi đang mở chuyển `won` (`first_reply_at` nếu trống = ngày đơn, không sớm hơn lúc nhận). Việc đóng `won` với số tiền đơn đầu. Khách hỏi `lost` giữ nguyên giai đoạn nhưng vẫn được ghép. **Mỗi khách mới chỉ tính một lần** (review #222 M1): khách hỏi sớm nhất được ghép với một khách/đơn đầu có `counted_new = true`; khách hỏi sau của cùng khách (gọi rồi nhắn Zalo) hoặc cùng đơn đầu vẫn đóng `won` nhưng `counted_new = false`. Hai chỉ mục duy nhất (tổ chức, đơn đầu) và (tổ chức, khách) với `counted_new` giữ điều này ngay trong DB.
- `GET /org/inquiries/new-customers?month=YYYY-MM` (admin+, mặc định tháng này, lùi tối đa 24 tháng): khách mới có đơn đầu trong tháng qua khách hỏi theo nguồn (chỉ khách hỏi `counted_new`: số khách, tổng đơn đầu), số khách hỏi lặp không tính thêm (`repeat_inquiries`), khách cũ quay lại qua khách hỏi, và tổng khách trong phần mềm bán hàng có đơn đầu tiên trong tháng (gồm khách không qua khách hỏi). Ngày theo giờ VN. `matching` = có khóa băm hay không.
- Web `/inquiries`: bảng "Khách mới tháng này", mỗi khách hỏi đã ghép hiện ngày và tiền đơn đầu, khách mới hay cũ. Form nguồn Excel/Sheets thêm cột SĐT, MST (ghi rõ chỉ để ghép, không lưu số).
- Audit `inquiry.match`: chỉ id, ghép bằng gì, khách mới hay không, có được tính không, giai đoạn trước. Không gửi gì ra ngoài, không ghi ngược về nguồn.
- Nguồn PostgreSQL chỉ đọc, KiotViet, Sapo tạo trước ONE-099 vẫn đọc `phone`/`tax_code`: sync dùng mapping đã lưu cộng các trường hiện hành của bộ kết nối đó (`sync.effective_mapping`), không cần tạo lại nguồn. Nguồn Excel/Google Sheets giữ đúng mapping chủ đã chọn.

## 80. Doanh nghiệp quanh khu vực → Việc gọi/ghé (ONE-100) — E2 (migration 057, bảng mới)

- Việc 3 của lộ trình 11/12/2026. Chủ dán danh sách doanh nghiệp (DN mới thành lập, danh sách tự lập từ Google Maps, danh bạ khác); ONE không tự đọc trang web hay API nào, không gọi, không gửi gì.
- Bảng `prospects` (RLS theo tổ chức, không xóa, cập nhật có `version`): tên, `phone`, `tax_code` (chuẩn hóa như §78, cần ít nhất một), địa chỉ, quận/huyện, ngành, `list_kind` (`new_business` | `google_maps` | `other`), tên danh sách, ngày đăng ký, `status` (`new` → `contacting` → `interested` | `not_interested` | `unreachable` | `customer`; ba trạng thái `interested`, `not_interested`, `customer` là cuối, trigger chặn quay lại), `status_note` (che SĐT/email), `inquiry_id`. Duy nhất theo (tổ chức, SĐT) và (tổ chức, MST): dán lại không tạo trùng. Nguồn khách hỏi thêm giá trị `new_business`.
- Worker mỗi 15 phút (`PROSPECTS_ENABLED`, chỉ tổ chức có doanh nghiệp đang chờ, hàm `prospect_due_organizations()` SECURITY DEFINER): mở tối đa 10 Việc/ngày (ngày VN) và 20 Việc đang mở, process `prospect` bước `contact` "Gọi hoặc ghé doanh nghiệp, ghi kết quả" hạn 2 ngày, giao nhân viên Bán hàng ít việc nhất (không có thì chủ). Thứ tự: quận có nhiều doanh nghiệp chờ nhất trước (một vòng ghé cùng khu), rồi DN đăng ký mới nhất. DN đã có trong phần mềm bán hàng (trùng mã băm SĐT/MST §79, nguồn còn sống) được đánh dấu `customer` và bỏ qua. DN đang `contacting` mà Việc đã bị hủy (không còn Việc mở) được đưa về `new` ở lượt sau để xếp lại hàng chờ. Hàm tìm tổ chức đọc bảng qua policy `prospect_discovery` (chỉ SELECT, cho `one_owner`).
- Kết quả: `interested` → tạo khách hỏi (§78) nguồn theo loại danh sách, giao cho chính người đó, đã ở giai đoạn "Đã trả lời"; từ đó đi tiếp phễu và được ghép đơn đầu như §79. Khách hỏi này là gọi ra, không phải khách tự hỏi: vẫn tính vào số khách hỏi/chốt/khách mới, nhưng không tính vào chỉ số trả lời 5 phút (`outbound` trong tổng hợp). Audit `inquiry.create` ghi như khi tạo từ trang Khách hỏi. DN chỉ có địa chỉ thì nhân viên cần hỏi SĐT/MST, nếu không sẽ không ghép được đơn đầu. `not_interested` / `unreachable` cần ghi chú. Việc đóng với kết quả.
- API: `POST /org/prospects/import` (admin+, tối đa 500 dòng, trả số thêm/trùng/lỗi), `GET /org/prospects?status=` (admin+, đếm theo trạng thái và số chờ theo quận), `GET /org/my/prospects` (operator+, chỉ DN có Việc đang mở giao cho mình), `POST /org/prospects/{id}/result` (admin+ hoặc người được giao; người khác 404, đã cuối 409, sai 422).
- Mức R: SĐT, MST chỉ admin+ và người được giao Việc thấy; không gửi model; audit `prospect.import` / `prospect.result` chỉ ghi loại danh sách, số dòng, kết quả, có tạo khách hỏi hay không.
- Web: trang `/prospects` "Tìm khách quanh đây" (menu Kinh doanh, admin+): dán danh sách (tab hoặc dấu phẩy), bảng trạng thái và số chờ theo quận. `/my`: thẻ Việc gọi/ghé hiện SĐT, địa chỉ, nút kết quả.
- Chưa có: nguồn tự động (dữ liệu DN mới thành lập, Google Places API: tốn phí, điều khoản hạn chế lưu dữ liệu) — cần chủ quyết trước.

## 81. Xin đánh giá và giới thiệu sau đơn (ONE-101) — E2 (migration 058, bảng mới)

- Việc 4 của lộ trình 11/12/2026. ONE không gửi gì: nhân viên tự hỏi khách (gọi, Zalo, gặp), gửi link đánh giá do chủ đặt.
- Bảng `review_asks` (RLS theo tổ chức, không xóa, cập nhật có `version`): một dòng cho mỗi đơn được chọn (duy nhất theo tổ chức + đơn). Lưu bản sao mã khách, tên khách (đã che SĐT/email), ngày và tổng đơn, `first_order`, `inquiry_id` (khách đến qua khách hỏi §79). Kết quả ghi một lần (trigger chặn sửa): `result` (`pending` → `asked` | `declined` | `unreachable`; `not_needed` dành cho hệ thống), `reviewed`, `result_note` (che SĐT/email), `result_at`, `referral_inquiry_id`. CHECK: chỉ `asked` mới có `reviewed` hoặc người được giới thiệu.
- Bảng `review_settings` (một dòng mỗi tổ chức): `review_url`, chỉ nhận https và link Google Maps/Business (`g.page`, `maps.app.goo.gl`, `search.google.com/local/writereview`, `g.co`, `google.com/maps`). Không có user/port/fragment, không `..`, `%2e`, `%2f`, `\` (ONE-103).
- Worker mỗi 15 phút (`REVIEW_ASKS_ENABLED`, tổ chức có nguồn đơn hàng):
  - Xét các đơn từ 2 đến 14 ngày trước: nguồn còn sống, không hủy, có khách. Mỗi khách lấy đơn mới nhất trong khoảng đó.
  - Bỏ khách đã được hỏi trong 180 ngày, và bỏ đơn đã hỏi rồi.
  - Thứ tự ưu tiên: khách mua lần đầu, rồi đơn lớn hơn.
  - Mở tối đa 10 Việc/ngày (ngày VN) và tối đa 20 Việc đang mở. Process `review_ask`, bước `ask` hạn 3 ngày, giao nhân viên Bán hàng ít việc nhất (không có thì chủ). Tiêu đề "Xin đánh giá: <tên đã che>".
- Kết quả:
  - `asked`: kèm có đánh giá hay không. Có thể kèm người được giới thiệu (tên + SĐT hoặc MST); người này thành khách hỏi §78 (audit `inquiry.create`), nguồn `referral`, chi tiết "Giới thiệu bởi khách <mã>". Khách hỏi này mở Việc trả lời 5 phút và được ghép đơn đầu như §79, nên khi mua sẽ là khách mới tính phí.
  - `declined`, `unreachable`: cần ghi chú.
  - Việc đóng với kết quả `referred` / `reviewed` / `asked` / `declined` / `unreachable`.
- API:
  - `GET /org/review-asks?result=` (admin+): danh sách, tổng hợp 90 ngày (đã giao, đã hỏi, đánh giá, giới thiệu, giới thiệu thành khách mới, không hỏi được, đang chờ) và link đánh giá.
  - `POST /org/review-asks/settings` (admin+).
  - `GET /org/my/review-asks` (operator+): chỉ lượt hỏi có Việc đang mở giao cho mình, kèm SĐT của khách hỏi gốc nếu có, và link đánh giá.
  - `POST /org/review-asks/{id}/result` (admin+ hoặc người được giao). Người khác nhận 404, đã ghi rồi 409, sai 422.
- Mức R:
  - SĐT khách hỏi gốc chỉ admin+ và người được giao Việc thấy. SĐT người được giới thiệu theo §78.
  - Không gửi model.
  - Audit `review_ask.result` chỉ ghi kết quả, có đánh giá, có giới thiệu. `review.settings` chỉ ghi có link hay không.
- Không đổi quà lấy đánh giá; trang ghi rõ chỉ xin đánh giá thật.

## 82. Quảng cáo Google: ONE soạn, chủ duyệt chi, người chạy tay (ONE-102) — E2 (migration 059, bảng mới)

- Việc 5 của lộ trình 11/12/2026, bản 1 (Founder chọn 11/12/2026 11:37 giờ VN): ONE **không** kết nối Google Ads, không tự chi tiền. Nối Google Ads API (cần developer token, OAuth) là việc sau, khi đã có số liệu chi phí/khách mới.
- `GET /org/ad-plans/suggest` (admin+): bản nháp, không lưu, không gửi model. Gồm:
  - Từ khóa: hàng bán chạy 90 ngày, thêm biến thể "tên hàng + khu vực" lấy theo hồ sơ doanh nghiệp, và ngành.
  - 3–15 tiêu đề (≤ 30 ký tự) và 2–4 mô tả (≤ 90 ký tự), theo giới hạn quảng cáo tìm kiếm của Google.
  - Ngân sách mặc định 100.000 đ/ngày × 30 ngày.
  - Bản nháp không bao giờ lỗi vì chữ dài (ONE-103): từ khóa dùng phần quận/huyện của khu vực ("Quận 1" thay cả địa chỉ), dòng nào vượt giới hạn thì bỏ.
- Bảng `ad_plans` (RLS, không xóa, `version`):
  - Nội dung: tên, từ khóa (1–30), khu vực, ngân sách/ngày (10.000 đ–100 triệu), số ngày (1–90), tiêu đề, mô tả, trang đích https.
  - Trạng thái: `draft` → `approved` | `rejected`; `approved` → `running` → `stopped` (hoặc `approved` → `stopped`). Trigger chặn đi lùi.
  - Quyết định ghi một lần: người quyết, lúc quyết, ghi chú, `approved_cap_minor` = ngân sách/ngày × số ngày.
  - one_app chỉ có quyền UPDATE các cột trạng thái, nên nội dung kế hoạch không sửa được. Muốn đổi thì tạo kế hoạch mới.
  - Từ khóa/tiêu đề trùng bị bỏ. Dòng dài quá giới hạn bị từ chối 422, không bị cắt. SĐT/email trong chữ bị che.
- Bảng `ad_spend`: chi phí, lượt nhấp, lượt hiển thị theo tuần (thứ Hai), một dòng mỗi kế hoạch × tuần. Ghi lại cùng tuần là sửa, không cộng dồn. Không nhận tuần tương lai. Chỉ nhập được khi kế hoạch đang chạy hoặc đã dừng.
- Việc process `ad_plan`:
  - Bước `approve`: mức C, giao chủ, hạn 2 ngày, tiêu đề "Duyệt chi quảng cáo: <tên>".
  - Bước `launch`: "Tạo chiến dịch trên Google Ads", giao chủ.
  - Việc đóng khi kế hoạch chạy / không duyệt / dừng.
- API:
  - `POST /org/ad-plans` (admin+).
  - `GET /org/ad-plans` (admin+): danh sách kèm đã chi, lượt nhấp, cờ vượt ngân sách đã duyệt; báo cáo 6 tháng gồm chi phí (theo tuần bắt đầu), lượt nhấp, khách mới có đơn đầu nguồn `google_ads` (`counted_new`, §79), chi phí/khách mới.
  - `POST /org/ad-plans/{id}/decide`: **chỉ owner**; không duyệt thì cần lý do; đã quyết → 409.
  - `POST /org/ad-plans/{id}/status`: admin+; chưa duyệt → 409.
  - `POST /org/ad-plans/{id}/spend`: admin+.
- Audit: `ad_plan.create` / `ad_plan.decide` / `ad_plan.status` / `ad_spend.record` chỉ ghi số tiền, số ngày, số từ khóa, quyết định, trạng thái.
- Web `/ads` "Quảng cáo Google" (menu Kinh doanh, admin+): báo cáo, form tạo (điền sẵn bản nháp), nút duyệt chỉ hiện cho owner, nút Đang chạy / Dừng, nhập chi phí tuần. `/my`: thẻ Việc có nút mở trang.

## 83. Phí theo khách mới và "không có khách mới thì không thu phí tháng" (ONE-104) — E2 (migration 060, bảng mới)
- Founder chốt 11/12/2026: 300.000 đ mỗi khách mới có đơn đầu, một mức cho mọi gói (`new_customer_fee.FEE_MINOR`); 30 ngày không có khách mới thì không thu phí tháng; khách duyệt danh sách khách mới tháng trước rồi ONE mới lập hóa đơn.
- Khách mới của một tháng = khách hỏi `counted_new` (§79) có đơn đầu trong tháng theo ngày Việt Nam. Tháng chốt sau `SETTLE_DAYS` = 2 ngày (từ ngày 3 tháng sau) để đơn cuối tháng kịp đồng bộ.
- `new_customer_reviews` (mọi tổ chức): một dòng mỗi tháng, ghi một lần, không sửa/xóa (forbid_mutation cả UPDATE): `counted`, `excluded_ids` (chỉ id khách hỏi trong danh sách tháng đó), `approved = counted − số bỏ`, `note` bắt buộc khi bỏ ai, `approved_by`.
  - `GET /org/new-customer-reviews?month=YYYY-MM` admin+ (mặc định tháng trước, 1–24 tháng trước): danh sách (tên, nguồn, ngày + giá trị đơn đầu), không có SĐT/MST.
  - `POST /org/new-customer-reviews` chỉ owner; tháng chưa chốt / bỏ id lạ / thiếu lý do → 422; đã duyệt → 409.
  - Audit `new_customer_review.approve`: tháng, số đếm, số bỏ.
  - Việc `new_customer_review` (mức C, owner, 3 ngày) do vòng phí của ONE mở khi có khách mới chưa duyệt; tự đóng khi đã duyệt.
- `ledger_new_customer_months` (tổ chức ONE): một dòng mỗi gói × tháng, ghi một lần: số đếm/bỏ/duyệt, `fee_count` (số khách tính phí trên dòng này), phí mỗi khách, giá gói, hóa đơn (NULL khi duyệt 0 = miễn phí tháng).
  - Khách có 2 gói trong tháng (đổi gói, mua thêm): mỗi gói một hóa đơn giá gói, phí khách mới chỉ tính một lần trên gói ghi đầu tiên; DB chặn bằng unique (khách, tháng) WHERE fee_count > 0.
  - Vòng phí quét mọi tháng đã chốt từ `FEE_FROM` = 12/2026 (tối đa 24 tháng) chưa ghi và chưa có hóa đơn tay: khách duyệt trễ vẫn được lập hóa đơn; tháng chưa duyệt hiện trong "Chờ khách duyệt" kèm tháng.
  - Áp dụng cho gói có giá > 0 của khách có `client_org_id` (khách dùng ONE trên hệ thống). Gói đó tính **trả sau**: không còn trong "Tạo hóa đơn nháp từ gói"/hóa đơn đầu tháng (ONE-089). Gói 0 đ (khách thử) và khách chưa nối tổ chức giữ cách cũ.
  - Vòng phí (`one_billing.fee_round`, worker mỗi giờ): đọc số đã duyệt trong giao dịch của tổ chức khách (RLS) và ghi audit `ledger.new_customers_read` ở đó (chỉ con số); khách đếm 0 thì không cần duyệt. Có số duyệt > 0 → một hóa đơn nháp "Gói X tháng MM/YYYY + N khách mới × 300.000 đ" (giá gói + N × phí, kỳ = tháng đó) và Việc `one_fee_bill` cho chủ ONE phát hành. Tháng đã có hóa đơn tay thì bỏ qua.
  - Hủy hóa đơn này không lập lại: chủ lập hóa đơn tay nếu cần.
  - `GET /org/ledger/new-customer-months?month=` admin+ tổ chức ONE (khác 404): số theo khách + danh sách chờ khách duyệt. Web: mục "Phí theo khách mới" trên Sổ cái ONE; khách duyệt ở `/new-customers` "Duyệt khách mới" (menu Kinh doanh).
- ONE-105 (Founder chốt 11/12/2026, migration 061): quá `AUTO_APPROVE_DAYS` = 7 ngày kể từ khi mở Việc duyệt mà khách chưa duyệt → ONE tự duyệt cả danh sách (`auto_approved`, `approved_by` NULL, không bỏ ai; DB chặn trường hợp khác), đóng Việc với ghi chú "ONE tự duyệt…", audit `new_customer_review.auto_approve` (tháng, số đếm, số ngày), rồi lập hóa đơn như thường. Trang `/new-customers` ghi rõ "ONE tự duyệt".
- Khách có gói khác đã có hóa đơn tay trong tháng: phí khách mới không dồn sang gói còn lại (chủ tự tính tay). Hủy hóa đơn trả sau không lập lại: tháng coi như đã xử lý, chủ lập tay nếu cần.
- Chưa làm: trả theo năm chưa hỗ trợ trong cách tính này.

## 84. Chủ thêm, khóa, đặt lại mật khẩu nhân viên trên web; giao hàng loạt Việc trống (ONE-106) — E2 (migration 062, hàm SECURITY DEFINER mới, xác thực/phân quyền)

- one_app vẫn không ghi được `users`, `user_credentials`. Migration 062 thêm 3 hàm SECURITY DEFINER (chủ sở hữu one_owner, chỉ one_app EXECUTE), mỗi hàm tự kiểm `p_actor` là owner đang hoạt động của tổ chức đặt cho giao dịch (`app.organization_id`), tổ chức đang hoạt động:
  - `staff_account_create(actor, email, name, hash, role)`: user MỚI (email chữ thường, chưa từng có, cùng khóa `one.onboard` với onboard/staff_cli), mật khẩu argon2id (chỉ nhận chuỗi `$argon2id$…`), membership `operator|admin` đang hoạt động. Không bao giờ `owner`.
  - `staff_password_set(actor, user, hash)`: chỉ operator/admin của tổ chức này, không phải chính mình, và **không thuộc tổ chức nào khác** (chống chiếm tài khoản chéo tenant); thu hồi mọi phiên của người đó.
  - `staff_account_emails(actor)`: email các thành viên tổ chức, cho trang của owner.
- API (owner): `POST /org/staff/accounts` (201; 409 email đã có), `POST /org/staff/{user_id}/status` `active|suspended`, `POST /org/staff/{user_id}/password`. Thêm tài khoản, khóa/mở khóa, đặt mật khẩu: tổng tối đa 30 lần/giờ/tổ chức (429). Khóa: chỉ operator/admin, không phải mình; thu hồi phiên của người đó trong tổ chức này; Việc mở của họ trở về chưa phụ trách (sự kiện `assign`, audit `case.assign`). Audit `staff.account_add` (via web, vai trò, phòng), `staff.account_status` (trạng thái trước/sau, số Việc trả về), `staff.password_reset`; không email, không mật khẩu trong audit.
- Giới hạn đã biết (review #235 L1, ONE-107): các hàm tin `p_actor` và tenant do one_app đặt. Bắt hàm kiểm phiên trong `sessions` cũng không chặn được, vì one_app vốn INSERT được `sessions` (002_auth, không RLS) nên giả được phiên owner của bất kỳ tổ chức nào (đã thử: `/me` 200 owner). Muốn đóng hẳn phải tách việc cấp phiên khỏi one_app (vai trò/hàm riêng cho đăng nhập), làm thành ticket riêng.
- `GET /org/staff` thêm `unassigned` (số Việc mở chưa phụ trách theo phòng) và, chỉ cho owner, `email` từng người.
- `POST /org/staff/assign-open` (admin+): tối đa 200 Việc mở chưa phụ trách (hạn bước sớm trước), mỗi Việc giao người của đúng phòng ít Việc mở nhất, chưa vượt sức chứa (cùng luật tự giao ONE-081); không ai phù hợp thì để trống. Audit `case.bulk_assign` (đã giao, còn lại).
- Web `/staff`: khung "Thêm nhân viên" và cột "Tài khoản" (Khóa/Mở khóa, Đặt mật khẩu mới) chỉ hiện cho owner, không hiện trên dòng của owner hay chính mình; mục "Việc chưa có người phụ trách" với nút "Giao tự động theo phòng". Mật khẩu ô `type=password`, không cắt khoảng trắng.


## 85. Gọi lại khách lâu không mua và chào máy in/hợp đồng mực cho khách lớn (ONE-109) — không migration

- Hai quy trình Việc mới (`sales_push.py`), phòng Bán hàng, chỉ đọc `biz_orders`, `biz_order_lines`, `biz_products`, `biz_customers` (nguồn còn sống, bỏ đơn hủy):
  - `winback` "Gọi lại khách lâu không mua": khách quá hạn mua hơn một chu kỳ (`sales_agent.classify` = `lapsed`) và ≥ 45 ngày chưa mua, hoặc mới mua 1 ngày và ≥ 90 ngày chưa quay lại; tổng mua 730 ngày ≥ 500.000 đ. Bước: `call` (người, 48 giờ) → `wait` (5 ngày) → `call_again` (người) ; từ `call`/`call_again` sang `quoting`. Ghi chú khi mở là gợi ý ưu đãi cuối năm (tháng 11–1) hoặc "quay lại", không có giá.
  - `upsell` "Chào máy in / hợp đồng mực khách lớn": trong 180 ngày ≥ 3 ngày mua, ≥ 2 ngày có dòng mực (tên/nhóm sản phẩm chứa "mực", "toner", "cartridge", "ink", "drum", "trống"), tổng ≥ 6.000.000 đ, đơn cuối ≤ 90 ngày. Giá trị dự kiến = tổng 180 ngày, kẹp 10–30 triệu, chỉ ghi ở tiêu đề. Bước: `offer` (người, 72 giờ) → `wait` (7 ngày) → `call_again` → `quoting`.
- Giới hạn mỗi tổ chức: gọi lại 10 Việc mới/ngày (giờ Việt Nam), tối đa 30 đang mở; chào khách lớn 5/ngày, tối đa 15. Bỏ qua khách đang có Việc mở `repurchase`, `quote`, `winback`, `upsell`; cùng quy trình chỉ mở lại sau 60 ngày (gọi lại) / 90 ngày (chào khách lớn). Chào khách lớn mở trước. P1 (`repurchase`) cũng bỏ qua khách đang có Việc `winback`/`upsell` mở.
- Tiêu đề: tên khách (che SĐT/email), mã khách, lý do (chu kỳ, số ngày chưa mua), tổng đã mua. Nhân viên được giao thấy như Việc P1.
- Bước `quoting` có `Step.form_only`: chỉ vào được bằng `POST /org/my/cases/{id}/to-quote` (người được giao, operator+; Việc người khác 404) hoặc `POST /org/cases/{id}/to-quote` (admin+; Việc báo giá giao người đang phụ trách nếu còn hoạt động, không thì admin bấm). Nút "Xong" thường và `/advance` của admin không vào được (409 `form`). Hành động mở (hoặc dùng lại) Việc báo giá P2 của khách (§71: chủ duyệt; lãi < 10%, dưới giá niêm yết, khách mới > 20 triệu → chủ quyết giá), ghi chú được che, audit `case.to_quote` (quy trình, id Việc báo giá, mới/cũ).
- Đóng: ở mọi bước, đơn mới của khách từ lúc mở Việc → `ordered` với `outcome_amount_minor` = tổng các đơn đó (đây là "tiền về"). Ở `quoting`, Việc báo giá đóng mà chưa có đơn → đóng cùng lý do của báo giá (`price`, `no_need`…), khác thì `not_needed`. Nhân viên đóng ở `call`/`offer`/`call_again` phải chọn lý do (`staff_outcomes`), không kèm số tiền.
- `GET /org/sales-push?month=YYYY-MM` (admin+, chỉ đọc, tháng trong 24 tháng tới tháng này): theo từng quy trình số Việc mở trong tháng, đang mở, chuyển báo giá (sự kiện vào `quoting` trong tháng), có đơn và tiền về (Việc đóng `ordered` trong tháng), lý do không mua; tổng tiền về; giới hạn đang dùng. Web: trang Doanh thu tháng thêm bảng "Gọi lại khách cũ & chào khách lớn"; "Việc của tôi" thêm nút "Chuyển sang báo giá" và "Đã gọi, khách hẹn".
- Worker: `SALES_PUSH_ENABLED` (mặc định 1, cần `CASES_ENABLED`), mỗi `REPURCHASE_EVERY` giây cho tổ chức có nguồn đơn. Không gửi gì ra ngoài, không gọi model, không ghi ngược phần mềm bán hàng.
- ONE-110 (vá review #239): "Xong" của nhân viên chỉ nhận `amount_minor` ở quy trình có `Process.staff_amount` (Việc giao tay, Thu nợ); quy trình bán hàng (mua lại, báo giá, gọi lại, chào khách lớn…) trả 422 `amount` vì tiền về lấy từ đơn đồng bộ, KPI "đã thu" không còn tự khai được. API Việc trả thêm `staff_amount`; web chỉ hiện ô "Số tiền đã thu" khi có. `/org/sales-push`: `money_minor` chỉ gồm Việc do dữ liệu đơn đóng (`closed_by` rỗng); admin đóng tay "ordered" kèm số tiền nằm ở `manual_money_minor` (trang Doanh thu ghi riêng). Mốc "hôm nay" của giới hạn ngày theo múi giờ của tổ chức như danh sách khách.
- ONE-111 (vá review #240): Thu nợ không còn nhận số tiền nhân viên gõ khi bấm "Xong" (422 `amount`; chỉ Việc giao tay còn `staff_amount`). KPI "Tiền đã thu" (`/org/staff/kpi/{tháng}`) không còn cộng `case_events.amount_minor` thẳng: (1) Việc thu nợ đóng `paid` (dữ liệu nguồn) hoặc `partly_paid` (chủ quyết) trong tháng → `outcome_amount_minor` (số đã trả theo dữ liệu) tính cho người đang phụ trách Việc lúc đóng; (2) Việc giao tay → số người làm ghi, chỉ khi Việc đóng `completed` (người giao nghiệm thu) trong tháng, tính cho người ghi. Số admin tự đóng Việc kèm tiền ở quy trình khác không vào KPI.
- ONE-112 (vá review #241): Việc giao tay bị trả về làm lại chỉ tính số của lần "Xong" cuối ở bước làm (không cộng 2 lần). Thu nợ trả đủ lúc Việc ở bước chủ quyết, hoặc lúc không ai phụ trách, thì ghi công cho người cuối cùng hoàn thành một bước nhắc/gọi trước đó. `paid_minor` có thể gồm phần khách trả trước khi mở Việc. Việc giao tay đóng khác `completed` và Thu nợ đóng khác `paid`/`partly_paid` không tính tiền.

## 86. Mã chiến dịch trên khách hỏi và cổng đọc khách hỏi cho phần mềm marketing riêng (ONE-113) — E2 (migration 063, luồng dữ liệu ra ngoài, xác thực bằng khóa)
- Founder chọn ngày 11/12/2026: nhân viên Thành Đức chỉ ghi khách hỏi ở ONE; app marketing riêng của Thành Đức (chạy chiến dịch có mã khách đọc) đọc khách hỏi từ ONE để gắn nguồn đơn cho chiến dịch.
- Cột mới `inquiries.campaign_code` (tùy chọn, chỉ ghi khi tạo): chữ in hoa/số/gạch nối, 2–24 ký tự (`^[A-Z0-9][A-Z0-9-]{1,23}$`) và có ít nhất một chữ cái (dãy toàn số là SĐT gõ nhầm ô, bị chặn), ràng buộc ở DB. API và web bỏ khoảng trắng, đổi chữ in hoa ("td 136x" → "TD136X"); sai định dạng → 422. Audit `inquiry.create` ghi thêm mã chiến dịch (không phải dữ liệu cá nhân).
- `GET /feeds/inquiries?since=<ISO có múi giờ>&after=<id>&limit=<1–500, mặc định 200>` (công khai về đường đi, nhưng cần khóa): chỉ bật khi người vận hành đặt `INQUIRY_FEED_ORG_ID` (một tổ chức) và `INQUIRY_FEED_KEY` (32–256 ký tự in được) trong môi trường máy chủ; thiếu/sai → 404. Khóa gửi bằng `Authorization: Bearer <khóa>`, so sánh thời gian hằng; phiên đăng nhập web không dùng được cổng này. Sai khóa → 401, audit `inquiry_feed.refused` (tối đa 10 lần/phút). Giới hạn 30 lần/phút mỗi địa chỉ.
- Trả về theo thứ tự (lúc thay đổi, id), lúc thay đổi = lớn nhất của lúc nhận, `updated_at`, lúc ghép đơn: `id`, `received_at`, `changed_at`, `source`, `campaign_code`, `stage`, `first_order` (null hoặc `external_id` của đơn trong nguồn dữ liệu, `ordered_at`, `source_kind` của nguồn, `customer_was_new`). **Không** trả tên, SĐT, MST, chi tiết nguồn, nhu cầu, tên khách, số tiền. Kèm `next` (`since`, `after` cho lần đọc sau) và `more`. Mỗi lần đọc thành công audit `inquiry_feed.read` với số dòng.
- Mạng: mạng riêng `one_inquiry_feed` (`internal`, tên cố định) chỉ có dịch vụ `api` với bí danh `one-api`. Phần mềm khác trên cùng máy chủ nối vào mạng này (external) để gọi `http://one-api:8000`, không thấy database, sync, worker hay web của ONE. Cổng 8000 vẫn chỉ mở ở 127.0.0.1.
- Khóa: một khóa cho một tổ chức, người vận hành đặt trong `.env` của máy chủ (không do chủ tạo trên web, không lưu trong database). Đổi/thu hồi = sửa `.env` và khởi động lại `api`. Khi có tổ chức thứ hai cần cổng này: chuyển sang khóa theo tổ chức do owner tạo/thu hồi trên web, lưu dạng băm.
- Chỉ đọc, ONE không gửi gì: phần mềm kia tự kéo. Rollback: xóa hai biến môi trường (cổng tắt ngay); `alembic downgrade 062_staff_accounts` bỏ cột, nhưng từ chối nếu đã có khách hỏi mang mã chiến dịch ("inquiry campaign codes would be lost").

## 87. App phòng ban kết nối ONE: khóa theo app, việc chờ của app thành Việc (ONE-114) — E2 (migration 064, hàm SECURITY DEFINER mới, xác thực bằng khóa, luồng dữ liệu vào)
- Founder chốt 11/12/2026: ONE là bộ não (mục tiêu, Việc, KPI, tiền); app của từng phòng ban chỉ thực thi rồi báo về ONE, nối qua API có khóa, không đọc database của nhau. Việc chỉ đóng khi app báo đã xử lý (không bấm Xong ở ONE).
- Bảng `connected_apps` (RLS theo tổ chức, không xóa): tên, phòng ban, địa chỉ web gốc (`http(s)://host[:port]`, không đường dẫn), SHA-256 của khóa (`key_hash`, duy nhất), 4 ký tự cuối (`key_hint`), quyền (`inquiries.read`, `tasks.write`), trạng thái `active` → `revoked` (một chiều, trigger chặn bật lại), lần dùng cuối. Khóa `one_app_` + 43 ký tự ngẫu nhiên (`secrets.token_urlsafe(32)`), chỉ trả **một lần** khi tạo; ONE không lưu khóa.
- Hàm `connected_app_lookup(hash)` (SECURITY DEFINER, policy SELECT cho `one_owner` như 045): tìm app đang hoạt động của tổ chức đang hoạt động theo hash khóa. Không có phiên, nên tổ chức lấy từ khóa.
- Owner: `GET /org/apps`, `POST /org/apps` (trả `key` một lần), `POST /org/apps/{id}/revoke` (hủy Việc đang mở của app, đóng các mục). Web: Thiết lập › App kết nối (`/apps`); tạo khóa qua `/downloads/app-key` trả văn bản thuần `no-store`, không đưa khóa vào URL/cookie. Audit `connected_app.create` / `.revoke` (phòng ban, quyền, số Việc hủy).
- `POST /ext/v1/tasks/sync` (không phiên, `Authorization: Bearer <khóa app>`, quyền `tasks.write`; khóa kiểm trước khi đọc thân; 30 lần/phút mỗi địa chỉ): app gửi **toàn bộ** danh sách việc đang chờ (tối đa 300): `id` (`^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$`), `kind`, `title` (che SĐT/email bằng `support.mask`, cắt 160 ký tự), `path` (đường dẫn tương đối trong app, bắt đầu `/`, không `//`, không khoảng trắng/`\`), `due_at` (có múi giờ, kẹp 5 phút–60 ngày; mặc định 24 giờ), `owner_needed`, `department` (tùy chọn). Một mục sai → 422, không ghi gì; trùng `id` → 422. Khóa tư vấn theo app: hai lượt cùng lúc không mở trùng Việc.
- Mục mới → Việc quy trình `app_task` (một bước "Làm trong app phòng ban", `form="app"`): tiêu đề "<tên app>: <tiêu đề>", hạn = `due_at`, giao chủ khi `owner_needed`, còn lại nhân viên ít việc nhất của phòng (`suggest_assignee`), không ai thì để trống. Mục còn trong danh sách → giữ. Mục không còn → Việc đóng `handled_in_app` (hệ thống), mục đóng. Nhân viên bấm Xong và admin chuyển bước đều bị từ chối (409 `form`); admin vẫn hủy được Việc (ONE bỏ qua mục đó tới khi app bỏ nó khỏi danh sách). Nhắc quá hạn dùng cơ chế Việc sẵn có.
- `app_tasks` (RLS, không xóa, đóng là cuối): app, `ext_id`, `kind`, `path`, Việc, cần chủ, lần thấy đầu/cuối. **Không** lưu tiêu đề hay nội dung khách (tiêu đề đã che chỉ nằm trên Việc). Trang Việc hiện nút "Mở việc này trong app" = địa chỉ app + `path` (web chỉ nhận http/https). Audit `app_tasks.sync` chỉ có số đếm.
- ONE-117: `complete` (mặc định true). App có nhiều hơn 300 việc gửi 300 việc đầu với `complete: false`: ONE mở/giữ nhưng không đóng gì. Thân yêu cầu chỉ được đọc sau khi khóa đạt (khóa sai + JSON hỏng → 401).
- `GET /feeds/inquiries` (§86) nhận thêm khóa app có quyền `inquiries.read`; tổ chức lấy từ khóa. Khóa trong `.env` vẫn dùng được cho máy chủ cài trước.
- Rollback: owner ngắt app (khóa hết hiệu lực, Việc của app bị hủy). `alembic downgrade 063_inquiry_campaign_code` từ chối khi đã có app hoặc mục ("connected apps would be lost").

## 88. Trang Báo giá, Đơn hàng, Khách cũ mua lại cho mọi khách của ONE (ONE-116) — không migration, chỉ đọc

- `GET /org/sales-cases?process=quote|repurchase&month=YYYY-MM` (admin+): Việc đang mở của quy trình (tối đa 200; bước, hạn, người phụ trách, khách theo dữ liệu đồng bộ của nguồn còn sống, tổng báo giá bản mới nhất ở `case_quotes`) và kết quả tháng theo múi giờ doanh nghiệp: mở mới, có đơn, tiền về (chỉ Việc tự đóng theo dữ liệu, `closed_by IS NULL`), tiền admin ghi tay để riêng, không mua theo lý do (bỏ `not_needed`), tỉ lệ chốt = có đơn / (có đơn + không mua), `null` khi chưa có Việc nào đóng. Tháng ngoài khoảng xem được, tháng tương lai, quy trình khác → 422.
- `GET /org/orders?days=7|30|90&customer=<mã khách>` (admin+): tối đa 200 đơn mới nhất của nguồn còn sống, kèm số đơn, tổng tiền, số khách, trung bình (đơn hủy hiện trong danh sách, không tính vào tổng). Lọc theo đúng mã khách. Số ngày khác → 422.
- Tên khách, số đơn, kênh, trạng thái làm sạch ký tự điều khiển/ẩn trước khi trả về. Không ghi gì, không audit (chỉ đọc).
- Menu (mọi khách của ONE): Kinh doanh = Khách hỏi, Báo giá, Đơn hàng, Hợp đồng, Doanh thu tháng, Số liệu bán hàng; Khách hàng = Khách cũ mua lại, Duyệt khách mới, Chăm sóc khách, Đánh giá & giới thiệu; Marketing thêm Tìm khách quanh đây, Quảng cáo Google.
- Form hợp đồng (§77) ghi chú: mỗi khoản tiền ghi một lần (dòng Thu tiền hoặc Mốc nghiệm thu), ghi cả hai thì số đã thu cộng đôi (review #218 Info).

## 89. Yêu cầu báo giá và đơn đặt trên web của khách thành Khách hỏi (ONE-118) — E2 (migration 065, hàm SECURITY DEFINER mới, khóa bí mật, luồng dữ liệu vào)
- Founder chốt 12/12/2026: vòng khép kín web/landing → Khách hỏi ONE → báo giá trong phần mềm bán hàng của khách (ONE mở sẵn, chỉ đọc kết quả) → đơn. Việc này là bước 1: không ai phải gõ lại yêu cầu từ web.
- Kênh `web_form` trong `channel_connections` (owner): `config.feed_url` (https cổng 443, tên miền công khai, không IP, không thông tin đăng nhập/query/fragment, tối đa 300 ký tự) + khóa do web tạo (24–200 ký tự `[A-Za-z0-9_.~+/=-]`), niêm phong bằng `ONE_CHANNEL_PUBLIC_KEY`; chỉ worker có `ONE_CHANNEL_PRIVATE_KEY` mở được. `POST /org/channels/web-form`, `DELETE /org/channels/web-form`, `GET /org/channels/web-form/status` (admin+). Web: Kênh đăng › Form web → Khách hỏi. Audit `channel.set` / `channel.delete` (chỉ host).
- Hàm `web_form_secret()` (kết nối còn sống của tổ chức đang đặt trong phiên) và `web_form_organizations()` (tổ chức đang hoạt động có kết nối) — SECURITY DEFINER, đọc qua policy `channel_secret_read` của 027.
- Worker (`WEB_FORM_ENABLED`, mặc định bật khi có khóa riêng kênh và `CASES_ENABLED`): mỗi 60 giây mỗi tổ chức `GET <feed_url>?since=<UTC − 48 giờ>` với `Authorization: Bearer <khóa>` (và `X-ONE-Key: <khóa>` cho máy chủ web bỏ header Authorization), qua egress guard (https, địa chỉ công khai, không chuyển hướng), tối đa 1 MB, 200 mục. Thân `{"items": [...]}`; mỗi mục: `id` (`^[a-z0-9][a-z0-9:_-]{0,59}$`), `kind` (`quote` | `order`), `received_at` (ISO có múi giờ, trong 48 giờ, không quá 5 phút tương lai), và tùy chọn `name`, `phone`, `tax_code`, `product`, `quantity`, `area`, `note`, `campaign_code`, `utm_source`, `page`, `order_number`, `order_total` (số nguyên đồng). Trường lạ → bỏ mục. Không ghi gì lên web.
- Mục mới (theo `ext_ref = "web:" + id`, duy nhất mỗi tổ chức, chỉ đặt khi tạo) có SĐT hoặc MST hợp lệ → Khách hỏi nguồn `website`, thời điểm = lúc khách gửi (không muộn hơn hiện tại), người tạo = owner đã kết nối; mã chiến dịch sai → bỏ mã; tên/ghi chú che SĐT/email như ghi tay; nhu cầu = "Yêu cầu báo giá trên web · <sản phẩm> × <SL> · khu vực …" hoặc "Đơn đặt trên web #<số> · tổng …"; chi tiết nguồn = Form báo giá | Landing | Đơn web · utm · đường dẫn. Việc trả lời 5 phút mở cùng giao dịch, giao nhân viên bán hàng ít việc nhất (§78). Mục sai bị bỏ qua, chỉ đếm theo mã trong log.
- `web_form_status` (RLS): lần đọc cuối, lần đọc tốt cuối, mã lỗi (`unauthorized`, `not_found`, `http_error`, `connect_failed`, `bad_response`, `too_large`, `secret_unavailable`), số khách hỏi mở lần này/tổng. Audit `inquiry.create` (actor system, `via=web_form`, loại, có SĐT/MST, mã chiến dịch, số giá trị bị che) — không tên, SĐT, nhu cầu.
- Rollback: owner ngắt cổng (DELETE). `alembic downgrade 064_connected_apps` từ chối khi đã có khách hỏi từ web hoặc kết nối ("web form inquiries or connections would be lost").

## 90. Mã khách hỏi, nút Tạo báo giá, đọc báo giá/đơn theo mã (ONE-119) — E2 (migration 066, bảng chung mới, ghép mới)
- Founder chốt 11/12/2026: báo giá tạo trong phần mềm bán hàng của khách; ONE chỉ mở sẵn trang tạo báo giá và đọc kết quả (giữ ADR-0003, không ghi ngược).
- `inquiries.ref` (sinh tự động, `ONE-` + 8 ký tự hex đầu của id, in hoa, duy nhất mỗi tổ chức). Mã này là thứ duy nhất đi qua đường dẫn; không SĐT, tên, nhu cầu.
- Hồ sơ doanh nghiệp: `quote_url` (http/https, không query/fragment/thông tin đăng nhập, ≤300 ký tự), không đưa vào prompt model. Khi có `quote_url`, `GET /org/inquiries` và Việc của tôi trả `quote_link = <quote_url>?one_ref=<ref>&source=<nguồn>&campaign=<mã CD>` cho khách hỏi chưa won/lost; web hiện nút "Tạo báo giá".
- Thực thể nguồn mới `quotes` (postgres_ro `one_export.quotes`): bắt buộc `external_id`, `quoted_at`, `total`; tùy chọn `customer_external_id`, `number` (≤40), `status` (`draft|sent|accepted|rejected|cancelled`, sai → NULL), `one_ref` (`^ONE-[0-9A-F]{8}$`, sai → NULL). Bảng `biz_quotes` (RLS, one_app chỉ đọc, one_sync ghi, xóa theo nguồn như các bảng chung). `orders` thêm cột tùy chọn `one_ref` (lưu ở `extra.one_ref`, có chỉ mục).
- Worker (lượt ghép khách hỏi): `link_quotes` — khách hỏi `new|replied` có báo giá cùng `ref` trạng thái `sent|accepted` từ nguồn còn sống → `quoted` (đặt `first_reply_at` nếu trống), audit `inquiry.quoted` (actor system, chỉ id báo giá). Ghép đơn đầu thử `one_ref` trước (`matched_by = 'ref'`, không cần khóa băm; không có mã khách → coi như đã mua trước, không đếm khách mới), sau đó mới tới băm SĐT/MST (§82).
- Web khách hỏi hiện mã, báo giá mới nhất (số, trạng thái, tổng). Rollback: bỏ `quote_url` (nút biến mất), xóa nguồn quotes. `alembic downgrade 065_web_form_intake` từ chối khi đã có nguồn báo giá hoặc khách hỏi ghép theo mã ("quote sources or inquiries matched by code would be lost").
- Vá review §89 (ONE-118): mỗi lượt đọc tối đa 200 mục đầu (cổng nên trả mới nhất trước), không bỏ cả lượt; mỗi tổ chức mở tối đa 30 Khách hỏi/giờ từ web (`web_form_status.hour_start`, `hour_created`), mục cũ trước, phần vượt chờ lượt sau (mã `hourly_cap`); địa chỉ bị egress guard chặn (IP nội bộ) ghi mã `blocked_address`.

## 91. CEO chia chỉ tiêu đến từng nhân viên, chỉ tiêu khách cũ khi dữ liệu ngắn (ONE-120) — E2 (migration 067, dữ liệu nhân sự)
- Anh Tuấn đồng ý thứ tự 11/12/2026 (bước 2). Bảng `staff_targets` (tháng × người × KPI, `source` `formula|owner`, `basis` jsonb ≤4 KB, version, không xóa, RLS theo tổ chức; one_app chỉ SELECT/INSERT/UPDATE cột được cấp). `staff_profiles.seller_code` (≤100 ký tự, duy nhất mỗi tổ chức không phân biệt hoa thường).
- Nguồn đơn thêm cột tùy chọn `seller` (mã người bán, ≤100 ký tự; dài hơn → bỏ trống, đơn vẫn ghi), lưu `biz_orders.extra.seller`, có chỉ mục. postgres_ro đọc cột `seller` của view nếu có; API `/one/v1` của THANHDUC-APP (`staff_external_id`) dùng được khi có.
- Nút "CEO chia" (`POST /org/goals/{tháng}/split`, chỉ owner) chia tiếp 3 chỉ tiêu phòng Bán hàng (`sales.revenue`, `sales.orders`, `sales.returning_revenue`) cho người đang hoạt động có hồ sơ phòng `sales`: trọng số = sức chứa; có doanh số theo mã người bán 3 tháng trước thì 50% tỉ lệ doanh số + 50% tỉ lệ sức chứa; số chủ đặt tay được giữ, phần còn lại chia cho người khác; làm tròn phần dư lớn nhất nên tổng đúng bằng chỉ tiêu phòng. Người rời phòng → dòng formula về 0, `basis.rule = left` (đọc là không có chỉ tiêu). Audit `kpi.split_people`.
- `GET/POST /org/staff/targets/{tháng}` chỉ owner: xem mọi người; đặt tay (`target` số) hoặc trả về CEO chia (`target: null`, chạy lại chia). Audit `kpi.staff_target_set|reset` (chỉ khóa KPI, số, id người). `staff.collected` (tiền thu qua Việc, ONE-111/112) chỉ chủ đặt. `GET /org/my/targets` (operator+): chỉ của chính mình, tháng hiện tại.
- Thực tế từng người: doanh thu/số đơn/doanh thu khách cũ theo đơn có `seller` = mã người bán (cùng luật nguồn sống, bỏ đơn hủy như số công ty). Không có mã → "Chưa có mã người bán"; chưa nguồn nào có cột người bán → "Đơn chưa có cột người bán".
- Chỉ tiêu khách cũ: đơn đầu tiên trong dữ liệu muộn hơn 30 ngày trước cửa sổ 3 tháng → "khách cũ" = đã có đơn trước đó trong dữ liệu (`returning_rule = earlier_in_data`, ghi `data_from`). Tỉ lệ 0 trên dữ liệu ngắn → không đặt chỉ tiêu (báo `skipped` lý do `short_data`), dòng formula cũ chuyển `basis.rule = unset` (đọc là chưa có chỉ tiêu) để chủ tự đặt.
- Rollback: `alembic downgrade 066_quote_link` từ chối khi đã có chỉ tiêu từng người hoặc mã người bán ("staff targets or seller codes would be lost").

## 92. Nguồn API dữ liệu của app bán hàng `thanhduc_api` (ONE-123, issue #263) — E2 (kết nối hệ thống khách, bí mật, migration 069)
- Thay việc đọc view `one_export.*` của database app (postgres_ro, §62) bằng cổng chỉ đọc `/one/v1` của THANHDUC-APP (PR #514 bên app). `data_sources.kind` thêm `thanhduc_api`; CHECK `data_sources_thanhduc_api_shape`: entity ∈ products, customers, orders, inventory, receivables, quotes, receipts, service_tickets; `source_ref` NULL; `config.mode` ∈ `compare|primary`; luôn có bí mật (trừ khi đã xóa).
- `config` = `{host, port, mode}` (mode mặc định `compare`): host như §62 (không tên dịch vụ của ONE), port 1–65535. Bí mật = khóa Trợ lý AI của app `tdai_…` (20–200 ký tự `A-Za-z0-9_-` sau tiền tố), sealed như mọi nguồn; khóa được app chấp nhận là bằng chứng sở hữu. Đổi khóa chỉ cùng dạng.
- Sync (`thanhduc_api.py`): chỉ host:port trong `ONE_APP_API_HOSTS` của service sync; phân giải và từ chối như §62 (loopback, link-local, DB của ONE), gọi `http://<địa chỉ đã kiểm>:<port>` với header `Host: <host>:<port>` và `Authorization: Bearer`; chỉ GET, không redirect, không proxy môi trường, ≤ 10 MB mỗi trang, ≤ 50.000 dòng mỗi lượt, `limit=1000` + `cursor` đọc từ đầu mỗi lượt. 429 có `Retry-After` ≤ 30 giây: chờ rồi thử lại (tối đa 2 lần); còn lại `provider_unavailable`. 401 → `provider_auth_failed`; 403/423 → `no_access`; 5xx → `provider_unavailable`; khác → `provider_error`; phản hồi quá lớn → `response_too_large`.
- Ánh xạ (giữ đúng như view cũ để số trùng): products `external_id, name, code, category, unit, price, cost, status` (giá vốn từ `/product-costs`; khóa không có `one_cost` → 403 → bỏ trống giá vốn); customers `external_id, display_name, code, segment, phone, tax_code` — SĐT là số hợp lệ đầu tiên của `match_keys.phones`, SĐT và MST chỉ để băm (§79), không lưu số; orders `external_id, ordered_at, total (= subtotal chưa VAT), customer_external_id, status (từ chung của API), discount, channel (= lead_source chữ thường), campaign, one_ref (= lead_ref), seller (= staff_external_id)`, kèm dòng (`<id đơn>:<số dòng>`), bỏ đơn nháp; inventory chỉ kho bán (`warehouse_kind=KHO`); receivables chỉ khoản còn nợ; quotes 180 ngày gần nhất, `total` = subtotal. Không trường nào khác của app (ghi chú, địa chỉ, người liên hệ, lý do) được giữ.
- Thực thể mới: `receipts` (Báo thu) — bắt buộc `external_id, date, amount`; tùy chọn `number (≤40), customer_external_id, status (pending|confirmed|rejected|cancelled, sai → NULL), method, source_type (order|service_ticket|opening_debt, sai → NULL), source_external_id, decided_at`. `service_tickets` (phiếu dịch vụ có tiền) — bắt buộc `external_id, opened_at`; tùy chọn `number, customer_external_id, kind, status (open|completed|failed|cancelled), priced_at, completed_at, total, vat_total, receivable`. Bảng `biz_receipts`, `biz_service_tickets` (RLS, one_app chỉ đọc, one_sync ghi, xóa theo nguồn và purge 30 ngày như bảng chung). Nguồn Excel/Sheets cũng ánh xạ được hai thực thể này.
- Chế độ so sánh (`mode=compare`): đọc và ánh xạ như thường nhưng **không ghi biz_***; mỗi lượt ghi `source_comparisons` (mỗi thực thể một dòng, đơn thêm `order_lines`): số dòng API, số dòng nguồn chính (nguồn sống cùng thực thể, không phải nguồn so sánh; dòng đơn lấy từ nguồn `order_lines` hoặc `orders`; không có → NULL), số mã chỉ có ở API / chỉ có ở nguồn chính, số mã lệch, tổng (đơn và báo giá: tiền; dòng đơn: thành tiền; công nợ: amount − paid; tồn: số lượng; Báo thu: số tiền; phiếu dịch vụ: tiền), `samples` = tối đa 10 mã mỗi loại và **tên** trường lệch kèm số lần (không giá trị). Trạng thái đơn so theo "hủy hay không" (view giữ mã gốc). `GET /org/data-sources/{id}/comparisons` (admin+) trả 100 dòng mới nhất. Audit `sync.compared` (chỉ số đếm). `rows_written` của lượt so sánh = 0.
- `mode=primary`: ghi như mọi nguồn; đọc trọn mỗi lượt nên dòng biến mất ở app bị xóa sau lần đọc đủ tin cậy; tham chiếu chỉ trỏ tới dòng cùng loại nguồn. `lead_ref` → `one_ref` của báo giá/đơn dùng ngay cho ghép khách hỏi (§90).
- Giới hạn nguồn mỗi tổ chức 30 (trước 20) để chạy song song nguồn API với nguồn database cũ.
- Vận hành: `infra/app-api.compose.yaml` cho riêng `sync` vào mạng `ONE_APP_API_NETWORK` (vd. `thanhduc_one_feed`, mạng internal chỉ có api của app), `SYNC_DATABASE_HOST=one-db`. Chưa có (để PR sau): chuyển nguồn chính giữ id dòng, thua khi báo giá bị từ chối/hủy không có báo giá thay, các đường tài chính `one_finance`, đọc tăng dần `updated_since`.
- Rollback: xóa nguồn `thanhduc_api` (chế độ so sánh không ghi dữ liệu chính). `alembic downgrade 067_staff_targets` từ chối khi còn nguồn loại này hoặc nguồn receipts/service_tickets ("app API sources or receipts/service ticket sources would be lost").

## 93. Giao việc cho app phòng ban và nhận kết quả về (ONE-121) — E2 (migration 070, quyền app mới, luồng dữ liệu vào và ra qua khóa)

Founder 12/12/2026: ONE đặt mục tiêu, giao việc cho app phòng ban, đo kết quả; app chỉ thực thi rồi báo số về.

- **Quyền app mới** (`connected_apps.scopes`): `results.write` (gửi số liệu theo tháng), `briefs.read` (đọc yêu cầu đã gửi, ghi mã bản ghi của app đã nhận). Owner đổi quyền của app đang hoạt động (`POST /org/apps/{id}/scopes`), khóa giữ nguyên; audit trước/sau.
- **`app_briefs`** (yêu cầu giao app): chủ đề ≤160, sản phẩm ≤500, ghi chú ≤1000 (đều che SĐT/email bằng `support.mask`), mục tiêu khách hỏi/đơn (0–100.000), ngân sách (đồng, ≤10^12), ngày bắt đầu/hạn (≤366 ngày). Trạng thái `draft → sent → accepted`, `cancelled` từ mọi trạng thái và là cuối (trigger). Admin+ tạo/gửi/hủy (`/org/app-briefs`); chỉ app có `briefs.read` mới nhận yêu cầu. App chỉ thấy yêu cầu `sent`/`accepted` của chính nó đến 30 ngày sau hạn (`GET /ext/v1/briefs`), và ghi `app_ref` một lần (`POST /ext/v1/briefs/{id}/accept`; lặp cùng mã là no-op, khác mã 409, của app khác 404). Không xóa.
- **Gợi ý** (`GET /org/app-briefs/suggest`): chỉ đọc, tối đa 3 yêu cầu từ hàng bán chạy 90 ngày rồi từ khóa Search Console (cùng nguồn `content_plan.topic_sources`), mục tiêu khách hỏi = chỉ tiêu `marketing.inquiries` của tháng chia đều. Không lưu gì.
- **`app_results`**: theo (app, mã bản ghi của app, tháng): `kind`, tiêu đề đã che, `brief_id` (chỉ khi là yêu cầu của chính app đó, khác thì bỏ trống; không gửi thì lấy yêu cầu mà app đã nhận bằng đúng mã bản ghi đó), `metrics` = object ≤20 khóa `[a-z][a-z0-9_]{0,39}` → số nguyên 0..10^15 (từ chối chuỗi, bool, số âm, số lẻ). Mỗi lần gửi (`POST /ext/v1/results`, 1–3 tháng trong khoảng 24 tháng trước đến tháng sau, ≤500 dòng) thay toàn bộ dòng của app cho các tháng đó (ảnh chụp; khóa advisory theo app). Audit chỉ đếm (tháng, số dòng, số yêu cầu).
- **KPI phòng Marketing** (bỏ khỏi "chưa đo được"): `marketing.inquiries` = khách hỏi ghi trong ONE theo `received_at` (giờ tổ chức); `marketing.posts`, `marketing.campaign_orders`, `marketing.campaign_revenue` = tổng `posts`, `orders`, `revenue_minor` các app gửi cho tháng đó, không có app nào gửi thì để trống (không phải 0). CEO chia chưa đặt chỉ tiêu cho 4 KPI này; chủ đặt tay.
- Khóa chuẩn số liệu app nên gửi: `posts`, `posts_<kênh>`, `inquiries`, `orders` (mức A/B), `revenue_minor`. Không nhận dữ liệu khách (chỉ số).
- ONE-125 (migration 071): yêu cầu có ngân sách > 0 chỉ **owner** được gửi (admin vẫn tạo nháp và hủy được; admin bấm Gửi → 403, yêu cầu giữ nháp). Hủy được yêu cầu nháp chưa gửi (`sent_at` để trống); hạ về 070 bị từ chối khi đã có yêu cầu nháp bị hủy.
- ONE-134 (không migration): `GET /ext/v1/briefs` trả thêm yêu cầu **đã gửi rồi bị hủy** (`status: "cancelled"`) trong 30 ngày sau khi hủy, để app dừng việc đã làm cho yêu cầu đó (app marketing: đánh dấu chiến dịch, tạm dừng nếu đang chạy, không cho duyệt kế hoạch). Nháp bị hủy trước khi gửi không bao giờ tới app. `GET /org/app-briefs` trả thêm `products` (tên sản phẩm của nguồn còn hoạt động, ≤2000, ≤200 ký tự, sắp theo tên) cho ô gợi ý Sản phẩm.

## 94. Chuyển nguồn API thành nguồn chính giữ id dòng (ONE-124, issue #266, ONE-123 PR2) — E2 (migration 072, ghi dữ liệu chung)
- `POST /org/data-sources/{id}/promote` (chỉ owner): nguồn phải là `thanhduc_api` của tổ chức, đang chạy (`active`, đã xác minh), `mode=compare`, chưa có dòng riêng; sai → 409, không thấy → 404. Hàm `promote_app_source(uuid)` (SECURITY DEFINER, chỉ trong tổ chức của phiên, RLS vẫn áp dụng): mọi nguồn `postgres_ro` còn sống của tổ chức cùng thực thể (đơn: `orders` và `order_lines`) chuyển dòng sang nguồn API — chỉ đổi `source_id`, giữ `id` nên khách hỏi, Việc, tham chiếu giữ nguyên; các nguồn đó bị xóa như `DELETE /org/data-sources/{id}` (bỏ bí mật); nguồn API sang `mode=primary` và được xếp một lượt đồng bộ, lượt đó ghi đè đúng dòng cũ theo `external_id`. Audit `source.promote` (số nguồn thay, số dòng chuyển) và `source.delete` cho từng nguồn cũ (`replaced_by`).
- Vá review #264 L1: trang rỗng mà vẫn có `next_cursor`, hoặc `next_cursor` lặp lại → `provider_error`, lượt đồng bộ dừng.
- Rollback: view `one_export` còn nguyên → tạo lại nguồn `postgres_ro` (dòng mới, id mới) và xóa nguồn API; `alembic downgrade 071_brief_draft_cancel` chỉ bỏ hàm.

## 95. Tin nhắn Messenger đầu tiên của khách mới thành khách hỏi (ONE-126, issue #265) — E1 (migration 073, dữ liệu đã có, không gửi ra ngoài)

Founder 12/12/2026: người lần đầu nhắn Fanpage phải vào Việc trả lời 5 phút như khách gọi điện hay gửi form web, không ai phải gõ lại.

- **Nguồn**: `biz_conversations` của nguồn `facebook_messenger` đang chạy (§ ONE-066; đồng bộ tối thiểu 15 phút). Không đọc thêm gì từ Facebook.
- **Worker** (`MESSENGER_INTAKE_ENABLED`, mặc định bật khi `CASES_ENABLED`): mỗi 60 giây mỗi tổ chức có nguồn Messenger `active`. Lần chạy đầu của tổ chức chỉ ghi các hội thoại đang có vào `messenger_seen` (mốc bắt đầu), không mở khách hỏi. Sau đó hội thoại **chưa từng thấy**, khách nhắn trong 48 giờ và sau mốc, Trang chưa nhắn trước mốc → 1 khách hỏi: nguồn `facebook`, chi tiết `Messenger`, tên "Khách Messenger", không SĐT/MST, cần gì = tin khách đã che SĐT/email (sync che), `received_at` = lúc khách nhắn gần nhất, `ext_ref` = `fb:` + 40 ký tự hex SHA-256(source_id:mã hội thoại). Mã hội thoại và PSID không vào khách hỏi. Hạn 5 phút tính từ lúc ONE thấy (giờ làm việc). Tối đa 30 khách hỏi/giờ/tổ chức, phần dư chờ giờ sau.
- **Trang đã trả lời**: khách hỏi `new` từ Messenger (7 ngày) có `last_page_at` ≥ `received_at` + 60 giây (tin Trang trong 60 giây sau tin khách là trả lời tự động/Instant Reply, không tính) → `replied`, `first_reply_at` = `last_page_at`, Việc sang bước báo giá; audit `inquiry.stage` (`via: messenger`).
- **`messenger_seen`** (tổ chức, ref, lúc thấy, khách hỏi nếu có): chỉ thêm, không sửa/xóa (trigger). **`messenger_intake_status`**: mốc bắt đầu, lần chạy, tổng và số trong giờ hiện tại. RLS theo tổ chức. `messenger_intake_organizations()` SECURITY DEFINER (policy `sync_discovery` của `data_sources`).
- **Điền SĐT/MST sau** (`POST /org/inquiries/{id}/contact`, admin+ hoặc người được giao Việc; khác → 404): `phone` và/hoặc `tax_code` (chuẩn hóa như khi ghi, thiếu cả hai → 422), trường bỏ trống giữ nguyên. Đã ghép đơn đầu → 409 (trigger `inquiry_contact_guard` chặn cả ở CSDL). Audit `inquiry.contact` chỉ ghi cờ có/không, không ghi số. Web: ô "Thêm SĐT/MST" ở /inquiries và /my.
- Khách hỏi từ Messenger được phép thiếu SĐT/MST (form ghi tay vẫn bắt buộc một trong hai); chưa có số thì không ghép đơn đầu theo mã băm, vẫn ghép được theo mã khách hỏi (ONE-119).
- Rollback: `MESSENGER_INTAKE_ENABLED=0`; migration 073 xuống được (giữ khách hỏi đã tạo, bỏ bảng theo dõi).

## 96. App phòng ban gửi khách hỏi mới của kênh nó nối (ONE-127, issue #271) — E2 (migration 074, quyền app mới, luồng dữ liệu vào qua khóa)

Founder 12/12/2026: app marketing nối nhiều kênh hơn ONE (bình luận bài Facebook, sau này Zalo OA, sàn). Người hỏi ở các kênh đó phải vào Việc trả lời 5 phút và KPI như mọi khách hỏi khác, không ai ghi hai lần.

- **Quyền app mới** `inquiries.write` (owner bật ở App kết nối › Đổi quyền, khóa giữ nguyên).
- **`POST /ext/v1/inquiries`** (khóa app có quyền này, kiểm khóa trước khi đọc thân; 30 lần/phút/địa chỉ): `{"items": [...]}` tối đa 100, mỗi item `id` (mã của app, `[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}`, không trùng trong lượt), `source`, `detail` (≤100), `received_at` (có múi giờ), `campaign_code`, `need` (≤2000), `replied_at` (tùy chọn). Thừa trường → 422. App gửi lại các item gần đây mỗi lượt.
- **Item mới** (chưa có trong `app_inquiries` của app): nguồn thuộc `phone_call, zalo, facebook, google_maps, google_ads, referral, other` (khác → bỏ qua `source`; **`website` không tạo khách hỏi** vì form web đã vào thẳng qua §89, xem §163), hỏi trong 48 giờ (cũ hơn → `old`, tương lai quá 5 phút → `future`) → 1 khách hỏi: tên theo nguồn ("Khách Facebook"...), không SĐT/MST (điền sau, §95), `need`/`detail` che SĐT/email, mã chiến dịch chuẩn hóa (sai → bỏ), `received_at` = lúc khách hỏi, `ext_ref` = `app:` + 40 hex SHA-256(app_id:id) (mã của app không vào khách hỏi), người tạo = người đã nối app. Hạn 5 phút tính từ lúc ONE nhận (giờ làm việc), giao NV Sales ít việc nhất. Tối đa 30 khách hỏi/giờ/app, phần dư `hourly_cap` chờ lượt sau.
- **Item đã có** + `replied_at` (≥ lúc hỏi − 5 phút, khách hỏi trong 7 ngày): khách hỏi `new` → `replied`, `first_reply_at` = lúc trả lời (không sau bây giờ), Việc sang bước báo giá; audit `inquiry.stage` (`via: connected_app`). Giai đoạn khác giữ nguyên.
- Trả về `{created, replied, known, skipped: {lý do: số}}`. Audit `inquiry.create` (cờ, mã chiến dịch, số chỗ che; không nội dung) và `app_inquiries.sync` (số đếm).
- **`app_inquiries`** (tổ chức, app, mã của app, khách hỏi, lúc tạo): chỉ thêm (trigger cấm sửa/xóa), RLS theo tổ chức. Khách hỏi này cũng ra ở `/feeds/inquiries` như mọi khách hỏi (app đọc về một lần, không ghi tay lại).
- Rollback: owner bỏ quyền `inquiries.write`; migration 074 xuống được khi chưa có `app_inquiries` và không app nào giữ quyền mới.

## 97. Báo giá từ app bán hàng trên trang Báo giá (ONE-128, issue #273) — E1 (chỉ đọc dữ liệu đã đồng bộ, không migration, không gửi ra ngoài)

Founder 12/12/2026: báo giá làm trong app bán hàng (BG-…) đã về ONE (`biz_quotes`, nguồn Báo giá §90/§92) nhưng trang Báo giá chỉ hiện Việc báo giá của ONE nên trống.

- **`GET /org/synced-quotes?month=YYYY-MM`** (admin/owner; tháng mặc định là tháng hiện tại theo múi giờ tổ chức, tháng sau hoặc sai → 422): báo giá có `quoted_at` trong tháng của nguồn còn sống, mới nhất trước, tối đa 300 (`truncated`). Mỗi dòng: số báo giá (không có thì mã ngoài, cắt 40), ngày, trạng thái (`draft/sent/accepted/rejected/cancelled`, khác → null), tiền trước VAT, khách (mã + tên đã làm sạch), `one_ref` và id khách hỏi cùng mã, đơn theo sau.
- **Đơn theo sau**: đơn đầu tiên của nguồn còn sống, không hủy, đặt từ lúc báo giá đến 90 ngày sau, ưu tiên đơn mang cùng mã ONE (`extra.one_ref`, `matched_by=ref`), không có thì đơn của cùng khách (`matched_by=customer`). ONE-132 (issue #281, vá review #274 L2/I1): mỗi đơn chỉ thuộc một báo giá — báo giá mang cùng mã ONE, không có thì báo giá gần nhất trước đơn; số "đã thành đơn" đếm trên cả tháng, không chỉ 300 dòng hiện. Chỉ để xem; không đổi Việc hay khách hỏi.
- Tổng tháng: số báo giá, tiền báo giá đã gửi/khách đồng ý, số có mã ONE, số đã thành đơn, số theo trạng thái.
- Web `/quotes`: bảng "Báo giá từ app bán hàng" trên phần Việc báo giá, lọc tháng; mã ONE dẫn tới dòng khách hỏi (`/inquiries#kh-ONE-…`). Tạo/sửa báo giá vẫn trong app.
- Rollback: gỡ đường API và bảng web; dữ liệu không đổi.

## 98. AI làm thay nhân viên theo phòng (ONE-139, issue #293) — E2 (migration 075, quyền của agent trên Việc, dữ liệu R mới; không gửi ra ngoài)

Founder 12/12/2026: công ty chỉ có 1 người, cần AI nhận phần việc của nhân viên (chọn thẻ "Làm theo đề xuất" 17:15 giờ VN). Vẫn mức B: AI soạn, chủ tự gửi và bấm "Đã gửi"; ONE không gửi gì ra ngoài.

- **`agent_departments`** (tổ chức, phòng, người bật): chủ bật "AI làm thay" cho phòng `finance, sales, customer_care, marketing, operations`. RLS theo tổ chức.
- **Giao việc** (worker, `AGENT_STAFF_ENABLED`, mặc định bật khi `CASES_ENABLED`; chạy sau vòng Việc): Việc đang mở **không ai nhận** của phòng đã bật → bước nhắn tin có mẫu (dưới đây) và tổ chức có agent cùng vai trò đang chạy → giao agent; bước khác cần người (gọi, giao hàng, chủ quyết) → giao chủ; bước chờ dữ liệu (mức A có kiểm) để nguyên. Việc **do AI làm thay giao** cho agent (sự kiện `assign` của hệ thống với ghi chú cố định) mà bước mới không có mẫu, agent bị tạm dừng, hoặc không đủ dữ liệu soạn → giao chủ. Việc admin giao tay cho agent (C01) không bị đụng tới (review #296 M1). Tổ chức có nhiều agent cùng vai trò: Việc mới giao agent tạo trước; Việc đang ở agent khác còn chạy giữ nguyên. Mỗi lần giao ghi `case_events` `assign` (người làm: hệ thống) + audit `agent_staff.assign`. Tối đa 100 Việc/lượt. Bật phòng → chạy ngay một lượt.
- **Mẫu tin** (code, không model): `collect.remind1/2/3` (nhắc nợ: tên khách, số còn nợ, ngày hạn, số ngày quá hạn), `repurchase.contact` / `repurchase.follow_up` (mời mua lại: tên khách, tối đa 2 tên sản phẩm của đơn gần nhất), `quote.follow_up` (nhắc báo giá). Tên doanh nghiệp lấy từ hồ sơ. Tên khách/sản phẩm được làm sạch và che SĐT/email như tiêu đề Việc.
- **`case_drafts`** (Việc, bước, lúc vào bước, mẫu, nội dung ≤1500, agent, trạng thái `pending → sent | skipped | stale`, người/lúc quyết): một bản mỗi lần Việc vào bước. Chỉ quyết một lần (trigger `case_drafts_guard`); không sửa được nội dung; Việc rời bước, đóng hoặc đổi người → `stale`. Phân loại R (tên khách, số tiền): **chỉ owner xem**; xóa 90 ngày sau khi quyết hoặc thành `stale`; bản `pending` không xóa được. Audit `agent_staff.draft` chỉ ghi mã mẫu.
- `agent_staff_due_organizations()` SECURITY DEFINER: tổ chức có phòng đã bật hoặc có Việc mở do AI làm thay giao; đọc `case_events` qua policy `agent_staff_discovery` (SELECT cho one_owner) như các hàm discovery khác.
- **API (owner)**: `GET /org/agent-staff` (các phòng: bật/tắt, có agent, số Việc ở agent, số Việc chưa ai nhận; tin chờ gửi tối đa 200, quá hạn trước). `POST /org/agent-staff/departments` `{department, enabled}`. `POST /org/agent-staff/drafts/decide` `{ids (1–50, không trùng), decision: sent|skip}` → `sent`: Việc sang bước kế như khi người bấm "Xong" (người làm = chủ); `skip`: chủ tự làm bước này, Việc giao chủ. Bản đã quyết/không có → `failed`, Việc đã rời bước → `stale` (không chuyển). Trả `{sent, skip, stale, failed}`; audit `agent_staff.sent|skip`.
- Web `/ai-staff` "AI làm thay" (menu cùng tên): bật/tắt theo phòng, danh sách tin AI soạn (sao chép, chọn nhiều, "Đã gửi", "Tôi tự làm").
- Rollback: chủ tắt phòng (Việc đã giao giữ nguyên, có thể giao lại ở trang Việc) hoặc `AGENT_STAFF_ENABLED=0`; migration 075 xuống được khi chưa có `agent_departments`/`case_drafts`.

## 99. "Anh gọi hôm nay" và tin thay cuộc gọi (ONE-140, issue #297, ticket 3 sau §98) — E2 (đổi cách agent giao Việc; không migration, không gửi ra ngoài)

Founder 12/12/2026 (thẻ "Làm theo đề xuất", ticket 3): giới hạn cuộc gọi chủ phải làm mỗi ngày; cuộc gọi còn lại thay bằng tin nhắn khi có mẫu.

- **Bước gọi** = bước người làm có khóa `call`, `call_again`, `offer` (thu nợ, mời mua lại, báo giá, gọi lại khách cũ, chào khách lớn) của Việc chưa ai nhận ở phòng đã bật, hoặc Việc đang ở agent.
- **Giao chủ tối đa 5 cuộc/ngày** (`CALLS_PER_DAY`, ngày theo múi giờ tổ chức; đếm sự kiện `assign` của hệ thống ghi "Anh gọi hôm nay"), khoản tiền lớn nhất trước (thu nợ: số còn nợ; khác: 0), rồi theo lúc vào bước. Vượt suất: Việc ở lại agent chờ ngày sau; riêng thu nợ, agent soạn thêm một tin `collect.call_msg` (hỏi ngày khách thanh toán) — "Đã gửi" chuyển Việc sang `remind3` như khi gọi mà khách không hứa.
- **Không hai tin trong 48 giờ** cho cùng một Việc: agent không soạn tin mới khi tin trước của Việc được đánh dấu đã gửi dưới 48 giờ.
- `GET /org/agent-staff` thêm `calls` (Việc ở bước gọi đang giao cho chính chủ, quá hạn trước, tối đa 50), `calls_per_day`, `calls_today`. Web `/ai-staff` thêm khối "Anh gọi hôm nay"; kết quả cuộc gọi vẫn ghi ở trang Việc.
- ONE-142 (review #298 L1): phòng đã bật nhưng không có agent đang chạy thì bước gọi vẫn chỉ giao chủ trong trần 5 cuộc/ngày; phần dư để trống chờ suất hôm sau (không giao chủ ngoài trần). Có test cho mốc đầu ngày của `calls_today` và lọc người nhận của danh sách gọi.
- ONE-143 (review #300 L1): Việc ở bước gọi do agent đã tạm dừng giữ cũng đi qua trần 5 cuộc/ngày; phần dư nằm yên chờ suất hôm sau, agent đã dừng không soạn tin.
- Rollback: như §98 (tắt phòng hoặc `AGENT_STAFF_ENABLED=0`).

## 100. Sửa tin và "Soạn lại" tin AI soạn (ONE-146, ticket sau §99) — E2 (migration 076, cột và quyền mới; không gửi ra ngoài)

Founder 12/12/2026 18:59 VN (thẻ "Nút Soạn lại trên trang AI làm thay nên làm gì?", chọn "Cả hai").

- **Sửa tin:** chủ sửa chữ của tin đang chờ (`POST /org/agent-staff/drafts/{id}/edit`, owner, 1–1500 ký tự). Lần sửa đầu giữ chữ AI viết ở `case_drafts.original_body` (để sau này học theo ADR-0007 D6); `edited_by`, `edited_at` ghi người sửa. "Đã gửi" ghi nhận đúng bản đang lưu.
- **Soạn lại:** AI viết lại bằng **cùng mẫu** từ số liệu mới nhất (`POST /org/agent-staff/drafts/{id}/redraft`, owner), ví dụ khách vừa trả một phần nợ. Bản chủ sửa bị thay; `original_body` giữ nguyên. Không có dữ liệu → 409 `no_data`, tin giữ như cũ. Không gọi model.
- Chỉ tin `pending` mà Việc vẫn ở đúng bước đó và vẫn do agent giữ; tin đã quyết hoặc Việc đã đổi bước → 409. Không thấy → 404. Admin/operator/viewer → 403.
- **DB (076_draft_edit):** one_app được UPDATE `body, original_body, edited_by, edited_at`. Trigger `case_drafts_guard`: tin chờ chỉ đổi chữ (không đổi Việc, bước, mẫu, agent, ngày tạo, không mang quyết định); tin quyết đúng một lần và không đổi chữ khi quyết; tin đã quyết không sửa được. Audit `agent_staff.edit` (mẫu, độ dài) và `agent_staff.redraft` (mẫu): không lưu chữ.
- Web `/ai-staff`: mỗi tin là ô sửa được, nút **Lưu bản sửa**, **Soạn lại**, Sao chép (chép chữ đang có trong ô, xem ONE-148).
- ONE-148 (review #310): migration 077_draft_original_guard: `original_body` chỉ được ghi một lần, bằng chữ mà lần sửa đầu thay đi, sau đó không đổi (kể cả về NULL). Nút Sao chép lấy chữ đang có trong ô (kể cả chưa Lưu). Test thêm: Việc vào lại bước / đổi người giữ → 409; mẫu của bước đổi → Soạn lại 409 `step`.
- Rollback: downgrade 076 từ chối khi đã có tin được sửa; ẩn nút bằng cách revert web.

## 101. Quy tắc tự quyền A+ chạy thử (ONE-149, ADR-0007 C12; GOVERNANCE v0.5 "Gửi theo quy tắc tự quyền (A+)", ADR-0005 D9) — E2 (migration 078, bảng và quyền mới; không gửi ra ngoài)

Founder 12/12/2026 20:01 VN: "làm c12". Bản 1 chỉ **chạy thử**: không có kênh gửi thật nào; chủ vẫn tự gửi mọi tin.

- **Loại quy tắc:** chỉ `collect_remind` (nhắc nợ khách đã mua hàng; mẫu `collect.remind1/2/3`, `collect.call_msg`). Kênh chỉ `dry_run`. Mời mua lại, câu xác nhận khách hỏi mới và kênh Zalo ZNS để PR sau.
- **Giới hạn (khớp luật):** 1–200 tin/ngày; khoản nợ ≤ 5.000.000 đ; giờ 8–20 (giờ tổ chức, từ < đến); hiệu lực 1–30 ngày tính từ lúc duyệt. Không gửi hai tin trong 48 giờ cho một Việc (giữ quy tắc §99).
- **Đề xuất và duyệt:** `POST /org/autonomy/rules` (owner) → agent phòng Tài chính là người đề xuất (task `draft` + approval `autonomy.rule`, TTL 24 giờ, payload gồm hash từng mẫu = sha256 mã nguồn hàm soạn). Chỉ **owner** duyệt (`POST /org/approvals/{id}/decide`; admin → 403); người dùng không tạo được approval `autonomy.*` trực tiếp. Lúc duyệt kiểm lại payload/hash và mẫu chưa đổi (khác → 409). Duyệt → `active`, `valid_until` = lúc duyệt + số ngày; từ chối → `rejected`.
- **Chạy (cùng vòng AI làm thay, mỗi lượt worker):** hết hạn → `expired`; mẫu đổi → `paused` (`template_changed`); ngoài giờ → bỏ qua. Mỗi tin `pending` của Việc do agent giữ, đúng quy trình/mẫu, nợ còn ≤ trần → ghi một dòng `autonomy_sends` (`mode='dry_run'`, hash nội dung, số tiền); tin vẫn `pending`, Việc không tự chuyển bước. Đủ hạn mức ngày mà còn tin → quy tắc `paused` (`limit`), chạy lại = duyệt quy tắc mới. Audit `autonomy.propose|send|pause|stop_all`.
- **Chỉ chữ mẫu viết (review #316 M1, GOVERNANCE A+ điều 1):** tin chủ đã sửa (kể cả Soạn lại sau khi sửa: `original_body` khác NULL) không bao giờ vào quy tắc. Trước khi ghi, ONE soạn lại tin bằng đúng mẫu với số liệu hiện tại; chữ khác (khách vừa trả bớt, sang ngày khác) → bỏ qua, tin ở lại cho chủ (bấm Soạn lại để quy tắc lấy được). Hash mẫu gồm mã nguồn hàm soạn và mọi hàm phụ của `agent_staff` nó gọi (`_vnd`, `_business`, `_customer`…).
- **Một quy tắc chạy cho mỗi loại** (review #316 I3): đề xuất hoặc duyệt khi đã có quy tắc cùng loại đang chạy → 409 `running`; DB có unique index. Trigger chỉ cho `pending → active` khi approval `autonomy.rule` cùng hash đã được **owner** duyệt và `approved_by` = người duyệt (I2).
- **Dừng:** `POST /org/autonomy/rules/{id}/pause` (owner; không có → 404, không đang chạy → 409), `POST /org/autonomy/stop-all` (owner, "Dừng tất cả tự quyền", trả `{paused}`). Không có đường bật lại.
- **DB (078_autonomy_rules):** `autonomy_rules` (RLS tổ chức; trigger: không xóa, chỉ `pending → active|rejected`, `active → paused|expired`, thông số và thông tin duyệt không đổi sau khi chạy; one_app chỉ UPDATE cột trạng thái). `autonomy_sends` chỉ thêm (không sửa/xóa; `draft_id` không khóa ngoại vì tin bị xóa sau 90 ngày, duy nhất).
- `GET /org/autonomy` (owner): quy tắc (kèm số tin hôm nay), danh sách "Đã tự làm hôm nay" (kèm chữ tin), giới hạn.
- Web `/ai-staff`: khối **Tự quyền (A+)** (bảng quy tắc, Dừng, Dừng tất cả tự quyền, form tạo quy tắc gửi sang Chờ duyệt) và **Đã tự làm hôm nay**. Trang Chờ duyệt hiện thông số quy tắc; chỉ owner thấy nút Duyệt.
- **Điều kiện chặn của PR kênh thật** (review #316 L1, I1, I4): cầu dao còn thiếu và phải có trước khi bất kỳ kênh nào ngoài `dry_run` được thêm: dừng khi khách phàn nàn, tin bị trả về/đánh dấu spam, Auditor gắn cờ; quy tắc 48 giờ giữa hai tin của một Việc phải tính cả lần tự gửi; lượt quét không được để tin vượt trần nợ chiếm hết 200 chỗ (hiện chỉ ảnh hưởng chạy thử). Giờ gửi tính theo múi giờ của tổ chức.
- Rollback: Dừng tất cả tự quyền; downgrade 078 từ chối khi đã có quy tắc.


## 102. Tiền về và phiếu dịch vụ từ app bán hàng (ONE-152, issue #321) — E2 (migration 079, cột và bảng mới; không gửi ra ngoài, không gọi model)

Founder 13/12/2026 12:36 VN ("đồng ý" việc 1 sau khi rà 4 app care/zalo/quantri/marketing): dùng Báo thu (`biz_receipts`) và phiếu dịch vụ (`biz_service_tickets`) đã đồng bộ từ ONE-123.

- **Lỗi được sửa:** `/one/v1/receivables` chỉ liệt kê chứng từ còn nợ, nên khoản khách trả đủ bị xóa khỏi `biz_receivables` và Việc Thu nợ (P6) đóng `not_needed` không có số tiền.
- **Công nợ mang chứng từ gốc:** `biz_receivables.source_type` (`order` | `service_ticket` | `opening_debt`) và `source_external_id`, cùng cách Báo thu ghi chứng từ. Nguồn API app tự điền; bảng tính có thể ánh xạ (tùy chọn). Loại ngoài danh sách hoặc thiếu một nửa → cả hai NULL.
- **`collection_subjects`** (một dòng mỗi Việc Thu nợ, ghi lúc mở): mã khoản nợ, chứng từ, số còn nợ lúc mở, tổng Báo thu đã xác nhận của chứng từ lúc mở (`receipts_at_open_minor`), `missing_since`. RLS tổ chức; one_app chỉ INSERT lúc mở và UPDATE `missing_since`.
- **Đóng Việc khi khoản nợ biến khỏi nguồn:** số thu nhờ Việc = tổng Báo thu `confirmed` (nguồn còn sống, đúng chứng từ, mọi ngày nhận tiền) bây giờ trừ tổng lúc mở (review #322 M1: khách trả hôm trước, Báo thu xác nhận sau khi mở Việc vẫn được tính). Đủ số còn nợ lúc mở → `paid`; ít hơn → `partly_paid` (phần còn lại nguồn đã tất toán cách khác: trả hàng, giảm giá). Chưa có → ghi `missing_since`, chờ ít nhất 3 giờ **và** một lượt đọc Báo thu sau mốc đó (tối đa 48 giờ; không có nguồn Báo thu thì chỉ chờ 3 giờ), rồi `not_needed`. Khoản nợ hiện lại → `missing_since` về NULL (review #322 L1). Việc mở trước ONE-152 hoặc khoản nợ không có chứng từ: như cũ.
- **Số liệu** (`GET /org/business-metrics`): `cash_in` = Báo thu đã xác nhận trong kỳ theo `received_on` (số phiếu, tổng, tách thu đơn / phiếu dịch vụ / nợ đầu kỳ) + Báo thu đang chờ xác nhận (hiện tại); `service` = phiếu mở trong kỳ, phiếu xong trong kỳ và doanh thu (trước VAT), hỏng/hủy, phiếu đang mở, mở quá 7 ngày. Agent nhận các số này dưới tên `cash_in.*`, `service.*`. Không có tên khách.
- **Bảng điều hành tuần:** khối "Tiền về và phiếu dịch vụ" (tuần này / tuần trước / thay đổi) và cờ `service_open_long` (mức 3) khi có phiếu mở quá 7 ngày. Trang Số liệu thêm khối tương ứng.
- Ngoài phạm vi: Việc hỏi thăm/bán thêm sau phiếu xong (chờ chủ chốt chia việc với Zalo OA của app), gửi Zalo, các đường tài chính khác của /one/v1.
- Ghi chú (review #322 I1): khi khoản nợ còn trong nguồn và đủ tiền, số ghi vẫn là `paid_minor` (tổng đã trả, như ONE-084); hai nhánh tính khác nhau, để thống nhất ở ticket sau.
- Rollback: downgrade 079 từ chối khi `collection_subjects` có dòng (review #322 L2); revert web.


## 103. Gửi tin AI soạn qua Zalo của app bán hàng (ONE-153) — E2 (migration 080, bảng và quyền mới; ONE không tự gửi ra ngoài)

Founder 13/12/2026 13:23 VN ("đồng ý" việc 4 sau khi rà 4 app): nhắc nợ, nhắc mực, hỏi thăm sau sửa do ONE quyết danh sách và giao Việc; app bán hàng chỉ là nơi gửi Zalo. Việc 2 (tin ONE duyệt đi qua Zalo của app) làm cùng.

- **Chủ duyệt từng tin (GOVERNANCE, ADR-0005):** ở `/ai-staff`, mỗi tin `pending` có nút **Gửi qua Zalo** (owner; `POST /org/agent-staff/drafts/{id}/zalo` `{body?}`). Nút gửi kèm chữ đang có trong ô; chữ khác bản đã lưu thì ONE lưu bản sửa trước (như Lưu bản sửa) rồi mới xếp hàng, nên khách nhận đúng chữ chủ thấy (review #324 L1). Nút chỉ hiện khi tổ chức có đúng một app kết nối còn hiệu lực có quyền `messages.send` (0 → 409 `no_app`, nhiều → 409 `many_apps`). Bấm = duyệt gửi đúng chữ đang có; không có quy tắc A+ nào đi qua đường này.
- **Khách (review #324 M1):** chủ gắn app gửi với **nguồn khách** của nó (`connected_apps.customer_source_id`, `POST /org/apps/{id}/customer-source`, owner; trang App kết nối › Nguồn khách). Chưa gắn → 409 `no_source`. Mã khách (`biz_customers.external_id`) lấy từ đối tượng của Việc (khoản nợ → khách, hoặc Việc theo khách) và **chỉ khi khách đồng bộ từ đúng nguồn đó** (nguồn đang chạy); khách của nguồn khác (Excel, KiotViet… có thể trùng mã với người khác trong app) → 409 `no_customer`. `app_outbox.source_id` ghi nguồn. ONE không gửi SĐT, tên hay chat id; app tự tìm chat Zalo đã gắn với mã khách.
- **`app_outbox`** (một dòng mỗi lần giao): `draft_id`, `case_id`, `app_id`, `customer_code`, `template_key`, chữ tin (≤ 1500) + sha256, trạng thái `queued → claimed → sent | no_chat | failed`, `queued → cancelled`. Mỗi tin chỉ một dòng đang sống (queued/claimed). Trigger: chữ, khách, nguồn, app không đổi; dòng đã đóng không sửa; dòng đang ở app (queued/claimed) không xóa được (review #324 I6). RLS tổ chức; one_app chỉ đổi cột trạng thái. Hạn 100 tin/ngày/tổ chức (429 `limit`).
- **Trong lúc app giữ tin** (queued/claimed): Đã gửi tay, Tôi tự làm, Sửa, Soạn lại và chạy thử A+ đều không đụng tin đó (409 `queued`). Chủ **Lấy lại** được khi app chưa nhận (`POST …/zalo-cancel` → `cancelled`); app nhận quá 1 giờ chưa báo → Lấy lại đóng dòng `failed` để chủ tự gửi.
- **App (khóa `one_app_…`, quyền `messages.send`):** `POST /ext/v1/outbox/take` (POST vì lấy là đánh dấu đã nhận, review #324 I3) trả tối đa 20 tin (id, customer_code, kind, text) và đánh dấu `claimed`; tin claimed quá 15 phút chưa báo được trả lại lần sau, nên **app phải chống gửi trùng theo id** (ghi id trước khi gửi). Tin queued mà Việc đã đi bước khác → tự `cancelled`, không trả cho app. `POST /ext/v1/outbox/{id}/result` `{result: sent|no_chat|failed, app_ref?}`: `sent` → ONE ghi tin đã gửi (người duyệt là chủ đã bấm) và Việc sang bước kế như bấm Đã gửi; `no_chat` (khách chưa gắn Zalo) / `failed` → ghi chú vào Việc, tin quay lại chủ (trang hiện trạng thái). Báo lại cùng kết quả → trả như cũ; khác → 409.
- Web: `/ai-staff` (nút, trạng thái, Lấy lại), `/apps` thêm quyền "Gửi Zalo tin anh/chị đã duyệt" (app mới mặc định không tick). Audit `app_outbox.queue|cancel|sent|no_chat|failed`.
- Ngoài phạm vi: ZNS theo đợt (Zalo OA của app vẫn giám đốc duyệt trong app), báo cáo sáng, tắt các việc nhắc trùng ở app (làm ở PR app), khách lạ nhắn Zalo Bot thành khách hỏi.
- **Không để tin nằm mãi** (review #324 @407dbec M1): mỗi lượt AI làm thay, tin `queued` của nháp không còn chờ gửi hoặc của app đã ngắt → `cancelled`; tin `claimed` của app đã ngắt, hoặc của nháp không còn chờ gửi mà app nhận quá 1 giờ chưa báo → `failed`. Ngắt app làm việc này ngay. Bước dọn nháp 90 ngày bỏ qua nháp còn tin đang ở app; dòng đang ở app không xóa được.
- Nguồn khách chỉ kiểm lúc xếp hàng (review #324 I1): đổi/gỡ nguồn sau đó không rút tin đã xếp (chủ đã duyệt từng tin; muốn rút thì Lấy lại).
- Ghi chú (review #324 I2): đường này không qua `approvals`/`outbound_actions` của ADR-0005 D1; quyết định của chủ là cú bấm Gửi qua Zalo (`queued_by` + audit `app_outbox.queue`). Cần một dòng trong ADR-0005 (E1, chờ Founder).
- Rollback: thu hồi quyền `messages.send` của app; downgrade 080 từ chối khi `app_outbox` có dòng hoặc còn app giữ quyền này.


## 104. Cuộc gọi mực, hợp đồng mực và máy tại khách từ app bán hàng; nhắc mua lại đúng khách (ONE-154) — E2 (migration 081, bảng mới; không gửi ra ngoài, không gọi model)

Founder 13/12/2026 15:20 VN (thẻ việc 5, chọn "Nhắc mực đúng khách"): kéo `/one/v1/ink-calls`, `/one/v1/contracts`, `/one/v1/equipment` vào ONE để Việc "Khách đến hạn mua lại" (P1) không nhắc khách nhân viên vừa gọi hoặc khách đang có hợp đồng mực.

- **Thực thể mới** (chỉ nguồn API app `thanhduc_api`, chế độ `primary`; không có nguồn cũ để so; ràng buộc `data_sources_app_only_entities`):
  - `ink_calls` → `biz_ink_calls`: khách, `called_at`, `result` (`dat_muc` | `hen_lai` | `khong_nghe` | `con_muc` | `chuyen_noi_khac`; khác → NULL). Không giữ ghi chú, mã nhân viên gọi.
  - `contracts` → `biz_contracts`: số, khách, `status` (`sent` | `active` | `stopped`), `signed_on`, `apply_until`, `valid_until`, `stopped_at`. Không giữ người liên hệ, nội dung, token, % chiết khấu.
  - `equipment` → `biz_equipment`: serial (`external_id`), khách, sản phẩm, model, `warranty_until`, `support_until`, `active`. Không giữ ghi chú, nơi đặt, người giữ. Chưa dùng ở đâu (để Việc sau: nhắc theo model máy, hết bảo hành).
  - Đọc trọn mỗi lượt như các thực thể API khác: dòng app xóa thì ONE xóa; khách/sản phẩm biến mất thì cột liên kết về NULL; nguồn xóa quá 30 ngày thì dọn.
- **P1 không mở Việc** cho khách: có cuộc gọi `dat_muc`/`hen_lai`/`con_muc` trong 14 ngày; `chuyen_noi_khac` trong 90 ngày; hoặc hợp đồng `active` còn hạn (`apply_until` trống hoặc ≥ hôm nay). `khong_nghe` không tính. Chỉ dữ liệu của nguồn còn sống.
- **P1 đang mở tự đóng** khi app ghi cuộc gọi sau lúc mở Việc: `con_muc` → `not_needed`, `chuyen_noi_khac` → `bought_elsewhere` (ghi chú nói rõ nguồn là app bán hàng). `dat_muc` vẫn chờ đơn như cũ (đóng `ordered` khi đơn về).
- Web: trang Số liệu hiện tên 3 thực thể. Tạo nguồn: như các nguồn API khác, `config.mode = "primary"`, cùng khóa `tdai_` (quyền `one_read`).
- Rollback: xóa 3 nguồn; downgrade 081 từ chối khi còn nguồn của 3 thực thể này.

## 105. Hiệu quả ONE: nhóm đối chứng khách cũ và báo cáo tiền mang về (ONE-155) — E2 (migration 082, bảng mới; không gửi ra ngoài, không gọi model)

Founder 13/12/2026 (thẻ quyết định, chọn "10%, chỉ khách cũ, trừ thu nợ"): đo ONE mang về bao nhiêu tiền, so với nhóm đối chứng không làm gì.

- **Nhóm đối chứng (chỉ khách cũ):** khi khách đủ điều kiện cho Việc P1 "Khách đến hạn mua lại", "Gọi lại khách lâu không mua" hoặc "Chào máy in / hợp đồng mực khách lớn", ONE giữ `holdout_pct` % khách (mặc định 10, 0–20) **không mở Việc**. Chọn bằng băm SHA-256 của (tổ chức, khách, quý theo giờ VN): cùng khách cùng nhóm cho cả 3 Việc trong quý, đổi mỗi quý. Lượt mở Việc đi theo thứ tự ứng viên của nó và ghi khách đối chứng ở đúng chỗ gặp (hai nhóm cùng thứ hạng); khách đối chứng không chiếm chỗ trong hạn mức ngày, không bị xét lại cho Việc nào trong 3 Việc trong thời gian nghỉ (cool-down) của Việc đang xét (review #328 M1: như khách nhóm có Việc đang mở bị coi là bận). Dòng tổng đếm mỗi khách một lần (lần đến lượt đầu trong kỳ).
- **Không đối chứng:** thu nợ (mọi khoản nợ vẫn đòi), khách hỏi/khách mới (mọi khách hỏi vẫn trả lời), Việc báo giá, giao mực định kỳ, Agent Sales soạn tin bỏ qua khách đối chứng ghi trong 90 ngày (review #328 L2).
- **Bảng mới:** `effect_settings` (owner đặt %, audit `effect.settings`), `effect_assignments` (mỗi lần khách đến lượt: Việc, khách, nhóm `one`|`control`, % lúc đó, thời điểm, Việc đã mở). Chỉ thêm, không sửa/xóa; RLS theo tổ chức. Downgrade 082 từ chối khi còn dữ liệu.
- **Báo cáo** `GET /org/effect?month=` (admin+), web "Hiệu quả ONE" (Điều hành): khách đến lượt trong kỳ, đã đủ 30 ngày: tỷ lệ mua và tiền mua trong 30 ngày sau (đơn không hủy, nguồn còn sống) của mỗi nhóm; **tiền thêm nhờ ONE = (tiền mỗi khách có Việc − mỗi khách đối chứng) × số khách có Việc**, chỉ khi nhóm đối chứng ≥ 20 khách đủ 30 ngày (không thì "chưa đủ mẫu"). Cộng thêm đơn đầu của khách mới (`inquiries.counted_new`, theo nguồn). Nợ thu xong qua Việc thu nợ (đóng `paid`/`partly_paid`, tiền tính tối đa bằng số nợ lúc mở Việc) hiện riêng, không cộng vào tiền thêm. Hai khối: tháng chọn và từ khi bắt đầu đo.
- `POST /org/effect/settings` (owner): `{holdout_pct: 0..20}`. 0 = tắt đối chứng.
- Rollback: đặt 0% (không mở thêm đối chứng); downgrade chỉ khi đã xuất/xóa dữ liệu.

## 106. Video ngắn trong lịch nội dung, app Marketing đọc và báo số (ONE-156) — E2 (migration 083, cột và quyền mới; ONE không gửi ra ngoài, không gọi model)

Founder 13/12/2026 18:38–18:39 VN ("đồng ý", "làm luôn"): ONE lập kế hoạch video theo tháng → anh viết kịch bản bằng skill video → làm video (Flow + CapCut) → tải lên app Marketing → app đăng → số liệu về ONE.

- **Lịch nội dung** (`content_plan_items`, §ONE-050): thêm kênh `video` (`video_per_week` 0–7 khi lập lịch; form cũ không gửi trường này = 0). Mục video có `product` (≤200), `key_message` (≤500, bắt buộc khi sửa), `cta` (≤200), `platforms` (1–4 trong `tiktok`, `reels`, `shorts`, `facebook`; chỉ mục video có, ràng buộc DB). Mã chiến dịch `ONE-…` của mục là mã nội dung khách đọc khi đặt hàng. Chủ đề mặc định lấy như bài (sản phẩm bán chạy 90 ngày trước, rồi từ khóa Search Console), chữ do code soạn, không giá, không SĐT; chủ sửa. Chữ chủ sửa ở mục video (cả chủ đề, từ khóa — ONE-157) được che SĐT/email (như yêu cầu chiến dịch §93) vì app đọc được.
- **Bản giao kịch bản** (`script_brief`, Markdown do code tạo mỗi lần đọc, không lưu): ngày, chủ đề, sản phẩm, từ khóa, ý chính, câu kêu gọi, kênh, khuôn 9:16 30–60 giây, mã nội dung. Web hiện trong ô chép được để dán vào skill video.
- **App đọc** (quyền mới `content.read` của App kết nối): `GET /ext/v1/content-plan?month=YYYY-MM&channel=video` (tháng trước đến 2 tháng tới; kênh khác 422) → `items[]`: `id, planned_on, topic, product, keyword, key_message, cta, platforms, campaign, status, app_ref, script_brief, taken_by_other_app`. Có cả mục `skipped` để app dừng việc đã làm. `app_ref` chỉ hiện khi chính app này đã nhận. Không có dữ liệu khách.
- **App nhận**: `POST /ext/v1/content-plan/{id}/accept {"app_ref": "<mã bản ghi của app>"}` → `accepted`. Lặp lại cùng mã: không đổi. Mục đã có app/mã khác, hoặc một mã app đã dùng cho mục khác: 409. Mục bỏ qua: 409. Không phải mục video: 404. Ghi `app_id, app_ref, accepted_at` (cả ba hoặc không, DB ràng buộc; một mã của một app chỉ một mục). Nhật ký `content_plan.app_accept`.
- **App bỏ qua / khôi phục** (ONE-182, 19/12/2026, cho app PR DICH-VU-SEO #218 nút "Bỏ video" / "Khôi phục"): `POST /ext/v1/content-plan/{id}/skip` và `.../unskip` `{"app_ref": "<mã bản ghi>"}`, cùng quyền `content.read`, mục video và Zalo OA. Chỉ app đã nhận mục với đúng mã; app khác, mã khác, mục chưa nhận, kênh khác, không có mục → 404 `not_found` (không lộ mục của app khác); mã sai mẫu → 422. `skip`: `planned → skipped`, `unskip`: `skipped → planned`; đã ở trạng thái đích → 200 không đổi, không ghi nhật ký. Không xóa dòng, giữ `app_id/app_ref`. Bỏ qua đi chung hàm `content_plan.settle_status` với nút Bỏ qua của chủ (bài Zalo OA bị bỏ qua mất dấu phát rộng; khôi phục không tự gắn lại). Trả `{"id", "status": "skipped" | "planned"}`. Nhật ký `content_plan.app_skip` / `content_plan.app_unskip` kèm `app_id, app_ref`.
- **Ai bỏ qua** (ONE-188, migration 111, founder 19/12/2026 chọn "Chỉ khôi phục mục app tự bỏ"): cột `skipped_by_app` (true chỉ khi mục đang `skipped` và app đã nhận bỏ qua; DB ràng buộc). App chỉ `unskip` được mục chính app bỏ qua; mục chủ bấm Bỏ qua trên ONE → 409 `owner_skipped`, chỉ chủ khôi phục. Chủ đổi trạng thái (bỏ qua hoặc khôi phục) luôn đặt lại `false`; chủ sửa chữ mục app đã bỏ qua thì giữ nguyên. Mục bỏ qua trước migration tính là chủ bỏ. Rollback: downgrade 111 xóa cột (mất thông tin ai bỏ qua, mục giữ nguyên trạng thái).
- **Kết quả**: app gửi qua `/ext/v1/results` (§93) dòng `id = app_ref`, số `posts_video` (lượt đăng video trong tháng) và `video_views` (lượt xem đã ghi). Lịch hiện ở mục: tên app, tổng lượt đăng, lượt xem (cộng mọi tháng app đã gửi). KPI mới phòng Marketing: `marketing.videos` (tổng `posts_video`), `marketing.video_views` (tổng `video_views`), như `marketing.posts`.
- Trạng thái mục video trên web: `planned` (chưa app nhận), `in_app` (app đã nhận), `skipped`.
- Rollback: downgrade 083 từ chối khi còn mục video hoặc app có quyền `content.read` (bỏ quyền ở App kết nối, xóa mục video trước).

## 107. Bản tin sáng gửi Zalo cho giám đốc qua app bán hàng (ONE-158) — E2 (migration 084, quyền mới; ONE không gửi ra ngoài, không gọi model)

Founder 14/12/2026 23:24 VN (thẻ quyết định, chọn "Chỉ giữ bản ONE"): một bản báo cáo sáng là bản tin sáng của ONE, đi Zalo nhờ app bán hàng; báo cáo sáng 07:30 riêng của app tắt (app: `TD_ONE_QUYET_NHAC=true`).

- **Quyền mới `reports.read`** của App kết nối ("Đọc bản tin sáng để gửi Zalo cho giám đốc"). Không tick sẵn khi thêm app (như `messages.send`).
- **App đọc**: `GET /ext/v1/morning-brief` → `{day, text}`: bản tin sáng **đã lưu** hôm nay (ngày giờ VN, ONE lưu lúc 07:45, §ONE-082) thành một tin chữ (`briefing.zalo_text`): các số đầu tháng (thực tế / chỉ tiêu / dự phóng / trạng thái), số Việc (mở, quá hạn, chờ chủ, chưa giao, chờ duyệt), KPI chậm khác, tối đa 5 việc nên làm, tối đa 3 Việc chờ chủ quyết (tên Việc nội bộ), dưới 1.800 ký tự. Số do code tính từ bản đã lưu; không model, không link. Chưa có bản hôm nay → 404 `not_ready` (app hỏi lại sau). Khóa thiếu quyền / đã thu hồi → 401. Tổ chức khác không đọc được.
- App chỉ gửi tin này cho giám đốc của chính công ty (Zalo đã gắn), không bao giờ gửi khách.
- Rollback: bỏ quyền `reports.read` ở App kết nối; downgrade 084 từ chối khi còn app giữ quyền này.

## 108. Bài Zalo OA và broadcast trong lịch nội dung, app Marketing đọc và báo số (ONE-159, issue #335) — E2 (migration 085, cột mới; ONE không gửi ra ngoài, không gọi model)

Founder 15/12/2026 (thẻ chọn 00:10 VN, hỏi lại 00:13 VN): app Dịch vụ SEO soạn, đăng bài Zalo OA và gửi broadcast sau khi anh duyệt trong app; ONE vẫn lên kế hoạch và thống kê.

- **Lịch nội dung**: thêm kênh `zalo_oa` (`oa_per_week` 0–7 khi lập lịch; form cũ không gửi = 0) và cột `broadcast` (chỉ mục `zalo_oa` được `true`, ràng buộc DB). Khi lập: `oa_broadcasts` 0–4 mục OA được đánh dấu, chia đều trong tháng (cần `oa_per_week` > 0). Chủ bật/tắt `broadcast` ở từng mục; tối đa `MAX_BROADCASTS` = 4 mục không bỏ qua mỗi tháng (409 khi đủ). Bỏ qua mục thì bỏ luôn dấu broadcast; mục đã bỏ qua không đánh dấu được (422). Hạn mức broadcast thật của Zalo do app kiểm khi gửi.
- Mục OA có `product`, `key_message`, `cta` như video, không có `platforms`; chữ chủ sửa được che SĐT/email như mục video vì app đọc được. Không có bản giao kịch bản.
- **App đọc**: `GET /ext/v1/content-plan?month=YYYY-MM&channel=zalo_oa` (cùng quyền `content.read`) → `items[]`: `id, planned_on, topic, product, keyword, key_message, cta, campaign, status, app_ref, broadcast, taken_by_other_app`. **App nhận**: cùng `POST /ext/v1/content-plan/{id}/accept` như video (mục OA được nhận; bài website/Facebook vẫn 404).
- **Kết quả**: app gửi qua `/ext/v1/results` dòng `id = app_ref` với `oa_posts` (bài đã đăng trong tháng) và `oa_broadcasts` (đợt broadcast đã gửi); mục trong lịch hiện tên app, tổng bài, tổng đợt. Số người quan tâm gửi `oa_followers` trên **một** dòng mỗi tháng (ví dụ `id = OA-FOLLOWERS`), số cuối tháng.
- **KPI Marketing mới**: `marketing.oa_posts` (tổng `oa_posts`), `marketing.oa_broadcasts` (tổng `oa_broadcasts`), `marketing.oa_followers` (loại mức, không dự phóng; trống khi app chưa gửi tháng đó).
- Rollback: downgrade 085 từ chối khi còn mục `zalo_oa` (xóa mục trước).

## 109. Đánh giá Google từ app Marketing vào CSKH, chủ duyệt trả lời, app đăng (ONE-160, issue #337) — E2 (migration 086, bảng và quyền mới; ONE không gọi Google, không gọi model mới)

Founder 15/12/2026 13:51 VN (thẻ quyết định, chọn "App Marketing giữ kết nối, ONE duyệt"): app Dịch vụ SEO giữ kết nối Google Business Profile duy nhất (OAuth của chủ); ONE không đăng nhập Google lần hai. ONE quyết và chủ duyệt từng câu trả lời; app chỉ đọc và đăng.

- **Quyền mới** của App kết nối: `reviews.write` ("Gửi đánh giá Google (không tên người đánh giá)") và `reviews.reply` ("Đăng lên Google câu trả lời đánh giá anh/chị đã duyệt", không tick sẵn khi thêm app).
- **App gửi**: `POST /ext/v1/reviews` `{items: [...]}` tối đa 300 mục mỗi lần, gửi lại mỗi lượt: `id` (reviewId của Google), `location` (`accounts/<số>/locations/<số>`), `rating` 1–5, `comment` (≤ 4000), `created_at` (có múi giờ), `replied`, `replied_at`, `reply_state` (`PENDING|APPROVED|REJECTED`). Trường khác (tên, ảnh người đánh giá…) bị từ chối 422. Nội dung che SĐT/email trước khi lưu (`app_reviews`). Trùng `id` trong một lần → 422; `id` đã có → cập nhật.
- **Trang CSKH** (`/org/support`, admin+): đánh giá từ app hiện cùng đánh giá của nguồn cũ (ONE-055), số liệu 90 ngày gộp cả hai. Mỗi đánh giá từ app có `origin = "app"`, `draft` (nháp mới nhất của agent Customer Care trong 14 ngày, agent vẫn chỉ thấy số sao trừ khi policy có `review_comment`) và `reply` (trạng thái câu trả lời gần nhất).
- **Chủ duyệt** (owner): `POST /org/support/reviews/{id}/reply {body}` (1–4000 ký tự, đúng chữ chủ thấy) → hàng chờ `review_replies` (chữ và hash không đổi được). Một đánh giá chỉ một câu đang chờ (409). App của đánh giá phải còn hoạt động và có `reviews.reply` (409 `no_app`). Tối đa 50 câu/ngày (429). `POST .../reply/cancel`: lấy lại khi app chưa nhận, hoặc app nhận quá 1 giờ không báo (ghi `failed`/`taken_back`, có thể đã đăng).
- **App đăng**: `POST /ext/v1/review-replies/take` → `items[]`: `id, review_id, location, text`; app gọi updateReply của Google (gửi lại cùng chữ chỉ ghi đè, không trùng). Câu nhận mà 15 phút chưa báo được giao lại cùng `id`. `POST /ext/v1/review-replies/{id}/result {result: posted|failed, error?}` (`error` dạng `[a-z0-9_]{1,40}`, ví dụ `quota`, `not_found`, `auth`). `posted` → đánh giá thành đã trả lời (`PENDING` tới khi app gửi trạng thái kiểm duyệt của Google). Báo lại cùng kết quả → 200; kết quả khác → 409; app khác → 404.
- Không có gì tự đăng; không lọc khách theo số sao (chính sách Google cấm review gating; phần mời đánh giá ONE-101 không đổi).
- Rollback: bỏ hai quyền ở App kết nối; downgrade 086 từ chối khi còn đánh giá từ app hoặc app giữ quyền mới.
- ONE-163 (15/12/2026, không migration): khối "Đánh giá Google chưa trả lời" và nháp của agent Customer Care lấy mọi đánh giá chưa trả lời, không giới hạn 90 ngày (Thành Đức có 9 đánh giá cũ chưa trả lời không hiện). Số liệu `review_metrics` vẫn tính 90 ngày.

## 110. Tin gửi đi: công tắc từng loại tin + nhật ký tin app đã gửi (ONE-161) — E2 (migration 087, bảng và quyền mới; ONE không gửi ra ngoài, không gọi model)

Founder 15/12/2026 14:11 VN duyệt mẫu trang "Tin gửi đi" (Khách hàng › Tin gửi đi): ONE quyết gửi gì; app Bán hàng và app Marketing chỉ gửi, đọc công tắc của chủ trước mỗi lượt và báo lại.

- **Công tắc** (`send_switches`): mỗi loại tin một dòng khi chủ đã đổi; chưa có dòng = bật (như trước). Loại: `debt_reminder`, `repurchase`, `other_message`, `oa_broadcast`, `zns_debt`, `zns_repair_done`, `zns_followup`, `zns_order_confirm` (§112) (tin cho khách), `morning_brief`, `morning_brief_backup` (nội bộ). `customer_all` = công tắc tổng: tắt thì mọi loại tin cho khách coi như tắt, bản tin sáng vẫn chạy. Chỉ owner đổi (`POST /org/send-switches`), mỗi lần đổi ghi audit `send_switch.set`. Admin xem (`GET /org/send-switches`).
- **Tin ONE xếp hàng** (`app_outbox`, §103): loại suy từ `template_key` (`collect.*` → nhắc nợ, `repurchase.*` → nhắc mực/mua lại, còn lại → tin khác). Loại đang tắt: app lấy tin không nhận được tin đó (tin "Tạm giữ"); giữ quá 24 giờ thì tin chuyển `cancelled`, Việc ghi chú, bản nháp vẫn chờ chủ. Đang tắt thì "Gửi qua Zalo" trả 409 `paused`.
- **App đọc công tắc**: `GET /ext/v1/send-switches` (quyền mới `sends.log`) → `{switches: {loại: được gửi}}` đã tính công tắc tổng. App không hỏi được ONE thì không gửi tin cho khách.
- **App báo tin đã gửi**: `POST /ext/v1/sent-log` `{items: [{id, kind, channel, status, reason?, customer_code?, recipients?, at}]}` (tối đa 200; `status` sent|failed|blocked; `reason` mã chữ thường; `at` có múi giờ, trong 7 ngày qua tới 10 phút tới). Cùng `id` gửi lại bị bỏ qua. **Không có nội dung tin**; khách chỉ có mã trong phần mềm của app, trang hiện tên ONE đã đồng bộ từ nguồn khách gắn với app (che SĐT/MST); tin hàng loạt chỉ có số người. Giữ 90 ngày.
- **Trang**: `GET /org/sent-today` (admin+): tin hôm nay (giờ VN) từ `app_outbox` + `sent_messages`, đếm đã gửi / chờ / lỗi / bị chặn-hủy, số tin chờ chủ duyệt (`case_drafts` pending).
- Rollback: bỏ quyền `sends.log` ở App kết nối; downgrade 087 từ chối khi còn app giữ quyền này (bảng công tắc và nhật ký bị xóa).

## 111. Số liệu theo kênh marketing + nguồn khách hỏi Zalo OA, TikTok, YouTube (ONE-162) — E2 (migration 088, mở rộng ràng buộc; ONE không gửi ra ngoài, không gọi model)

Founder 15/12/2026 20:27 VN ("làm"): một bảng cho từng kênh (bài đăng, lượt xem, khách hỏi, khách mới có đơn đầu, tiền đơn đầu) thay vì số rải ở ONE và các app; phân rõ nguồn khách.

- **Nguồn khách hỏi mới** (`inquiries.source`, §78): `zalo_oa` (khách nhắn/quan tâm Zalo OA; `zalo` vẫn là Zalo cá nhân), `tiktok`, `youtube`. App gửi khách hỏi (§96) dùng được ba nguồn này.
- **Bảng**: `GET /org/marketing/channels?month=YYYY-MM` (admin+, mặc định tháng hiện tại giờ VN, tối đa 24 tháng trước; sai → 422). Không lưu gì mới; mỗi kênh một dòng `key, label, content, sources, posts, views, inquiries, new_customers, first_orders_minor`:
  - `posts`/`views`: tổng kết quả tháng của các app (§93 `app_results`). Khóa app gửi: `posts_<kênh>` (bài web/Facebook/Google…), `oa_posts` (bài Zalo OA; chưa có thì lấy `posts_zalo` + `video_zalo`), `video_<nền tảng>` và `views_<nền tảng>` cho video ngắn (`tiktok`, `reels`, `fb`, `ig`, `shorts`, `zalo`, mã kênh video của app Marketing viết thường). `null` = chưa có số: không app nào gửi tháng đó, hoặc (với `views`) chưa app nào gửi `views_<mã>` của chính nền tảng thuộc kênh đó (app chỉ gửi khi đã đọc được lượt xem). Kênh không đăng nội dung (gọi điện, đến cửa hàng…) luôn `null`.
  - Kênh: Zalo OA, Facebook (gồm Reels/Instagram), Google Maps, Website, Quảng cáo Google, YouTube, TikTok (`content: true`); Zalo cá nhân, Gọi điện, Đến cửa hàng, Người quen giới thiệu, Tìm khách quanh đây (`field_visit` + `new_business`), Khác. Mỗi nguồn khách hỏi thuộc đúng một kênh.
  - `inquiries`: khách hỏi nhận trong tháng; `new_customers`/`first_orders_minor`: khách hỏi được đếm là khách mới có đơn đầu trong tháng (cùng số §79 `/org/inquiries/new-customers`).
- Kèm `totals` (bài = `posts` app gửi, gồm video; lượt xem = `video_views`), `oa_followers`, `apps_reported`, `all_new_customers` và `unattributed_new_customers` = khách mới của phần mềm bán hàng trong tháng không có khách hỏi nào trong ONE ("chưa rõ nguồn").
- Web: Marketing › Số liệu theo kênh (`/channel-board`).
- Rollback: downgrade 088 từ chối khi còn khách hỏi mang nguồn mới.

## 112. Hỏi thăm sau sửa + mời đánh giá qua ZNS: ONE chọn khách, app Bán hàng gửi (ONE-164) — E2 (migration 089, cột mới; ONE không gửi ra ngoài, không gọi model)

Founder 16/12/2026: Zalo đã duyệt mẫu ZNS "Hỏi thăm sau sửa chữa và mời đánh giá" (và "Xác nhận tạo đơn hàng thành công"); app Bán hàng gửi, ONE chọn khách hỏi thăm, công tắc Tin gửi đi (§110) quyết được gửi hay không.

- **Lượt xin đánh giá sau sửa** (`review_asks`, §81): thêm `service_ticket_id` + `ticket_external_id` (mã phiếu trong phần mềm của app), `channel` (`person` = NV hỏi tay như §81; `zns` = app gửi), `handed_at`/`handed_app_id`. Mỗi lượt có đúng một trong đơn hoặc phiếu; lượt theo phiếu luôn `zns`. Kết quả vẫn ghi một lần.
- **Chọn khách** (worker, cùng nhịp §81): phiếu `completed` cách đây 2–7 ngày, không phải `MUC_DINH_KY` (giao mực định kỳ), khách thuộc nguồn khách gắn với app có quyền `messages.send`; mỗi khách phiếu mới nhất; khách đã có lượt xin đánh giá (mọi kênh) trong 90 ngày thì bỏ; tối đa 30 lượt/ngày. **Không mở Việc** (app gửi thay NV). Không có app gửi được hoặc app chưa gắn nguồn khách → không mở.
- **App nhận**: `POST /ext/v1/followups/take` (quyền `messages.send`) → `{paused, items: [{id, customer_code, ticket_external_id, completed_at}]}`, mỗi lượt giao một lần, tối đa 50. Công tắc `zns_followup` hoặc công tắc tổng tắt → `paused: true`, không giao.
- **App báo**: `POST /ext/v1/followups/{id}/result` `{result}`: `sent` → `asked`; `no_phone` / `blocked` / `failed` → `unreachable`; `dropped` (chủ bỏ khỏi đợt) → `not_needed`. Báo lại cùng kết quả trả như cũ; khác kết quả → 409; lượt không do app này nhận → 404.
- **Hết hạn**: chưa giao sau 5 ngày, hoặc đã giao mà 7 ngày chưa báo → `not_needed` kèm ghi chú.
- **Công tắc mới** `zns_order_confirm` ("Xác nhận đơn hàng"): app tự gửi ZNS khi đơn chốt, đọc công tắc trước mỗi lượt và báo `sent-log` (§110). ONE không chọn khách cho loại này.
- Rollback: tắt `zns_followup` ở Tin gửi đi; downgrade 089 từ chối khi còn lượt `zns`.

## 113. Kho hàng của shop bán sàn: kiểm kho, nhập hàng, điều chỉnh + cảnh báo hết / sắp hết / bán chậm (ONE-170) — E2 (migration 097, bảng mới; ONE không gửi ra ngoài, không gọi model)

Founder 17/12/2026: shop chỉ bán Shopee / TikTok Shop (`sales_model = "marketplace"`, ONE-166) không có phần mềm giữ kho → ghi kho ngay trong ONE.

- **Sổ kho** (`stock_moves`, chỉ thêm, không sửa/xóa): mỗi dòng một SKU, loại `count` (kiểm kho, đặt lại số tồn cuối ngày, ≥ 0, có thể ghi giá vốn), `receive` (nhập hàng, > 0, có thể ghi giá vốn), `adjust` (điều chỉnh ± khác 0, không giá). Một lần ghi = một lô (`batch_id`) tối đa 500 dòng, không trùng SKU, ngày không ở tương lai (theo múi giờ doanh nghiệp). Nhầm thì ghi điều chỉnh hoặc kiểm kho lại.
- **Tồn** (tính bằng code, `stock.py`): lần kiểm kho mới nhất + nhập/điều chỉnh ghi sau nó − số đã bán trên đơn đồng bộ có ngày đặt (giờ doanh nghiệp) sau ngày kiểm; đơn hủy/trả (`biz_metrics.CANCELLED`) không tính. Chưa kiểm kho lần nào → cộng mọi lần nhập/điều chỉnh, trừ mọi đơn. Ghép đơn theo `biz_products.code` = SKU (file sàn đưa SKU người bán vào đây, ONE-166); dòng không có SKU chỉ được đếm (`untracked_units_30d`).
- **Cảnh báo**: `out` tồn ≤ 0; `low` còn < 14 ngày theo tốc độ bán 30 ngày; `slow` có mặt từ ≥ 30 ngày trước và 30 ngày không bán hoặc đủ bán > 90 ngày. Giá vốn = bình quân gia quyền các lần kiểm kho/nhập có giá, không có thì giá vốn sản phẩm đồng bộ.
- **API** (admin+): `GET /org/stock` → `{as_of, summary, items[], recent[]}` (tối đa 2.000 SKU); `POST /org/stock/moves` `{kind, moved_on, note, lines[{sku, name, quantity, unit_cost_minor}]}`. Audit `stock.moves` chỉ ghi loại, số dòng, tổng số lượng (không SKU, tên, ghi chú).
- **Web**: trang Kho hàng (menu Kinh doanh), chỉ hiện với cách bán "Chỉ bán trên sàn"; dán danh sách từ Excel (SKU, số lượng, giá vốn, tên).
- Rollback: ẩn menu; downgrade 097 từ chối khi sổ kho có dòng.

## 114. Lãi thật sau phí sàn (ONE-171) — E2 (migration 098, bảng mới; ONE không gửi ra ngoài, không gọi model)

Founder 17/12/2026: "báo cáo lãi thật sau phí sàn (lấy từ file Doanh thu của sàn)".

- **Phí theo đơn** (`biz_order_fees`, service sync ghi, one_app chỉ đọc, đi theo đơn): `basis = 'estimate'` từ file đơn (Shopee ghi Phí cố định, Phí Dịch Vụ, Phí xử lý giao dịch trên mỗi đơn, lặp mỗi dòng → đọc một lần); `basis = 'settled'` từ file Doanh thu / Bảng sao kê của sàn (kèm tiền sàn trả, ngày thanh toán) — đọc file này làm ở PR sau khi có file thật. Chỉ số tiền, phần `parts` theo loại phí (fixed, service, payment, commission, affiliate, shipping, other), không tên khách.
- **Báo cáo** (`profit.py`, tính bằng code): theo tháng (giờ doanh nghiệp), đơn không hủy/trả. Lãi = doanh thu − phí sàn (settled ưu tiên, không có thì estimate, không có cả hai thì đếm "đơn chưa có phí") − giá vốn (SL × giá vốn bình quân của SKU trong sổ kho §113, không có thì giá vốn sản phẩm đồng bộ; SL chưa có giá vốn được đếm, không đoán). Theo kênh và theo sản phẩm (50 sản phẩm doanh thu cao nhất, phí đơn chia theo tỷ lệ doanh thu dòng).
- **API**: `GET /org/profit?month=YYYY-MM` (admin+, mặc định tháng hiện tại). **Web**: trang Lãi thật (menu Kinh doanh, chỉ với cách bán "Chỉ bán trên sàn").
- Rollback: ẩn menu; downgrade 098 từ chối khi có dòng phí.

## 115. Kho hàng sửa ngay trên danh sách: tên, số tồn, giá vốn, giá bán (ONE-180) — E2 (migration 104, bảng mới; ONE không gửi ra ngoài, không gọi model)

Founder 18/12/2026: "khách phản hồi khó dùng, làm giao diện trực quan hơn, vd như việc bấm sửa ngay trên danh sách".

- **`stock_items`** (một dòng mỗi SKU, admin+ thêm/sửa, không xóa qua app): tên hiển thị và giá bán của shop. Số lượng và giá vốn vẫn ở sổ kho chỉ thêm (§113).
- **`POST /org/stock/items`** `{sku, name?, on_hand?, unit_cost_minor?, sale_price_minor?}` (admin+, chỉ trường gửi lên mới đổi; `sale_price_minor: null` xóa giá bán): số tồn mới hoặc giá vốn mới → ghi một dòng kiểm kho ngày hôm nay (giá vốn riêng = kiểm kho đúng số tồn hiện tại với giá mới; số tồn đang âm thì phải nhập cả số tồn). Không đổi gì → không ghi. Audit `stock.item` chỉ ghi tên trường đã đổi.
- **Quy tắc tính (đổi so với §113):** kiểm kho tính từ lúc ghi (đơn sau đó vẫn trừ); nếu ghi sau ngày kiểm (ghi bù cho ngày trước) thì tính đến cuối ngày kiểm. Giá vốn = lần kiểm kho có giá gần nhất, bình quân với các lần nhập hàng có giá sau đó; chưa có thì bình quân các lần nhập; không có thì giá vốn sản phẩm đồng bộ. Trang Lãi thật (§114) dùng cùng quy tắc.
- **`GET /org/stock`** thêm mỗi SKU `sale_price_minor`, `margin_minor` (giá bán − giá vốn), `below_cost`; summary `below_cost`.
- **Web**: bảng Kho hàng có nút Sửa từng dòng (tên, tồn, giá vốn, giá bán; Enter lưu, Esc hủy), "+ Thêm sản phẩm", lọc "Bán dưới giá vốn"; dán Excel gấp vào "Nhập nhiều dòng".
- Rollback: downgrade 104 từ chối khi có dòng; web cũ vẫn dùng được sổ kho.

## 116. Chấm kết quả việc ONE giao cho app (ONE-181) — E2 (migration 106, cột mới; ONE không gửi ra ngoài, không gọi model)

Founder 19/12/2026: "ONE là bộ não chính, các app chỉ là công cụ; ONE giao việc, app thực hiện và trả thông tin về, ONE phân tích và giao việc tiếp theo, thành vòng lặp". Đây là bước "phân tích" cho yêu cầu chiến dịch (§93).

- **`POST /ext/v1/briefs/{id}/state`** `{state}` (khóa có quyền `briefs.read`): app báo bản ghi của nó cho một yêu cầu **đã nhận** đang ở đâu: `planning`, `running`, `paused`, `ended`, `reviewed`. Gửi lại cùng trạng thái = không đổi. Nháp/không phải của app → 404, chưa nhận → 409, giá trị lạ → 422. Lưu `app_briefs.app_state`, `app_state_at`; audit `app_brief.state`.
- **Chấm (worker, mỗi giờ, `BRIEF_REVIEW_ENABLED=0` tắt):** yêu cầu đã gửi/đã nhận, chưa có kết luận, và đã xong: quá hạn `due_on` 3 ngày (giờ Việt Nam; chờ số liệu muộn) hoặc app báo `ended`/`reviewed` đã 6 giờ. Tỷ lệ = nhỏ nhất của khách hỏi/mục tiêu và đơn/mục tiêu (chỉ mục tiêu > 0), từ số app gắn với yêu cầu: ≥ 100% `met` (Đạt), ≥ 50% `partly` (Đạt một phần), còn lại `missed` (Không đạt); không đặt mục tiêu → `no_goal`; gửi mà app không nhận → `not_taken`. Lưu `outcome`, `outcome_at`, `outcome_metrics` (khách hỏi, đơn, doanh thu, bài, mục tiêu, tỷ lệ %) **một lần** (trigger chặn sửa). Audit `app_brief.verdict`.
- Mỗi kết luận mở một **Việc "Xem kết quả chiến dịch"** (process `brief_review`, phòng Chủ, giao chủ, hạn 3 ngày, Xong là đóng) với dòng tóm tắt số. Bước sau của vòng lặp (L2/L3) đọc các kết luận này để chọn việc giao tiếp.
- Yêu cầu đã có kết luận không hủy được nữa (409). Yêu cầu "App chưa nhận" (not_taken) rời danh sách của app và app không nhận được nữa (409, review #382 L1). `GET /org/app-briefs` trả thêm `app_state`, `outcome`, `outcome_metrics`; trang Giao việc cho app hiện "Kết quả: …".
- Rollback: downgrade 106 từ chối khi đã có trạng thái app hoặc kết luận; app cũ không gọi đường mới vẫn chạy như trước (chỉ chấm theo ngày hạn).

## 117. CEO Command Center trên trang Hôm nay (ONE-185, CC1) — E2 (không migration; chỉ đọc, ONE không gửi ra ngoài, không gọi model)

Founder 19/12/2026 chọn "CC1 ngay, CC2 sau L2" sau phân tích bản ChatGPT "Thiết kế dashboard điều hành": mở một trang thấy toàn bộ việc, ai làm, tiến độ, việc chờ, tỉ lệ hoàn thành, quản lý theo ngoại lệ.

- **`GET /org/command-center`** (admin+, một snapshot REPEATABLE READ): `cases` đếm mọi Việc đang mở theo đúng một trạng thái (`exception` quá hạn 3 lần chờ chủ → `accept` bước nghiệm thu của người giao → `waiting` bước hệ thống làm/chờ mức A/A+ → `unassigned` chưa ai phụ trách → `doing`), `overdue` đếm thêm, `done_month` xong từ đầu tháng (giờ theo hồ sơ), `percent` = xong / (xong + đang mở); `departments` cùng số theo phòng, phòng nhiều quá hạn lên đầu; `approvals_pending` (chưa hết hạn); `needs_you` ≤ 8 Việc chờ chủ + Việc chờ chính người đang xem nghiệm thu, `needs_you_total`; `goals` doanh thu tháng so mục tiêu chủ đặt (`kpis.build`), số KPI đúng hướng/chậm, ≤ 5 KPI chậm, công nợ quá hạn. % việc xong và % mục tiêu tách riêng (xong nhiều việc chưa chắc đạt mục tiêu).
- **`GET /org/cases`** thêm `view` = `accept | unassigned | waiting | doing | done_month` (cùng quy tắc trạng thái, bước lấy từ danh sách quy trình trong code) và `department=<khóa phòng>` (422 nếu lạ) để mỗi con số trên trang Hôm nay mở đúng danh sách.
- **Web**: trang Hôm nay của admin/owner thêm hàng 6 ô trạng thái (bấm → danh sách Việc), dòng "xong tháng này", khung "Cần anh/chị xử lý", "Mục tiêu tháng", "Tiến độ theo phòng ban" (bấm → Việc của phòng). Operator/viewer giữ trang cũ.
- Rollback: revert PR; không có dữ liệu mới.

## 118. ONE tự lập kế hoạch tháng và chia việc tuần (ONE-183) — E2 (migration 107, bảng mới; ONE không gửi ra ngoài, không gọi model)

Founder 19/12/2026: vòng lặp ONE giao việc → app làm → kết quả về → ONE giao tiếp; "đầu tháng ONE lập kế hoạch, mỗi thứ Hai chia ra việc trong tuần" (anh đồng ý 19/12 18:13 VN).

- **`auto_plans`** (một dòng mỗi tổ chức, loại `month`/`week`, kỳ; chỉ thêm, không sửa/xóa): kế hoạch ONE đã tự lập, tóm tắt (chỉ số và đếm, không dữ liệu khách), Việc đã mở. Hàm `auto_plan_organizations()` cho worker.
- **Kế hoạch tháng** (worker mỗi giờ, từ ngày 25 theo múi giờ hồ sơ DN, một lần cho tháng sau; `AUTO_PLAN_ENABLED=0` tắt):
  1. Có mục tiêu tháng sau → tự **Chia chỉ tiêu** (như nút của chủ: công thức + phần từng NV bán hàng; chỉ tiêu chủ đặt tay giữ nguyên). `set_by` vẫn là chủ (cột bắt buộc thành viên), audit `kpi.split`/`kpi.split_people` ghi `actor_type=system`. Chưa có mục tiêu → không tự đặt (mục tiêu tiền là quyết định của chủ), ghi vào Việc.
  2. Tháng sau chưa có lịch nội dung → lập theo **nhịp của lần lập tay gần nhất** (số bài/tuần từng kênh trong audit `content_plan.create`), audit ghi `auto: true`, `actor_type=system`. Chưa từng lập tay → bỏ qua.
  3. Mỗi app đang hoạt động có quyền `briefs.read` chưa có yêu cầu bắt đầu trong tháng sau → tối đa 3 **yêu cầu NHÁP** từ gợi ý (hàng bán chạy, từ khóa), chia chỉ tiêu khách hỏi Marketing. Chỉ nháp: chủ xem và bấm Gửi.
  4. Mở Việc **"Duyệt kế hoạch tháng MM/YYYY"** (process `month_plan`, phòng Chủ, giao chủ, hạn 4 ngày) với tóm tắt.
- **Việc tuần** (thứ Hai từ 07:00, một lần mỗi tuần): Việc **"Việc tuần DD/MM"** (process `week_plan`, hạn 2 ngày) gồm: chỉ tiêu tuần = phần còn thiếu của từng KPI dòng chảy có chỉ tiêu × số ngày tuần này còn trong tháng / số ngày còn lại của tháng (làm tròn lên); số mục nội dung lên lịch trong tuần theo kênh; mỗi app: yêu cầu đang chạy và hết hạn trong tuần; số yêu cầu nháp chờ gửi; số Việc tới hạn trong tuần.
- Rollback: downgrade 107 từ chối khi đã có dòng `auto_plans`; tắt bằng `AUTO_PLAN_ENABLED=0`.

## 119. Việc hôm nay trong bản tin sáng + giao bù khi khách hỏi chậm (ONE-184) — E2 (migration 108, đổi ràng buộc; ONE không gửi ra ngoài, không gọi model)

Founder 19/12/2026 (vòng lặp L3): "mỗi sáng ra danh sách việc hôm nay (cho anh và từng app)", ONE tự giao việc tiếp khi chậm.

- **Bản tin sáng** thêm `work_today`: `content` (số mục nội dung lên lịch hôm nay theo kênh, trạng thái planned), `apps` (mỗi app đang hoạt động: yêu cầu đã gửi/đã nhận chưa có kết luận đang chạy, bắt đầu hôm nay, hết hạn hôm nay; tối đa 10 app), `brief_drafts` (số yêu cầu nháp chờ chủ gửi). Việc "Nên làm" thêm câu `brief_drafts`. Tin Zalo bản tin sáng (§107) thêm mục "Việc hôm nay". Web /brief hiện "Việc hôm nay theo kế hoạch". Chỉ đếm, không dữ liệu khách.
- **Giao bù** (worker mỗi giờ, từ thứ Tư 09:00, một lần mỗi tuần; `auto_plans` loại `topup`, kỳ = thứ Hai của tuần; tắt chung `AUTO_PLAN_ENABLED=0`): KPI `marketing.inquiries` tháng này "chậm" (dự phóng < chỉ tiêu) và tháng đã qua ít nhất 7 ngày (dự phóng đầu tháng chưa đáng tin) → các app `briefs.read` đang hoạt động nhận **yêu cầu NHÁP** "Giao bù: …", phần thiếu (chỉ tiêu − dự phóng) **chia đều** cho các app (app nào được 0 thì không soạn), từ hôm nay đến cuối tháng (ít nhất 7 ngày). Chủ đề = gợi ý đầu tiên chưa giao trong tháng, xếp theo kết luận §116 của 90 ngày qua: chủ đề từng **Đạt** lên trước, từng **Không đạt** xuống cuối. Mở Việc `topup_plan` "Giao bù: khách hỏi chậm (tuần DD/MM)" cho chủ. Chỉ nháp: chủ bấm Gửi.
- Rollback: downgrade 108 từ chối khi đã có dòng `topup`; `AUTO_PLAN_ENABLED=0` tắt.

## 120. Yêu cầu của giám đốc giao phòng ban (ONE-186, CC2) — E2 (migration 109, bảng mới; ONE không gửi ra ngoài, không gọi model)

Founder 19/12/2026 chọn "CC1 ngay, CC2 sau L2" (phân tích "Trung tâm yêu cầu và chỉ đạo"): anh chỉ đưa mục tiêu, kết quả mong muốn và hạn; yêu cầu tách thành Việc cho từng phòng; anh theo dõi tiến độ chung và nghiệm thu.

- **`owner_requests`** (admin+ tạo; chỉ đổi `status`, `rounds`, ghi chú và người/lúc quyết; không xóa qua app; đã quyết thì bất biến bằng trigger): tiêu đề, kết quả mong muốn (che email/SĐT), `due_on`, `status` open → accepted | cancelled, `rounds` (số vòng giao lại, ≤ 20).
- **`request_items`** (chỉ thêm): Việc nào thuộc yêu cầu nào, vòng mấy. Mỗi dòng là một Việc quy trình «Việc giao tay» của phòng (`do` → `check` người giao nghiệm thu), giao người ít việc nhất của phòng (chưa ai thì để trống), hạn 17:00 ngày `due_on` theo giờ hồ sơ.
- **API** `/org/requests` (admin+): `GET` danh sách (giai đoạn `running` / `review` khi mọi Việc đã đóng / `accepted` / `cancelled`, số Việc xong, quá hạn, %), `POST` tạo (1–10 Việc, hạn từ hôm nay đến 366 ngày), `GET /{id}` kèm Việc theo vòng, `POST /{id}/items` thêm Việc, `POST /{id}/decide` `accept` (chỉ khi không còn Việc mở và có ít nhất 1 Việc xong; hủy hết → 409 `nothing_done`, ONE-187) | `redo` (bắt buộc ghi chú còn thiếu + ≥ 1 Việc mới, sang vòng sau) | `cancel` (hủy cả Việc còn mở). Audit `request.create|items|accept|redo|cancel` chỉ ghi số lượng, phòng, hạn.
- **CEO Command Center (§117)**: thêm `requests_review` {total, items ≤ 5} – yêu cầu chờ anh nghiệm thu, hiện trong khung "Cần anh/chị xử lý".
- **Web**: menu "Việc & duyệt" → "Yêu cầu giao phòng ban" (admin/owner): danh sách + form 5 dòng phòng/Việc; trang chi tiết: bảng Việc theo vòng, thêm Việc, Đạt/Giao lại/Hủy.
- Agent CEO đề xuất cách chia và brief nháp cho app Marketing: xem §121 (ONE-189).
- Rollback: downgrade 109 từ chối khi đã có yêu cầu.

## 121. Agent CEO đề xuất cách chia yêu cầu + brief nháp cho app Marketing (ONE-189, CC2 bước 2) — E2 (migration 110, đổi ràng buộc; gọi model khi chủ bấm, không gửi ra ngoài)

Founder 19/12/2026 trả lời "tự đề xuất" cho câu hỏi agent CEO có tự đề xuất cách chia việc từ mục tiêu không (có tốn phí model).

- **Nhờ đề xuất**: `POST /org/requests` thêm `ceo_plan: true` (khi đó được để 0 Việc), hoặc `POST /org/requests/{id}/plan` (yêu cầu còn mở; ví dụ vòng giao lại). Mỗi lần tạo **một task cho agent CEO đang hoạt động** (`state ready`, ưu tiên 5, tiêu đề chung không chứa tên yêu cầu, input chỉ `{"request_id"}`, khóa `request-plan:<id>:<n>`). 409 `no_ceo` (không có agent CEO, khi tạo thì cả yêu cầu không được lưu), `budget` (hạn mức hết, như lịch chạy), `planning` (lần trước chưa xong), `too_many` (> 20 lần), `closed`. `/org/tasks` từ chối khóa `request-plan:` và task CEO có `request_id` (422), lịch chạy không nhận `request_id`.
- **Agent** (`request_plan.py`, kiểu báo cáo `request_plan`, admin+ như `ceo_brief`): chạy chỉ khi khóa task đúng `request-plan:<chính yêu cầu đó>:` và yêu cầu còn mở. Model đọc: tiêu đề, kết quả mong muốn (đã che SĐT/email khi lưu), hạn, vòng, ghi chú giao lại của chủ, tối đa 40 Việc các vòng trước (phòng, tiêu đề, trạng thái), có app Marketing nhận brief hay không, và hồ sơ DN; tất cả là dữ liệu, không phải lệnh. Trả lời: lý do ≤ 1000 ký tự + 1–10 Việc {phòng (không phải Chủ/CEO), tiêu đề ≤ 200, vì sao ≤ 300, `app_brief` chỉ cho Marketing và chỉ khi có app}. Không link, không trùng; sai → model sửa 1 lần, vẫn sai → task lỗi, không lưu gì. Kết quả che dữ liệu R trước khi lưu.
- **Không tự tạo gì**: đề xuất chỉ nằm trong báo cáo. `GET /org/requests/{id}` trả `plan` {task_id, state, rationale, items, round, used} và `brief_app`; trang yêu cầu hiện đề xuất và **điền sẵn** vào các dòng Việc, chủ sửa/xóa rồi bấm "Tạo các Việc này" (`POST /{id}/items` như cũ). `used` = đã thêm Việc sau đề xuất → trang thôi điền sẵn (tránh tạo trùng).
- **Brief nháp cho app**: mỗi Việc Marketing có `app_brief: true` (form: ô "Brief nháp cho app Marketing") cũng tạo một **yêu cầu chiến dịch NHÁP** (§93) cho app đang hoạt động đầu tiên có quyền `briefs.read`: tiêu đề = Việc, ghi chú "Từ yêu cầu giao phòng ban: …", từ hôm nay đến hạn yêu cầu, mục tiêu và ngân sách 0. Chủ vẫn sửa/gửi ở trang Giao việc cho app. Không có app → 409 `no_brief_app` (không tạo gì); `app_brief` ở phòng khác → 422.
- Rollback: downgrade 110 từ chối khi đã có báo cáo `request_plan`.

## 122. App Marketing nhận đủ kế hoạch nội dung của ONE và báo đã đăng (ONE-190, L4 M1) — E2 (migration 112, cột mới + đổi ràng buộc; ONE không gửi ra ngoài, không gọi model)

Founder 19/12/2026 (thẻ "Làm M1 → M2 → M3"): "ONE lên kế hoạch riêng và gửi cho app triển khai + đo kết quả mỗi ngày", không đụng chiến dịch của app.

- `GET /ext/v1/content-plan?channel=` nhận thêm `wordpress` và `facebook_page` (quyền `content.read`). Mục bài web/Facebook gửi app: `id, planned_on, topic, keyword, campaign, status, app_ref, taken_by_other_app` (không dữ liệu khách). Mục ONE đã soạn bài đăng đang sống (chờ duyệt chưa hết hạn, hoặc đã duyệt mà gửi chưa lỗi) hiện `taken_by_other_app: true`.
- `POST /ext/v1/content-plan/{id}/accept`: app nhận được mục mọi kênh. Mục web/Facebook ONE đã có bài đăng đang sống → 409. Ngược lại, mục app đã nhận thì ONE không soạn bài đăng riêng (`outbound_api.plan_item` trả 409 "Plan item taken by an app").
- `POST /ext/v1/content-plan/{id}/posted {app_ref, url?}`: chỉ app đã nhận, đúng `app_ref` (khác → 404); mục app đã tự bỏ qua → 409, mục chủ bỏ qua thì được đưa trở lại lịch (ONE-215); link phải là `https://…` không khoảng trắng/ngoặc, ≤ 500 ký tự (sai → 422). Không có `url` (đăng tay không có link) vẫn được. Lần đầu ghi `posted_at = now()`; lần sau chỉ thêm/sửa link, giữ thời điểm; không có gì mới (cùng link hoặc không link) → không đổi, không audit. Audit `content_plan.app_posted {app_id, app_ref, first}`.
- `content_plan_items.posted_at`, `post_url` (migration 112): link cần thời điểm, chỉ mục app đã nhận mới có. Ràng buộc `app_check` bỏ giới hạn kênh video/zalo_oa.
- Lịch nội dung (`GET /org/content-plan`, web /content-plan): mục app đã nhận có trạng thái `in_app` ("app Marketing đã nhận") hoặc `posted` ("app Marketing đã đăng", ngày đăng, link "xem bài" chỉ khi là https).
- Rollback: downgrade 112 từ chối khi đã có mục app báo đăng hoặc mục web/Facebook app đã nhận.

## 123. Số liệu mỗi ngày từng mục kế hoạch nội dung, Việc bài trễ, dòng "Hôm qua" (ONE-191, L4 M2) — E2 (migration 113, bảng mới; ONE không gửi ra ngoài, không gọi model)

Founder 19/12/2026 (thẻ "Làm M1 → M2 → M3"): app báo số mỗi ngày, ONE đo và giao tiếp.

- `POST /ext/v1/content-plan/stats {day, items: [{id, app_ref, metrics}]}` (quyền `results.write`): `day` là hôm nay hoặc hôm qua theo giờ tổ chức (khác → 422); tối đa 500 mục (hơn → 422). `metrics` chỉ gồm `views, reactions, comments, shares, clicks`, số nguyên 0…10¹² (số cộng dồn đến lúc báo). Mục không phải của app này, sai `app_ref`, id hỏng hay số sai thì bỏ qua và đếm vào `ignored`, không lỗi. Nhiều dòng cùng mục trong một lần: dòng hợp lệ cuối cùng được tính. Trả `{day, saved, ignored}`; audit `content_plan.app_stats {day, items, ignored}` khi có dòng lưu.
- Bảng `content_item_stats` (migration 113): một dòng mỗi mục mỗi ngày, lần báo sau trong ngày thay số; CHECK chỉ cho các khóa trên (không chỗ cho dữ liệu khách). RLS theo tổ chức; xóa khi reset nền tảng. Lịch nội dung hiện số mới nhất (`app_stats`).
- **Việc "Bài trễ kế hoạch"** (process `plan_late`, phòng Marketing, giao chủ, hạn 1 ngày): worker mỗi giờ (cùng lượt kế hoạch tự động, tắt chung `AUTO_PLAN_ENABLED=0`) mở một Việc cho mỗi mục `planned` đã qua ngày (14 ngày gần nhất), chưa được app báo đăng và ONE không có bài đăng đang sống; tối đa 10 Việc mới mỗi lượt. Việc tự đóng (kiểm mỗi giờ) khi app báo đăng (`posted`), mục bị bỏ qua (`skipped`), mục mất (`gone`) hoặc ONE soạn bài cho mục (`one_post`).
- **Bản tin sáng** thêm `yesterday {day, planned, posted, late, views, inquiries}`: mục kế hoạch hôm qua (trừ bỏ qua), mục app báo đăng hôm qua, Việc bài trễ đang mở, lượt xem tăng hôm qua (số cuối ngày hôm qua trừ số gần nhất trước đó, từng mục), khách hỏi nhận hôm qua. Tin Zalo bản tin sáng và web /brief thêm dòng "Hôm qua: …" khi có kế hoạch, bài đăng hoặc bài trễ.
- Rollback: downgrade 113 từ chối khi đã có số liệu; `AUTO_PLAN_ENABLED=0` tắt Việc bài trễ.

## 124. Kế hoạch ngày: tối nay ONE lập kế hoạch ngày mai, CEO chia Việc, sáng theo dõi (ONE-192) — E2 (migration 114, đổi ràng buộc; ONE không gửi ra ngoài)

Founder 19/12/2026: "ngoài kế hoạch tháng, cuối mỗi ngày ONE phải tổng hợp thông tin có từ các app, phân tích và lập kế hoạch làm việc cho ngày hôm sau, CEO chia việc cho các phòng ban, giám sát kết quả và điều chỉnh mỗi ngày". Thẻ chọn: "Tự tạo Việc nội bộ, anh sửa sau".

- **Mỗi tối từ 20:00** (giờ tổ chức, `daily_plan.run_evening`, worker mỗi giờ cùng lượt kế hoạch tự động, tắt chung `AUTO_PLAN_ENABLED=0`), một lần mỗi tổ chức mỗi ngày (`auto_plans` kind `day`, `period_start` = ngày mai; migration 114 thêm kind):
  1. Đóng các kế hoạch ngày trước (đến hôm nay) đã hết Việc mở: có Việc xong → `accepted`, không → `cancelled`; kế hoạch không có Việc nào → `cancelled` ("không có Việc nào được chia"). Audit `request.accept|cancel` actor hệ thống, `source=day_plan`.
  2. Đếm bằng code: Việc xong/trễ/mở mới hôm nay; ngày của kế hoạch nội dung (§123: kế hoạch, app đã đăng, bài trễ, lượt xem, khách hỏi); KPI dòng chảy chưa đạt chỉ tiêu tháng và ngày mai cần bao nhiêu (phần thiếu chia đều cho số ngày còn lại từ mai, làm tròn lên; mai sang tháng mới thì bỏ); nội dung ngày mai theo kênh; Việc tới hạn ngày mai và Việc quá hạn theo phòng; Việc chưa giao; kế hoạch hôm nay xong bao nhiêu và tên các Việc còn mở (≤ 10, để làm tiếp, không tạo trùng).
  3. Ghi thành `result` (≤ 2000 ký tự, che SĐT/email) của một **yêu cầu giao phòng ban** (§120) "Kế hoạch ngày DD/MM", hạn ngày mai, đứng tên chủ, rồi hỏi agent CEO chia việc (§121 `request_plan`). Không có agent CEO / hết hạn mức → yêu cầu không có Việc, lý do ghi ở `auto_plans.summary.ceo` (`no_ceo`, `budget`…). Audit `auto_plan.day {day, ceo, closed, needs, carry}`.
- **CEO chia → Việc tự tạo** (`daily_plan.apply`, mỗi lượt worker): kế hoạch ngày còn mở từ hôm nay trở đi, chưa có Việc nào, có đề xuất CEO chưa dùng → tạo các Việc của đề xuất (≤ 10, như `POST /{id}/items`: tự giao người ít việc nhất của phòng, hạn 17:00 ngày kế hoạch), không chờ chủ. Không tạo brief cho app (từ ONE-193, §125). Chỉ tự tạo khi yêu cầu chưa có Việc nào (lấy đề xuất mới nhất lúc đó); vòng sau chủ tự làm ở trang yêu cầu. Đề xuất mẫu của model giả không bao giờ được tạo. Audit `request.items` actor hệ thống, `source=day_plan`.
- **Bản tin sáng** thêm `day_plan {today, yesterday}`, mỗi cái `{request_id, status, total, open, done, overdue, ceo}` hoặc null. Tin Zalo và web /brief thêm dòng "Kế hoạch hôm nay: N Việc CEO đã chia" (hoặc lý do chưa chia) và "Kế hoạch hôm qua: x/y Việc xong, … còn mở (… quá hạn)"; web có link sang yêu cầu.
- Rollback: downgrade 114 từ chối khi đã có kế hoạch ngày; `AUTO_PLAN_ENABLED=0` tắt cả kế hoạch ngày.
- Kèm theo (review #401, #399): Việc bài trễ bỏ mục ONE có bài đăng đang sống ngay trong SQL, trước giới hạn mỗi lượt (trước đây ≥ 30 mục như vậy che mất mục trễ thật); dòng "Hôm qua" ghi rõ "x bài trễ chưa đăng (tính đến nay)" vì đó là số Việc bài trễ đang mở. Mã yêu cầu giao phòng ban (và kế hoạch ngày) không bao giờ là uuid có dãy số trông như SĐT/số 12 chữ số: bản che dữ liệu đầu vào model sẽ che nó và task CEO hỏng (`request_plan.new_request_id`).

## 125. Kế hoạch tháng và giao bù đổ vào lịch nội dung, thôi soạn chiến dịch cho app (ONE-193, L4 M3) — E2 (không migration; ONE không gửi ra ngoài, không gọi model)

Founder 19/12/2026: "không muốn đụng tới chiến dịch trên app … ONE lên kế hoạch riêng và gửi cho app triển khai + đo kết quả mỗi ngày" (thẻ "Làm M1 → M2 → M3").

- **Kế hoạch tháng** (§118): bỏ bước 3, không soạn yêu cầu chiến dịch NHÁP cho app nữa; app Marketing tự nhận các mục lịch nội dung (§122) và báo số mỗi ngày (§123). Summary không còn `brief_drafts`/`apps`.
- **Giao bù** (§119, thứ Tư từ 9:00, một lần/tuần, khi KPI khách hỏi tháng chậm và đã qua ngày 7): thay vì brief nháp, ONE **thêm mục vào lịch nội dung** tháng này (`content_plan.add_items`, audit `content_plan.add {month, items, source: "topup"}` actor hệ thống), từ ngày mai đến cuối tháng, rải đều: 1 mục cho mỗi 5 khách hỏi còn thiếu (tối đa 6), theo lượt các kênh đăng bài tháng đó đang dùng (Facebook, Zalo OA, video; chưa có thì Facebook). Chủ đề: chủ đề của các mục app báo lượt xem cao nhất trong 90 ngày trước, rồi hàng bán chạy, rồi từ khóa; chủ đề đã giao bù trong tháng để sau. Tiêu đề bắt đầu "Giao bù: ". Mục web/Facebook không mang sản phẩm (ràng buộc cũ), chỉ tiêu đề và từ khóa. Summary `{week, target, projected, actual, shortfall, content_items, channels}`; Việc "Giao bù" cho chủ ghi số mục, ngày và kênh; chủ sửa/bỏ ở Lịch nội dung.
- **Kế hoạch ngày** (§124): Việc CEO chia không bao giờ tạo brief nháp cho app (`app_brief` bỏ qua). Vá review #403: Việc còn mở của MỌI kế hoạch ngày cũ (đến hôm nay) được mang sang; audit `request.create` (hệ thống, `source=day_plan`) khi lập; tạo Việc lỗi → audit `auto_plan.day_not_applied {reason}`.
- Rollback: revert code (không đổi dữ liệu cũ; mục giao bù đã thêm là mục thường của lịch).
- Kèm theo (review #406, ONE-197): Việc mang sang chỉ lấy từ kế hoạch ngày còn mở (bỏ kế hoạch đã hủy/nghiệm thu); `auto_plan.day_not_applied` ghi một lần mỗi yêu cầu; chủ đề "xem nhiều" của giao bù chỉ tính mục cùng kênh đang giao bù.

## 126. Gửi qua Zalo nhiều tin AI soạn cùng lúc (ONE-195, A1) — E2 (không migration; ONE không tự gửi ra ngoài, không gọi model)

Founder 19/12/2026 23:32 VN (thẻ chốt A1 → A5 sau khi rà 3 phòng): trên Z2, 36/80 Việc chờ chủ là tin AI đã soạn (27 nhắc nợ, 9 mời mua lại) nằm ~8 ngày vì nút Gửi qua Zalo (§103) chỉ gửi từng tin.

- `POST /org/agent-staff/drafts/zalo` `{ids: [uuid, 1–50, không trùng]}` (owner). Mỗi id được chủ **tick riêng** trên `/ai-staff` = duyệt đúng tin đó (GOVERNANCE dòng 7, duyệt từng việc; không phải A+). Gửi **chữ đã lưu** của nháp (như ô xem trước); sửa trong ô thì phải Lưu bản sửa trước.
- Mỗi tin đi qua đúng `app_outbox.queue` của §103 trong savepoint riêng: tin không gửi được (`no_customer`, `paused`, `queued`, `limit`, nháp đã xử lý/không còn, Việc đã sang bước khác) bị bỏ qua, ở lại với chủ; các tin khác vẫn xếp hàng. Không có app gửi / app chưa gắn nguồn khách → cả yêu cầu 409 (`no_app`, `many_apps`, `no_source`). Danh sách sai → 422 `ids`.
- Trả `{queued, skipped: {lý do: số}}`. Web báo "đã giao", "giao một phần" hoặc "không tin nào giao được". Audit: mỗi tin `app_outbox.queue` như cũ + một dòng `app_outbox.queue_many {queued, skipped, reasons}` (chỉ số và mã lý do).
- Web `/ai-staff` › Tin chờ gửi: nút "Gửi qua Zalo các tin đã chọn" (chỉ khi có app gửi), link "Chọn tất cả" (`?chon=tat-ca`, tick sẵn tối đa 50 tin đang hiện, trừ tin app đang giữ; chủ vẫn xem và bỏ tick được).
- Rollback: revert PR; đường gửi từng tin §103 không đổi.
## 127. Việc của app phòng ban quá hạn không báo lên chủ (ONE-196, A2) — E2 (không migration; không gửi ra ngoài, không gọi model)

Founder 19/12/2026 23:32 VN (thẻ chốt A1 → A5): trên Z2, 31 Việc Marketing là việc chờ của app (§87, `app_task`), 20 trong số đó đã thành "chờ chủ" vì quá hạn của app; chỉ app mới đóng được Việc này.

- `processes.Step.escalate` (mặc định `True`). Bước `app_task.do` đặt `False`: quá hạn thì **không** nhắc, không báo CEO, không thành chờ chủ; Việc vẫn hiện quá hạn (hạn do app gửi) và đóng khi app báo đã xử lý, như cũ. Các quy trình khác không đổi.
- Lượt Việc (`cases.run_due`) bỏ các bước này khỏi danh sách đến hạn (`processes.quiet_steps()`), nên Việc app quá hạn không chiếm lượt của Việc khác; bước có kiểm dữ liệu vẫn được kiểm.
- Tự lành: mỗi lần app đồng bộ, Việc của app còn trong danh sách mà đang có mức leo thang > 0 được đưa về 0, kèm một ghi chú trên Việc. 20 Việc đang chờ chủ trên Z2 sẽ về sau lần đồng bộ kế tiếp của app (mỗi giờ).
- Rollback: revert PR (Việc quá hạn lại leo thang từ lượt sau).
## 128. AI soạn tin xin đánh giá; Việc xin đánh giá quá 5 ngày tự đóng (ONE-197, A3) — E2 (không migration; ONE không tự gửi ra ngoài, không gọi model)

Founder 19/12/2026 23:32 VN (thẻ chốt A1 → A5): trên Z2, 20 Việc "Xin đánh giá" (§81) nằm ở chờ chủ ~8 ngày, đúng bằng trần `MAX_OPEN` = 20 nên không mở thêm Việc mới.

- **Mẫu AI làm thay** `review_ask.ask` (§98): cảm ơn khách vừa mua, hỏi có hài lòng không, xin đánh giá theo link đánh giá của tổ chức (Xin đánh giá › cài đặt), nhờ giới thiệu người cần máy in/mực. Điền bằng code (tên khách, tên cửa hàng, link); không có link hoặc không có tên khách → Việc giao chủ như cũ. Chủ duyệt từng tin (Đã gửi / Gửi qua Zalo §103, §126); mã khách cho app lấy từ `review_asks.customer_id`.
- **Đã gửi** (bấm tay hoặc app báo `sent`) = ghi kết quả `asked` như người làm điền form (§81 `record`), Việc đóng `asked`. Khách trả lời đánh giá/giới thiệu thì vào khách hỏi như mọi tin nhắn khác.
- **Giao việc khi mở:** có nhân viên Bán hàng → giao người ít việc nhất như cũ; không có nhân viên mà AI làm thay đang bật cho Bán hàng → để trống cho agent; còn lại → chủ.
- **Tự đóng:** mỗi lượt mở Việc, Việc xin đánh giá còn mở quá `STALE_DAYS` = 5 ngày (tính từ lúc mở) → `review_asks.result = not_needed`, ghi chú "Quá 5 ngày chưa hỏi được khách, ONE tự đóng", nháp AI còn chờ thành `stale`, Việc đóng `not_needed`. Việc có tin đang ở app (queued/claimed) để yên. Audit `review_ask.expire {count}`. Chỗ trống của trần 20 được dùng cho đơn mới.
- Web: chip loại tin "Xin đánh giá" ở Tin chờ gửi.
- Rollback: revert PR (Việc đã tự đóng giữ nguyên kết quả `not_needed`).
## 129. Trang Hôm nay tách "đang trễ" khỏi "chờ chủ" (ONE-198, A4) — E2 (không migration)

Founder 19/12/2026 23:32 VN (thẻ chốt A1 → A5): "Tiến độ theo phòng ban" ghi "37 quá hạn · 37 chờ chủ" cho cùng 37 Việc (Việc chờ chủ giữ hạn cũ nên luôn quá hạn).

- `GET /org/command-center`: `cases.late` và `departments[].late` = Việc quá hạn **chưa** tới chủ (ONE còn nhắc hoặc đã báo CEO). `overdue` giữ nguyên (mọi Việc quá hạn, khớp trang Việc `view=overdue`). Phòng xếp theo chờ chủ, rồi đang trễ, rồi số đang mở.
- Web: dòng phòng ban ghi "N đang trễ · M chờ chủ"; thanh tiến độ đỏ khi có một trong hai. API cũ không có `late` → web lấy `overdue − exception`.
- Rollback: revert PR.
## 130. Việc bán hàng chờ chủ không ai xử lý tự đóng; nhiều Việc chờ chủ thì ngừng mở mới (ONE-199, A5) — E2 (không migration)

Founder 19/12/2026 23:32 VN (thẻ chốt A1 → A5): trên Z2 có Việc mời mua lại, chào khách lớn nằm ở chờ chủ 7–9 ngày, không ai làm, trong khi ONE vẫn mở thêm Việc mới.

- `cases.expire_owner_idle(process)`: Việc của quy trình **mua lại (P1), gọi lại khách lâu không mua, chào khách lớn** đang chờ chủ (mức 3) mà không có sự kiện nào trong `OWNER_IDLE` = 3 ngày → đóng `not_needed`, ghi chú "Chờ chủ 3 ngày không ai xử lý, ONE tự đóng để mở Việc mới", nháp AI còn chờ thành `stale`. Việc có tin đang ở app (queued/claimed) để yên. Audit `case.expire {process, count}`. Chạy đầu mỗi lượt mở Việc của các quy trình đó. Thu nợ, báo giá, khách hỏi **không** tự đóng.
- `cases.owner_backlog`: còn từ `OWNER_BACKLOG` = 5 Việc chờ chủ của một quy trình thì lượt đó không mở Việc mới của quy trình ấy.
- Khách của Việc tự đóng sẽ được xét lại theo thời gian chờ (cool-down) sẵn có của từng quy trình.
- Rollback: revert PR (Việc đã đóng giữ `not_needed`).
## 131. App giữ kênh công khai: ONE không tự đăng/gửi ở đó (ONE-203, ADR-0009 D2.3 chỗ chồng 5) — E2 (migration 115)

Founder 20/12/2026 08:15 VN (thẻ chốt ADR-0009, dọn 1→7): mỗi kênh gửi chỉ một app phụ trách. Web, Facebook (bài, Messenger) và email hàng loạt thuộc app marketing khi khách có app đó; trước đây ONE chỉ chặn bằng biến môi trường chung (`OUTBOUND_*_ENABLED`), không theo từng tổ chức.

- Quyền App kết nối mới `channels.public` ("App giữ kênh web, Facebook, Messenger, email hàng loạt"), mặc định không tick khi thêm app (`OFF_BY_DEFAULT`). Migration 115 nới ràng buộc `connected_apps_scopes_check`; downgrade từ chối khi còn app có quyền này.
- `connected_apps.PUBLIC_CHANNELS` = `wordpress`, `facebook_page` (bài và tin Messenger), `brevo`. Email từng thư (SMTP, ONE-042) và Zalo không đổi.
- `connected_apps.holds_channel(conn, channel)`: có app `active` của tổ chức hiện tại mang quyền `channels.public`.
- `approvals.create_approval`: hành động `outbound.*` đi qua kênh bị giữ → `ChannelHeld`; API trả **409 "App holds this channel"**, không tạo yêu cầu duyệt. Rút bài ONE đã đăng trước đó (`op = "withdraw"`) vẫn được.
- `outbound.deliver`: hành động đã duyệt từ trước khi app nhận quyền → nhận việc bình thường rồi kết thúc `failed`, `last_error_code = app_holds_channel`, **không gọi ra ngoài**, audit `outbound.result` như mọi kết quả. Không thử lại.
- Bỏ tick quyền (hoặc ngắt app) trả kênh về ONE ngay lượt sau.
- Web: nhãn quyền ở Thiết lập › App kết nối; lỗi 409 hiện câu xung đột chung có thêm "kênh này do app phòng ban giữ".
- Rollback: bỏ tick quyền trên mọi app → `alembic downgrade 114_day_plans` → revert PR.
## 132. App bán hàng đọc chỉ tiêu ONE chia cho từng nhân viên (ONE-204, ADR-0009 D4 chỗ 1) — E2 (migration 116)

Founder 20/12/2026 08:27 VN (thẻ "Chỉ tiêu bán hàng từng nhân viên"): **ONE chia, app QL nhận**. Trước đây ONE chia chỉ tiêu đến từng người (§92, ONE-120) còn app quản lý có bảng chỉ tiêu riêng do giám đốc nhập; hai con số cho cùng một người.

- Quyền App kết nối mới `targets.read` ("Đọc chỉ tiêu ONE chia cho từng nhân viên bán hàng").
- `GET /ext/v1/staff-targets?month=YYYY-MM` (khóa app, quyền `targets.read`): `{"month", "items": [{"seller_code", "kpi", "target", "unit", "set_by", "updated_at"}]}`. Chỉ người có `seller_code` (= mã nhân viên trong app, chính là `staff_external_id` của đơn); `set_by` = `split` (CEO chia) hoặc `owner` (chủ sửa tay). Dòng đã rút (người rời phòng, KPI bỏ) đi ra với `target = 0` để app xóa ô. Không tên, không e-mail. Chỉ đọc.
- Cách đo của hai bên: với nguồn API app (§93) doanh thu đơn ONE nhận đã là **chưa VAT, sau chiết khấu** (`subtotal`), cùng gốc với ô "Doanh thu chưa VAT" của app. Khác còn lại: ONE tính theo ngày đặt đơn, app theo lần giao trừ hàng trả trong tháng; số thực để tính hoa hồng/lương vẫn là số của app.
- Rollback: bỏ tick quyền trên mọi app → `alembic downgrade 115_app_holds_channel` → revert PR.
## 133. Lãi gộp, lãi ròng tháng lấy từ app quản lý (ONE-205, ADR-0009 D4 chỗ 2) — E2 (migration 117)

Founder 20/12/2026 08:15 VN (thẻ chốt ADR-0009, dọn 1→7): mỗi con số chỉ có một nơi gốc. App quản lý có màn Lãi lỗ tháng (lãi gộp sau giá vốn, rồi trừ lương, chi phí, hàng hủy, kiểm kê, điều chỉnh, lương giám đốc); ONE trước đây tự tính "Lãi gộp" từ đơn có giá vốn, không có lương và chi phí, nên hai nơi ra hai số "lãi".

- Thực thể mới `pl_months`, chỉ nguồn API app (`thanhduc_api`, chế độ `primary`) nạp, như `ink_calls`/`contracts`/`equipment` (§104). Mỗi lượt đồng bộ đọc `GET /one/v1/pl-monthly?month=` cho tháng này và 2 tháng trước (giờ Việt Nam); tháng cũ hơn giữ số lần đọc cuối, không xóa.
- Bảng `biz_pl_months` (một dòng mỗi tháng, mã ngoài `YYYY-MM`): `revenue`, `cost`, `gross`, `payroll`, `expenses`, `other` (= hàng hủy − kiểm kê + điều chỉnh, đúng cách app trừ), `before_owner`, `owner_salary`, `net`, `cash_net`, `as_of`. Số nguyên đồng, dòng lãi được âm. **Không** giữ tên nhóm chi phí, tên khoản điều chỉnh, lương từng người.
- KPI: khi tháng có số của app, `sales.gross_profit` lấy lãi gộp của app và có KPI mới `finance.net_profit` ("Lãi ròng"); ghi chú KPI đổi thành "Theo lãi lỗ tháng của app quản lý (ONE không tính lại)", trang Mục tiêu có `profit_source`. Không có số app → như cũ (lãi gộp từ đơn có giá vốn, lãi ròng trống).
- Trang Doanh thu tháng (`GET /org/revenue`): thêm `app_pl` của tháng và `app_gross_minor`/`app_net_minor` từng tháng trong bảng 12 tháng; web hiện cột "Lãi gộp (app)", "Lãi ròng (app)" và khối "Lãi lỗ tháng (theo app quản lý)" ghi nguồn và giờ số. Tháng app chưa gửi hiện "—", không phải 0.
- `profit` của ONE (§114, ONE-171) giữ cho shop bán sàn không có app; không đổi.
- Bật trên Z2: Dữ liệu › thêm nguồn API app, thực thể "Lãi lỗ tháng", chế độ chính, dùng khóa ONE đang có (đã có quyền `one_finance`).
- Rollback: xóa nguồn `pl_months` → `alembic downgrade 116_targets_read` → revert PR.
## 134. Nhận xét tuần của app về bản tin sáng ONE (ONE-206, ADR-0009 D4 chỗ 6) — E2 (migration 118)

Founder 20/12/2026 08:15 VN (thẻ chốt ADR-0009, dọn 1→7): chủ chỉ xem một bảng điều hành là ONE. Trợ lý phân tích của app marketing viết 3–5 câu nhận xét tuần (chỉ số đếm và %, không tiền) và trước đây chỉ hiện trong app, thành bảng điều hành thứ hai.

- `POST /ext/v1/notes` (khóa app, quyền `results.write`): `{"kind": "week", "period": "YYYY-MM-DD" (thứ Hai của tuần được nhận xét), "text"}`. Thứ Hai, không ở tương lai, không cũ quá 14 ngày; chữ tối đa 1.200 ký tự sau khi che email, số điện thoại (như khách hỏi từ app, §96), tối thiểu 20 ký tự. Gửi lại cùng tuần thì thay chữ. Trả `{"id", "period", "created"}`; 422 khi sai. Audit `app.note` (số giá trị bị che, không có chữ).
- Bảng `app_notes` (một dòng mỗi app, loại, tuần). ONE không đưa chữ này vào model, không gửi ra ngoài.
- Bản tin sáng: `app_notes` = nhận xét của tuần mới nhất của mỗi app đang hoạt động, nếu ONE nhận trong 8 ngày gần nhất (theo ngày nhận, giờ VN; app gửi nhận xét tuần trước nên không lọc theo `period`); tin Zalo thêm dòng "Nhận xét tuần (tên app): …" (cắt 300 ký tự); web Bản tin sáng có khối "Nhận xét tuần của app", hiện nguyên chữ (văn bản thường).
- App giữ trang số liệu chi tiết cho người làm; trang Điều hành của app ghi chủ xem điều hành ở ONE khi đã nối.
- Rollback: `alembic downgrade 117_app_pl_months` (từ chối khi còn nhận xét; xóa bằng tay nếu chắc chắn) → revert PR.
## 135. Chủ duyệt việc của app ngay trên ONE (ONE-207, ADR-0009 D4 chỗ 7) — E2 (migration 119)

Founder 20/12/2026 08:15 VN (thẻ chốt ADR-0009, dọn 1→7): bỏ duyệt hai nơi. Việc chờ của app marketing đã là Việc trên ONE (§87, ONE-114) nhưng chủ phải mở app để bấm duyệt.

- `POST /ext/v1/tasks/sync`: mỗi việc có thêm `actions` (tùy chọn, mặc định `[]`), tập con của `["approve"]`: thao tác một chạm app cho phép trên việc đó (hôm nay app chỉ gửi cho bài nháp chủ được duyệt nhanh). Làm mới mỗi lượt đồng bộ; giá trị lạ → 422.
- `POST /org/cases/{id}/app-decision` `{"action": "approve"}` (**chỉ chủ**, vì duyệt có thể làm app đăng bài): Việc và việc app còn mở, app cho phép thao tác ở lượt đồng bộ cuối, app còn hoạt động với quyền `tasks.write`, chưa có quyết định đang chờ → ghi `app_task_decisions` (`pending`), dòng thời gian Việc "Chủ duyệt trên ONE…", audit `app_task.decide`. Lỗi: 404 không thấy, 409 `closed` / `not_allowed` / `app` / `pending`.
- `POST /ext/v1/task-decisions/take` (khóa app, `tasks.write`): `{"items": [{"id", "action", "item_id", "kind"}]}`, tối đa 20; quyết định `pending` thành `taken`; `taken` quá 30 phút chưa báo được đưa lại. Quyết định chưa xong sau 24 giờ kể từ lúc chủ bấm → `failed`, `expired` (Việc ghi chú, chủ bấm lại nếu vẫn muốn; app ngừng hẳn thì trang Việc vẫn hiện hết hạn và bấm lại được): app ngừng vài ngày không duyệt bản nháp đã có thể đổi.
- `POST /ext/v1/task-decisions/{id}/result` `{"ok", "error"}` (khóa app): chỉ quyết định `taken` của chính app; `ok=false` cần mã lỗi `[a-z][a-z0-9_]{0,39}` (vd `low_seo`, `not_found`, `not_allowed`, `state`). Ghi `done`/`failed`, dòng thời gian Việc, audit `app_task.decision_result`. Lỗi: 404, 409 `state`, 422.
- Việc vẫn tự đóng khi app thôi liệt kê việc (như cũ). Việc app thôi liệt kê mà quyết định còn `pending` → `failed`, `item_gone`; còn `taken` (app đã nhận, kết quả báo về bị lỡ) → `done`.
- Web trang Việc (`form = app`): nút "Duyệt ngay trên ONE" cho chủ khi app cho phép và không có quyết định đang mở; dòng trạng thái quyết định gần nhất. Nút "Mở việc này trong app" giữ nguyên.
- ONE không gửi gì ra ngoài: app làm đúng như nút duyệt của chính app (cùng kiểm tra).
- Rollback: `alembic downgrade 118_app_notes` (từ chối khi còn quyết định) → revert PR.
## 136. Đổi khóa app một lần cho mọi nguồn, báo rõ khóa bị từ chối (ONE-208) — E2 (không migration)

Sự cố 22/12/2026: app chỉ giữ một khóa ONE còn hiệu lực; tạo khóa mới làm khóa cũ bị thu hồi, 11 nguồn còn giữ khóa cũ bị 401 suốt 2 ngày mà web chỉ báo "chậm đồng bộ". Founder 24/12/2026: đổi một lần cho tất cả.

- `POST /org/data-sources/app-key` `{"host", "port", "secret"}` (**chỉ owner**): gắn khóa `tdai_…` cho mọi nguồn `thanhduc_api` chưa xóa của tổ chức có đúng cổng `host:port`, trong một giao dịch (niêm phong riêng từng nguồn như `/secret`), rồi xếp một lượt đồng bộ `manual` mỗi nguồn. Nguồn tạm dừng, đang có lượt mở hoặc đã đủ 6 lượt/giờ thì chỉ gắn khóa. Trả `{"sources", "queued"}`; 404 khi không có nguồn nào ở cổng đó, 422 khóa sai dạng, 503 chưa cấu hình khóa công khai. Audit `source.secret_set` từng nguồn (không có khóa).
- API không nối được tới app (chỉ dịch vụ sync ở mạng đó) nên không thử khóa trước; khóa sai hiện ra ở lượt đồng bộ vừa xếp.
- Số liệu (`GET /org/business-metrics`, khối `data`): thêm `sources_key_rejected` (nguồn `active` có lượt mới nhất hỏng vì `provider_auth_failed`, mọi loại nguồn) và `sources_stale_other` (chậm vì lý do khác). `sources_failed`, `sources_stale` giữ nghĩa cũ, nên facts của agent, KPI và cờ Auditor không đổi. Bảng tuần thêm `sources_key_rejected`.
- Web: trang Nguồn dữ liệu có mục "Đổi khóa app bán hàng"; Số liệu bán hàng và Bảng tuần báo riêng số nguồn bị từ chối khóa.
- Rollback: revert PR.
## 137. Thẻ quyết có số tiền trên trang Hôm nay (ONE-210) — E2 (không migration)

Founder 24/12/2026 (thẻ "Chọn cách áp dụng Đội AI cho ONE?": làm cả 3, thẻ tiền trước): tin AI soạn và cuộc gọi trong ngày gom thành vài thẻ, mỗi thẻ có số tiền và một nút.

- `GET /org/money-cards` (**chỉ owner**, chỉ đọc, một ảnh chụp dữ liệu): `{"cards", "can_send", "stale_hours"}`. Thẻ tin (`collect`, `repurchase`, `quote`, `review_ask`): `items` (tối đa 50 tin sẵn sàng: `id`, `case_id`, `title`, `body`, `amount_minor`), `ready`, `amount_minor` (cộng của `items`), `with_app` (app đang giữ), `changed` (số nợ trong tin khác số nợ hiện tại), `hand` + `hand_minor` (app không gửi được: không có app gửi, khách chưa có mã ở app, chưa gắn Zalo, gửi lỗi, loại tin đang tắt), `paused`, `synced_at`, `stale`. Thẻ `calls`: Việc gọi đang giao cho chủ.
- Số tiền: tin nhắc nợ = nợ còn lại; tin mời mua lại = giá trị đơn gần nhất không hủy (đơn đã mua, **không phải dự báo**). Loại khác không có số.
- `stale` khi nguồn của các số trong thẻ chưa đồng bộ quá 24 giờ: web không hiện nút gửi, chỉ đường tới Nguồn dữ liệu (sự cố khóa app 22/12). 
- **Kiểm lại lúc gửi** (review #438 M1), cho cả nút trên thẻ, gửi nhiều và gửi từng tin ở trang AI làm thay: tin nhắc nợ nêu số tiền khác nợ hiện tại, hoặc khách hết nợ → không gửi, lý do `old_amount`; tin nhắc nợ hay mời mua lại có nguồn chưa đồng bộ quá 24 giờ → không gửi, lý do `old_data`. Gửi từng tin trả 409, gửi nhiều đếm vào `skipped`. Nhận ra cả cách viết chủ tự gõ: `VNĐ`, `đồng`, `1tr`, `1,5 triệu`, `800k`, số có dấu chấm không kèm đơn vị. Chủ bấm "Soạn lại" để lấy số mới. Tin chủ tự viết không nêu số tiền vẫn gửi được khi còn nợ.
- **ONE-218** (Founder chốt 25/12/2026, đợt "Ổn định"): nguồn đang lỗi, hoặc lượt đồng bộ xong gần nhất bị từ chối khóa, tính là `stale`/`old_data` ngay, không đợi 24 giờ. Kiểm thêm một lần lúc app lấy tin (`POST /ext/v1/outbox/take`): số nợ đã đổi hoặc số liệu dừng sau khi chủ duyệt → tin không đi, dòng gửi `cancelled`, tin nháp quay về chủ, Việc có ghi chú. Tin app đã nhận rồi thì không rút. Tự quyền A+ (§101) bỏ qua tin có số cũ, để chủ quyết.
- Gửi từ thẻ xong quay về trang Hôm nay kèm thông báo.
- Nút gửi dùng đúng `POST /org/agent-staff/drafts/zalo` (§126): mỗi tin được tick là một lần chủ duyệt; thẻ hiện nguyên chữ từng tin, bỏ tick được. ONE không tự gửi, không gọi model.
- Rollback: revert PR.
## 138. Agent làm Việc CEO chia, agent khác kiểm (ONE-211) — E2 (migration 120)

Founder 24/12/2026 (thẻ "Làm cả 3, thẻ tiền trước", phần 2): agent tự phối hợp, chủ chỉ nghe khi xong hoặc kẹt. Chỉ việc nội bộ (mức A): báo cáo và bản nháp trong ONE. Gửi khách và chi tiền vẫn chờ chủ duyệt.

- Đề xuất của CEO (§121): mỗi Việc có thêm `ai` (mặc định `false`). CEO chỉ thấy các phòng mà agent nhận được việc (`agents` trong prompt); mục `ai` ở phòng khác tự về `false`. `ai` không đi cùng `app_brief`.
- `POST /org/requests`, `/items`, `/decide`: mỗi mục nhận thêm `ai`, `why` (tối đa 300 ký tự, che SĐT/email). `ai` không đi cùng `assignee` hay `app_brief` (422). Kế hoạch ngày (§124) chuyển `ai` và `why` của CEO sang Việc.
- Agent nhận Việc khi đủ cả ba: chủ đã bật AI làm thay cho phòng (§98), agent của phòng đang chạy, và có một agent khác đang chạy để kiểm (Kiểm soát, không có thì CEO). Thiếu một điều kiện thì giao như cũ.
- `agent_work` (một dòng mỗi Việc): `working` → `checking` → `passed` | `to_owner` | `dropped`; `round` 1 hoặc 2. Dòng đã kết thúc không sửa được (trigger).
- Worker (chung công tắc `AGENT_STAFF_ENABLED`): tạo task cho agent của phòng (đúng input của task con CEO), xong thì tạo task kiểm. **Đạt** → Việc đóng `completed`. **Chưa đạt** → làm lại một lần kèm góp ý. **Cần người**, chưa đạt lần hai, hết ngân sách, lỗi, agent/phòng bị tắt, hoặc quá 6 giờ chưa chạy xong → giao chủ kèm lý do. Người nhận, chuyển hoặc hủy Việc thì agent dừng; task chưa chạy bị hủy.
- Mỗi Việc xử lý trong savepoint riêng: một Việc gặp lỗi thì phần dở được hoàn lại và Việc đó giao chủ (lý do `error`), các Việc khác vẫn chạy. Mất kết nối hay deadlock thì lượt sau thử lại.
- Việc bán hàng hoặc chăm sóc khách kiểm đạt vẫn ghi rõ tin nháp chưa gửi, chờ chủ duyệt.
- Agent kiểm đọc Việc và phần được phép của báo cáo (danh sách cho phép theo loại). Tên khách, nội dung tin soạn cho khách và tin của khách **không** đưa cho agent kiểm; với tin bán hàng và chăm sóc khách, agent kiểm chỉ dựa vào tóm tắt và số lượng, chủ vẫn đọc từng tin trước khi gửi. Kết luận lưu `agent_reports` loại `work_check` (admin+).
- Model giả không bao giờ kết luận đạt, nên không tự đóng Việc.
- Mỗi bước ghi dòng thời gian Việc với tên agent làm; audit `agent_work.take`, `agent_work.finish`, `task.create` (nguồn `agent_work`). Khóa task `agent-work:` bị `POST /org/tasks` từ chối.
- `GET /org/cases/{id}` thêm `agent_work` (`status`, `round`, `role`, `checker`, `reason`, `task_id`, `finished_at`) hoặc `null`. Web: trang Việc có dòng "AI làm việc này", dòng tạo Việc có ô "Để AI làm".
- Chi phí: mỗi Việc tối đa 4 lượt chạy agent (2 làm, 2 kiểm), trong ngân sách của từng agent.
- Rollback: tắt AI làm thay ở phòng, hoặc `AGENT_STAFF_ENABLED=0`; `alembic downgrade 119_app_task_decisions` (từ chối khi còn dữ liệu) → revert PR.
## 139. Trang Đội AI hôm nay (ONE-212) — E2 (không migration)

Founder 24/12/2026 (thẻ "Làm cả 3, thẻ tiền trước", phần 3): một trang thấy agent nào đang làm gì, ra kết quả gì, kẹt ở đâu, cần chủ quyết gì.

- `GET /org/team` (admin+, chỉ đọc, một ảnh chụp dữ liệu, code đếm, không gọi model):
  - `agents`: mỗi agent có `state` (`running`, `queued`, `no_budget`, `idle`, `paused`), việc đang làm, số lượt xong hôm nay, lần xong gần nhất.
  - `done`: Việc agent làm và agent khác kiểm đạt hôm nay, cùng các task agent khác xong hôm nay. Một Việc tính một lần dù có nhiều task.
  - `doing`: task agent đang chạy hoặc chờ chạy.
  - `stuck`: Việc agent giao lại chủ mà còn mở (kèm lý do), task agent lỗi hôm nay, agent hết ngân sách.
  - `decide`: số tin AI soạn chờ gửi (**chỉ chủ thấy**), mục chờ duyệt, yêu cầu chờ nghiệm thu, Việc đã nhắc 3 lần.
  - `feed`: tối đa 30 dòng của 3 ngày, mới nhất trước. Mỗi dòng nêu tên việc và kết quả.
- Mỗi danh sách tối đa 20 dòng, `total` là số thật. "Hôm nay" theo múi giờ của tổ chức.
- Web `/team` (menu Điều hành): bốn câu hỏi nhanh kèm số, bấm thì tới phần trả lời. Trang không có nút thay đổi dữ liệu.
- Rollback: revert PR.

## 140. Loại tin Xác nhận đơn được cơ sở dữ liệu nhận (ONE-213) — E2 (migration 121)
- ONE-164 (§112) thêm loại `zns_order_confirm` vào code nhưng quên ràng buộc CHECK của `send_switches.kind` và
  `sent_messages.kind` (087). Hậu quả: app báo đã gửi xác nhận đơn (`POST /ext/v1/sent-log`) bị 500 và mất cả lượt báo; chủ
  bật/tắt công tắc Xác nhận đơn cũng 500. Migration 121 mở hai ràng buộc thêm loại này.
- Quay lại: `alembic downgrade 120_agent_work` từ chối khi đã có dòng `zns_order_confirm` (không xóa dữ liệu).

## 141. Bài Zalo OA và Google Business mỗi ngày trong lịch nội dung (ONE-214) — E2 (migration 122; ONE không gửi ra ngoài, không gọi model)

Founder 24/12/2026: Zalo OA và Google Business "mỗi ngày đều phải có bài". ONE chọn chủ đề từng ngày; app Marketing viết, chủ duyệt trong app, tới ngày app đăng.

- **Kênh mới `google_business`** trong `content_plan_items`: chữ như mục Zalo OA (`product`, `key_message`, `cta`; che SĐT/email khi chủ sửa), không `platforms`, không `broadcast`. `google_per_week` 0–7 khi lập lịch (form cũ không gửi = 0). Chủ đề lấy từ khóa Search Console trước (Zalo OA lấy sản phẩm bán chạy trước).
- **Không lặp bài**: mục Zalo OA và Google đi tiếp danh sách chủ đề từ số mục của 3 tháng trước, hết vòng thì đổi góc viết (giới thiệu, cách chọn, mẹo dùng, hỏi đáp; với từ khóa: trả lời, kinh nghiệm, lỗi hay gặp, khi nào gọi thợ). Google coi bài trùng là spam.
- `POST /org/content-plan/fill` đã thay bằng `POST /org/content-plan/pace` (§142). Audit `content_plan.fill` cũ vẫn được đọc như nhịp 7 bài/tuần.
- **App đọc**: `GET /ext/v1/content-plan?channel=google_business` (quyền `content.read`): như `zalo_oa`, không có `broadcast`. `accept`, `posted`, `skip`, `unskip` dùng chung.
- Giao bù (§119) không thêm bài Zalo OA khi kênh đã có bài mọi ngày còn lại.
- Rollback: downgrade 122 từ chối khi còn mục `google_business` (xóa mục trước).

## 142. Chỉnh số bài mỗi tuần trên lịch đã lập (ONE-215) — E2 (không migration; ONE không gửi ra ngoài, không gọi model)

Founder 24/12/2026: "tôi có để điều chỉnh số lượng bài ở đâu". Trước đó số bài mỗi tuần chỉ nhập được lúc lập lịch một tháng còn trống. Nay một chỗ cho mọi kênh: Lịch nội dung › Số bài mỗi tuần.

- `POST /org/content-plan/pace` (admin+) `{"month", "web_per_week"?, "facebook_per_week"?, "video_per_week"?, "oa_per_week"?, "google_per_week"?}` (giới hạn như lúc lập lịch; phải có ít nhất một kênh; kênh không gửi thì không đụng). Áp dụng từ ngày mai tới cuối tháng, tháng đã có hoặc chưa có lịch; tháng ngoài khoảng → 422. Trả `{"month", "added", "skipped", "kept_over", "items", "pace"}`.
- **Tăng**: thêm mục vào ngày chưa có mục nào của kênh trong tuần (ngày chỉ có mục đã bỏ qua tính là trống), chủ đề đi tiếp như §141. **Giảm**: phần dư chuyển "bỏ qua", giữ lại rải đều trong tuần. Bỏ mục chưa app nào nhận trước, rồi mới tới mục app đã nhận. Không bỏ: mục đã đăng, mục có bài ONE đang chờ duyệt/đã duyệt, mục broadcast, mục người đã lưu sửa (audit `content_plan.change`), video app đã nhận. `kept_over` = số mục giữ lại vượt số đã chọn; web báo cho chủ và hiện số thực còn lại. Tuần thiếu ngày tính theo tỉ lệ.
- App đã nhận mục bị bỏ qua thì đọc thấy `status = "skipped"` ở `GET /ext/v1/content-plan` và tự gỡ bài chưa đăng, kể cả bài đã duyệt hẹn ngày. Bài kịp đăng trước khi app biết: `POST /ext/v1/content-plan/{id}/posted` nhận và đưa mục trở lại lịch, không mất số liệu. Mục chính app đã bỏ qua vẫn 409 `skipped`.
- `GET /org/content-plan` trả thêm `pace` (số bài mỗi tuần của từng kênh cho phần còn lại của tháng): số đã ghi nếu lịch còn khớp, không thì mức cao nhất lịch đang đủ. Web chỉ gửi kênh có số vừa đổi.
- Audit `content_plan.pace {month, added, skipped, <số bài của kênh đã gửi>}`: lịch ONE tự lập ngày 25 (§118) theo số mới nhất của từng kênh. Tháng mới chỉ có bài Zalo OA / Google (chủ bấm "mỗi ngày một bài" trước ngày 25) vẫn được lập các kênh còn lại.

## 143. Giới hạn gọi cổng kế hoạch bài (ONE-216) — E2 (không migration, không quyền mới)

- Các đường `/ext/v1/content-plan…` dùng khóa `content.read` (đọc, accept, posted, skip, unskip) tính chung 600 lần/phút mỗi địa chỉ, thay cho 30: app đọc theo kênh và tháng rồi báo nhận từng mục, lịch mỗi ngày một bài (§141) cần hơn 60 lần gọi trong một lượt. Quá giới hạn vẫn 429, app thử lại lượt sau. Các cổng khác, kể cả `/ext/v1/content-plan/stats`, giữ 30 lần/phút.

## 144. Sức khỏe hệ thống (ONE-217) — E2 (migration 123; ONE không gửi ra ngoài, không gọi model)

Founder 25/12/2026 chốt đợt "Ổn định, giảm duyệt, đo tiền trước". 22–24/12 đổi khóa app làm 11 nguồn bị từ chối hai ngày, màn hình chỉ ghi "chậm"; lỗi của bộ chạy nền chỉ nằm trong log.

- **`service_health`** (nhóm business): một dòng cho mỗi dịch vụ (`worker`), bước và tổ chức. Worker ghi nhịp `loop` khoảng 1 lần/phút (`last_ok_at`, không gắn tổ chức); bước vừa lỗi có `last_failed_at` và `failures`. Tên bước lấy từ câu log cố định trong code, không có tên khách hay nội dung lỗi (nguyên nhân lỗi: §165). Lỗi của riêng một tổ chức chỉ tổ chức đó đọc được (RLS); lỗi của cả dịch vụ (`organization_id` NULL) mọi tổ chức đọc được. Bước chỉ chạy cho chính ONE (hóa đơn tháng, phí khách mới, khách tiềm năng) gắn tổ chức của ONE (ONE-221). Ghi hỏng thì worker vẫn chạy tiếp.
- `GET /org/health` (admin+): `{ok, checked_at, timezone, problems[{key, text}], worker{alive, last_beat_at}, steps[{step, title, last_failed_at, failures}], sources[{name, entity, state, last_synced_at}], source_counts, apps[{name, last_used_at, silent}]}`. Ngưỡng: worker im 10 phút (`worker_silent`); bước lỗi trong 2 giờ (`worker_step`); nguồn bị từ chối khóa, lỗi, hoặc quá 2 lần chu kỳ chưa đồng bộ (`sources_key_rejected`, `sources_failed`, `sources_late`, cùng cách tính với Số liệu bán hàng, ONE-208); app chưa gọi về ONE 3 giờ (`app_silent`).
- `GET /org/command-center` và bản tin sáng thêm `health {total, lines}` (tối đa 3 dòng). Chữ Zalo của bản tin sáng (app bán hàng gửi) có các dòng này ngay dưới tiêu đề. Bản tin lưu trước ONE-217 không có trường này.
- **Báo ngay (ONE-220)**: `GET /ext/v1/health-alert` (quyền `reports.read`, chỉ đọc) → `{problems[{key, text}]}`, mỗi loại một mục, chỉ gồm `worker_silent`, `sources_key_rejected`, `sources_failed`, `app_silent`. App bán hàng hỏi định kỳ và tự nhắn Zalo cho giám đốc của chính công ty; ONE không gửi gì. Nguồn chậm và bước lỗi lẻ chỉ nằm ở bản tin sáng.
- Giới hạn: worker đứng hẳn thì không lập được bản tin sáng; lúc đó chỉ trang Hôm nay và Sức khỏe hệ thống báo. Bước thêm mới trong vòng lặp worker phải có tên tiếng Việt ở `system_health.STEP_VI` (test khóa).
- Quay lại: downgrade 123 xóa bảng (chỉ là trạng thái của worker, ghi lại trong 1 phút).

## 145. Test chặn lỗi hay lặp (ONE-219) — E2 (không migration, không đổi code chạy thật)
- Đường dẫn: mọi đường `/org/...` web viết sẵn phải có trong API với đúng phương thức (`test_repeat_errors219.py`). Danh sách cho phép của web đã có NC-211-02 giữ. Đường ghép bằng biến chỉ so phần chữ cố định.
- Số thứ tự: số migration và số mục của tài liệu này chỉ dùng một lần; migration là một chuỗi, số tăng dần, tên file trùng revision.
- Nửa đêm: file test ghi "hôm nay" vào hằng số, hoặc dùng hàm của file như vậy, chạy trước; lượt test có database bắt đầu từ 23:50 đến 00:07 giờ Việt Nam thì chờ đến 00:07. Không bỏ qua test nào.

## 146. Duyệt buổi sáng (ONE-222) — E2 (không migration; ONE không gửi ra ngoài, không gọi model)

Founder 25/12/2026 chốt đợt "Ổn định, giảm duyệt, đo tiền trước", phần 2: mọi thứ chờ chủ gật đầu nằm một chỗ, duyệt nhiều mục một lần.

- `GET /org/morning` (**chỉ owner**, chỉ đọc, một ảnh chụp dữ liệu): bốn danh sách `{total, items}`, mỗi danh sách tối đa 50 mục, `total` là số thật.
  - `posts`: mục chờ của app phòng ban mà app cho duyệt một chạm (§135), kèm `app`, `link`, `overdue`, `failed` (lần duyệt trước không xong, vì sao). `with_app` = đã duyệt, app chưa báo kết quả (quá 24 giờ thì quay lại danh sách).
  - `accept`: Việc ở bước nghiệm thu, giao cho chính người đang xem hoặc đã nhắc đủ 3 lần, kèm `result` (ghi chú của người làm khi báo xong) và `by`.
  - `requests`: yêu cầu giao phòng ban đã đóng hết Việc, kèm `works[{title, done, result}]`.
  - `subtasks`: việc CEO đề xuất (`ceo.subtask`) còn hạn, kèm `role_key`, `brief`.
  - `others` (số mục Chờ duyệt loại khác: thư, bài ONE tự đăng, quy tắc A+) và `exceptions` (Việc chờ chủ quyết, không tính bước nghiệm thu): chỉ đếm, phải mở trang riêng để đọc đủ.
- `checked` = chọn sẵn, chỉ khi màn hình đủ thông tin để gật đầu: Việc có ghi kết quả, yêu cầu xong mọi Việc, đề xuất CEO hiện đủ. **Bài đăng không bao giờ chọn sẵn** vì ONE không giữ nội dung bài.
- `POST /org/morning/approve` (**chỉ owner**) `{"kind": "posts|accept|requests|subtasks", "ids": [1–50 id, không trùng]}` → `{"done", "skipped"}`. Mỗi id đi qua đúng hàm và kiểm tra của trang riêng, một giao dịch riêng, audit như cũ. Mục đã đổi trạng thái, hết hạn hoặc không thuộc danh sách thì bỏ qua, vẫn còn chờ. Không duyệt được thư, bài ONE tự đăng hay quy tắc A+ qua đường này. Từ chối hoặc trả lại làm ở trang riêng.
- Web `/morning` (menu Việc & duyệt, nút trên Hôm nay): thẻ tiền (§137) ở trên, rồi bốn danh sách.
- Quay lại: revert PR.

## 147. Agent làm và kiểm chéo thêm bốn phòng (ONE-223) — E2 (migration 124; ONE không gửi ra ngoài)

Founder 25/12/2026, phần 2 "giảm duyệt": Việc nội bộ ở các phòng còn lại bớt quay về chủ. Mở rộng §138.

- Bốn phòng `strategy`, `product`, `engineering`, `auditor` bật/tắt ở `POST /org/agent-staff/departments` (**chỉ owner**). **Mặc định tắt**, migration không bật phòng nào. `GET /org/agent-staff` thêm `work_only`: phòng chỉ làm Việc nội bộ được giao cho AI (`ai: true`). Bật các phòng này không chuyển Việc nào đang chờ người.
- Agent phòng đó viết báo cáo trong ONE, agent khác kiểm (Kiểm soát; Việc của phòng Kiểm soát thì CEO kiểm; không ai tự kiểm mình). Luật vòng làm, sửa một lần, giao chủ giữ như §138. Mỗi lượt làm và kiểm tính vào ngân sách AI.
- Kế hoạch của CEO (kế hoạch ngày, tách yêu cầu) tự thấy phòng nào giao được cho agent và làm được việc gì (`AGENT_CAN`).
- Agent kiểm chỉ đọc phần được phép của báo cáo (`work_check.view`): lời viết, đề xuất, số tổng của doanh nghiệp; không có bảng dữ liệu gốc.
- **Không mở phòng Nghiên cứu**: nguồn model nêu ra chưa ai kiểm được. Dịch vụ kỹ thuật chưa có agent.
- Quay lại: tắt bốn phòng rồi `alembic downgrade 123_service_health`; downgrade từ chối khi còn phòng đang bật hoặc còn `agent_work` của các phòng này (không xóa dữ liệu).

## 148. ONE mang về bao nhiêu mỗi tuần (ONE-224) — E2 (không migration; ONE không gửi ra ngoài, không gọi model)

Founder 25/12/2026, phần 3 "đo tiền trước": mỗi tuần một con số, tiền ONE mang về trừ tiền ONE tốn. Dựa trên §105.

- `GET /org/effect/weeks` (admin+, chỉ đọc): 8 tuần trọn gần nhất (thứ Hai đến Chủ nhật, giờ Việt Nam), mới nhất trước. Mỗi tuần: `old_customers`, `old_extra_minor`, `new_customers`, `new_orders_minor`, `extra_minor`, `ai_cost_minor`, `net_minor`, `collected`, `owner_minutes`; chung: `gross_percent`, `gross_month`, `old_enough`, `control_matured`, `min_control`, `started_at`.
- **Khách cũ:** một tuần không đủ khách đối chứng để so. Mức mua thêm mỗi khách tính từ khi bắt đầu đo (mỗi khách một lần), nhân số khách có Việc ONE vừa đủ 30 ngày trong tuần. Dưới 20 khách đối chứng thì `null`, không ghi 0. Số tuần cũ có thể đổi khi có thêm dữ liệu.
- **Khách mới:** toàn bộ đơn đầu của khách hỏi, như §105, không có đối chứng.
- **Còn lại** = (khách cũ + khách mới) × lãi gộp của tháng trọn gần nhất (trong 3 tháng) mà app quản lý gửi (§133) − tiền AI. Không có lãi gộp thì `null`: ONE không tự đoán. Khách cũ chưa đủ mẫu thì con số này chưa gồm khách cũ.
- **Tiền AI** khớp trang Chi phí: tiền thật cộng phần còn giữ chỗ của lượt gọi chưa rõ giá.
- **Nợ thu qua Việc** để riêng, không cộng: tiền khách vốn đã nợ.
- **Phút của chủ:** từ audit thao tác của owner; hai thao tác cách nhau không quá 10 phút là một lượt, mỗi lượt cộng 1 phút. Chỉ xem mà không bấm thì không thấy, nên là mức thấp nhất. Không quy ra tiền.
- Bản tin sáng **thứ Hai** thêm `effect_week` (tuần vừa xong, kèm `lines`), hiện ở trang Bản tin và trong chữ Zalo của bản tin (app bán hàng gửi như cũ, không thêm tin). Chưa đo, chưa tốn gì thì không có. Agent CEO không nhận phần này.
- Web: khối "Theo tuần" đầu trang Hiệu quả ONE.
- Quay lại: revert, không có dữ liệu mới.

## 149. Quy tắc tự quyền gửi thật tin nhắc nợ qua Zalo (ONE-225, GOVERNANCE "Gửi theo quy tắc tự quyền (A+)") — E2 (migration 125; có gửi ra ngoài, **mặc định tắt**)

Founder 26/12/2026 06:57 VN chọn "Cho làm, mặc định tắt". Mở rộng §101 (quy tắc) và hộp thư app (`app_outbox`, ONE-153). Merge hay migration **không bật gì**: chỉ khi owner duyệt một quy tắc kênh `app_zalo` ở Chờ duyệt thì mới có tin tự gửi. Quy tắc cũ vẫn là chạy thử.

- **Kênh** `app_zalo` bên cạnh `dry_run` (mặc định của API và form). ONE xếp tin vào `app_outbox` với `rule_id`; app kết nối có quyền `messages.send` gửi qua Zalo như tin chủ duyệt tay. ONE không gọi Zalo.
- **Phê duyệt kỹ thuật (điều 5):** mỗi tin có một dòng `autonomy_sends` (quy tắc, tin nháp, hash chữ, số nợ) và một dòng `app_outbox` cùng hash. Với kênh này hai bảng đó giữ vai `outbound_actions` + phê duyệt kỹ thuật của ADR-0005 D9, vì tin đi qua app chứ không qua bộ gửi của ONE. Trigger DB từ chối tin mang `rule_id` nếu quy tắc không đang chạy, thiếu dòng `autonomy_sends` khớp, hoặc `queued_by` khác người duyệt quy tắc; và từ chối giao cho app khi quy tắc đã dừng. Mỗi tin nháp chỉ được lấy một lần mỗi kênh. Tin `failed` hay chưa rõ không tự gửi lại.
- **Điều kiện tạo hay duyệt quy tắc gửi thật** (409): `no_app`, `many_apps`, `no_source` (app chưa gắn nguồn mã khách), `app_old` (app chưa báo phản ứng khách trong 60 phút). `GET /org/autonomy` trả `zalo_problem`.
- **Lúc xếp hàng:** như §101 (đúng mẫu, chưa ai sửa, số liệu mới, trong giờ, dưới mức nợ, dưới số tin/ngày), cộng: công tắc nhắc nợ đang bật (§110), trong `PER_DAY` của tổ chức, khách có mã ở app, mỗi khách cách nhau ít nhất 48 giờ dù có nhiều khoản nợ, và khách từng phàn nàn hay xin ngừng sau tin của ONE thì không bao giờ tự nhắn nữa (chủ vẫn gửi tay được).
- **Lúc app lấy tin** (`POST /ext/v1/outbox/take`): khóa quy tắc trước, xét ngắt mạch, rồi kiểm lại giờ gửi, app còn báo phản ứng, số liệu, và chữ soạn lại phải trùng. Ngoài giờ thì chờ; qua ngày thì rút về chủ; chữ khác thì rút về chủ.
- **Ngắt mạch (điều 6)**, tính từ lúc duyệt: khách phàn nàn (`complaint`: app báo hoặc phiếu hỗ trợ loại phàn nàn), xin ngừng (`opt_out`), 3 tin lỗi của quy tắc trong 24 giờ (`failed`), báo cáo Kiểm soát có cờ (`auditor`), chạm hạn mức (`limit`, sau khi app đã lấy hết tin trong hạn mức), đổi mẫu, hết hạn, Dừng, Dừng tất cả. Dừng là rút mọi tin app chưa nhận về chủ. Tin app đã nhận thì không rút được.
- **`POST /ext/v1/outbox/reactions`** `{"items": [{"id": <tin>, "kind": "complaint|opt_out"}]}` (≤50, quyền `messages.send`) → `{"recorded": n}`. App gọi trước mỗi lần lấy tin, danh sách rỗng nghĩa là đã xem và không có gì. Không gửi chữ hay tên khách. Tin không phải của app đó thì bỏ qua. Bảng `outbox_reactions` (RLS, chỉ thêm) và `connected_apps.reactions_at`.
- **Lịch sử nói thật:** Việc và audit ghi hệ thống gửi theo quy tắc, không ghi chủ bấm; `case_drafts.decided_by` là người duyệt quy tắc.
- **Giới hạn còn lại:** nhận ra khách phàn nàn dựa vào từ khóa ở app, có thể sót; khách trả lời qua điện thoại thì phải mở phiếu phàn nàn ở ONE.
- Web: form chọn cách chạy (mặc định chạy thử), Chờ duyệt ghi rõ GỬI THẬT, "Đã tự làm hôm nay" hiện kết quả từng tin.
- Quay lại: bấm Dừng tất cả tự quyền là ngừng ngay. `alembic downgrade 124_more_agent_work` từ chối khi đã có quy tắc gửi thật hoặc phản ứng của khách (không xóa dữ liệu).

## 150. Gợi ý nhập hàng (ONE-226, PROCESSES P7) — E2 (migration 126; ONE không đặt hàng, không gửi gì cho nhà cung cấp, không gọi model)

Hàng sắp hết thành một Việc "Nhập hàng" cho mỗi nhà cung cấp; chủ chốt số lượng và duyệt chi; nhân viên đặt trong phần mềm bán hàng; ONE theo dõi tới khi hàng về.

- **Dữ liệu đọc thêm, không thêm nguồn và không đổi khóa.** Nguồn tồn kho của API app (`thanhduc_api`, chế độ `primary`) đọc kèm `/suppliers`, `/purchase-orders`, `/payables`; phần nào khóa không có quyền, app bản cũ chưa có, quá giờ hay đứt mạng thì bỏ qua (`purchases_unread`, `payables_unread`), giữ số cũ, tồn kho vẫn được ghi. Nguồn phiếu dịch vụ giữ thêm hàng đã dùng trên phiếu. Chế độ so sánh không đọc phần này.
- **Bảng mới** (RLS, `one_app` chỉ đọc, `one_sync` ghi): `biz_purchase_orders` (số, nhà cung cấp, trạng thái `draft|ordered|partial|received|cancelled`, ngày đặt, dự kiến, ngày về đầu tiên, tổng), `biz_purchase_lines`, `biz_payables` (còn nợ, âm là trả trước), `biz_service_lines`. `biz_inventory` thêm `reserved`, `min_level`. Không lưu MST, ghi chú, tên nhân viên; số điện thoại trong tên nhà cung cấp bị che.
- **Cách tính** (`restock_p7.py`): tốc độ = số lớn hơn giữa 30 ngày/30 và 90 ngày/90, gồm hàng trên đơn (không hủy) và hàng dùng khi sửa máy, chỉ khi bán ở ít nhất 2 ngày khác nhau; thời gian giao = trung vị từ ngày đặt tới ngày về đầu tiên của nhà cung cấp gần nhất (1–60 ngày, chưa có thì 3). Nhắc khi bán được + đang về không đủ cho thời gian giao + 7 ngày, hoặc dưới mức tối thiểu của phần mềm. Nên nhập = đủ 30 ngày sau khi hàng về. Tồn âm tính là 0. Đơn mua đặt quá 90 ngày chưa về không tính là đang về. Hàng ngừng bán thì bỏ qua. Tiền theo giá nhập gần nhất (chưa VAT), không có thì giá vốn; mã chưa có giá được đếm riêng.
- **Mở Việc:** worker mỗi giờ (`RESTOCK_ENABLED=1` mặc định), tối đa 10 Việc mở, 30 mã mỗi Việc, một Việc mở mỗi nhà cung cấp; nghỉ 7 ngày sau khi bỏ qua hoặc hủy, 2 ngày sau khi mua xong hoặc tự đóng vì hàng đủ lại. Số tồn dừng quá 24 giờ thì không mở và không tự đóng.
- **Các bước** (process `restock`): `decide` (chủ, C, không leo thang; danh sách tự theo số tồn mỗi 6 giờ; hàng đủ lại thì tự đóng) → `order` (Vận hành) → `receive` → xong. Đơn mua của nhà cung cấp đó, tạo sau khi mở Việc và có mã trong danh sách, tự chuyển Việc sang chờ hàng; hủy thì về lại bước đặt (chưa có bản chủ duyệt thì về chủ); đơn mua soạn nháp từ trước khi mở Việc thì không nhận ra, nhân viên bấm Xong; về đủ thì đóng `received`. Không có dữ liệu đơn mua thì nhân viên bấm Xong. Hạn chờ hàng = ngày dự kiến của đơn mua. Kết quả không ghi tiền (tiền trên Việc là tiền thu).
- **`restock_lists`** (chỉ thêm): từng bản danh sách ONE đề xuất và bản chủ duyệt.
- **API:** `GET /org/restock` (admin+); `POST /org/cases/{id}/restock` `{"lines": [{"product_id", "quantity"}], "note"}` (**chỉ owner**; chỉ mã có trong danh sách; 422 `product|quantity|lines`, 409 sai bước). `GET /org/cases/{id}` thêm `restock` kèm `debt_minor`. Bước `order` và việc nhảy thẳng từ `decide` sang chờ hàng không làm được bằng nút chuyển bước thường (`Step.check_only`: chỉ dữ liệu đồng bộ mới cho nhảy).
- **Duyệt buổi sáng** thêm loại `restock`: không bao giờ chọn sẵn; id là id **danh sách**, danh sách đã đổi sau khi mở trang thì không được duyệt. Bản tin sáng nhắc số đề xuất đang chờ.
- Người được giao đặt hàng thấy bản chủ duyệt ngay trên Việc của tôi (`/org/my/cases` trường `restock`: nhà cung cấp, lời dặn, mã, tên, số lượng), không có giá nhập và công nợ.
- Quay lại: `RESTOCK_ENABLED=0` là ngừng mở Việc mới. `alembic downgrade 125_auto_zalo` từ chối khi đã có Việc nhập hàng; các bảng chép từ app thì bỏ được.

## 151. Theo dõi sửa máy (ONE-227, PROCESSES P4) — E2 (migration 127; ONE không nhắn khách, không gọi model, không ghi ngược vào app)

Phần mềm bán hàng tự điều phối việc sửa và tự nhắc nhân viên về báo giá chờ khách, máy chờ trả, phiếu trễ hẹn. ONE **không mở Việc** cho ba mục này (chủ chốt 26/12/2026: app đã có), chỉ đọc số để trả lời và gom lên một màn. ONE chỉ mở Việc báo khách có máy sắp hết bảo hành.

- **Dữ liệu đọc thêm, không thêm nguồn và không đổi khóa.** Nguồn phiếu dịch vụ của API app (chế độ `primary`) đọc kèm `/one/v1/service-jobs`. App bản cũ trả 404 hoặc lỗi tạm thời thì bỏ qua (`jobs_unread`), giữ số cũ, phiếu vẫn được ghi. Đọc được danh sách rỗng nghĩa là không còn phiếu mở.
- **`biz_service_jobs`** (RLS, `one_app` chỉ đọc, `one_sync` ghi): mỗi phiếu đang mở một dòng, xong thì rời bảng. `stage`: `waiting_customer` (báo giá đã gửi, hoặc thợ chờ khách duyệt), `ready` (sửa xong hoặc khách không sửa, chờ trả), `open`. `waiting_since`, `due_at` (ngày hẹn trả tới 18:00, không có thì hạn của phần mềm; chỉ phiếu `open`), `quote_no`, `quote_minor`, `quote_valid_until`, `quote_opened`, `approved`, `repaired`. Không lưu triệu chứng, ghi chú, liên hệ, link báo giá.
- **`data_sources.parts_synced_at`** `{phần: giờ}`: lần gần nhất đọc trọn từng phần đọc kèm (`purchases`, `payables`, `jobs`), kể cả khi danh sách rỗng. `last_synced_at` của nguồn không nói thay được: nó vẫn mới khi app từ chối riêng phần đó. Phần chưa đọc lần nào thì `/org/repairs` trả `known=false`; `owed_total_minor` là `null`; quá 24 giờ thì `fresh=false`, không hiện nợ nhà cung cấp trên Việc nhập hàng, và đơn mua cũ thì không mở đề xuất nhập mới.
- **Quy trình `warranty_end`** (worker mỗi 30 phút, `REPAIR_ENABLED=1` mặc định, tối đa 10 Việc mở): bảo hành hết trong 14 ngày (nguồn máy của khách) → `tell` (Chăm sóc khách hàng), người ghi kết quả; mỗi khách mỗi tháng một lần. Nguồn dừng quá 24 giờ thì không mở.
- **API:** `GET /org/repairs` (admin+), màn `/repairs`: báo giá chờ khách từ 3 ngày, máy chờ trả từ 3 ngày, phiếu trễ quá 24 giờ, máy sắp hết bảo hành. Tên khách trên tiêu đề Việc được che số điện thoại, email.
- Quay lại: `REPAIR_ENABLED=0` là ngừng mở Việc mới. `alembic downgrade 126_restock` từ chối khi đã có Việc báo hết bảo hành.

## 152. Hỏi ONE bằng lời (ONE-228) — E2 (migration 128 chỉ thêm quyền `answers.read`; chỉ đọc, không gọi model, không gửi ra ngoài)

Chủ gõ câu thường, ONE trả số từ dữ liệu đã đồng bộ. Mã nguồn (`ask.py`) tính mọi con số; không có model viết SQL hay soạn câu trả lời.

- **Danh mục cố định, 19 loại:** khách nợ nhiều nhất, nợ quá hạn, một khách nợ bao nhiêu (theo tên hoặc mã), doanh thu, tiền đã thu, hàng bán chạy, khách mua nhiều, khách lâu không mua, cần nhập gì, hàng tồn lâu, nợ nhà cung cấp, báo giá sửa chờ khách, máy chưa lấy, phiếu trễ, số phiếu sửa, sắp hết bảo hành, Việc quá hạn, giá trị tồn kho, lãi. Số lấy cùng hàm với các màn đang có.
- **Hiểu câu hỏi:** so từ khóa, gõ có dấu hay không dấu đều được; luật hẹp xét trước. Có dấu thì "nợ" khác "nó", "mình nợ" khác khách tên Minh. Doanh thu và tiền thu so với kỳ liền trước cùng số ngày.
- **Thời gian:** hôm nay, hôm qua, hôm kia, ngày 20/12, từ ngày A đến ngày B, tuần/tháng/quý/năm này và trước, từ đầu năm, N ngày/tuần/tháng/năm qua, tháng N, quý N, năm N; câu không nhắc thời gian thì là tháng này. Còn chữ chỉ thời gian mà ONE không đọc được ("cuối tháng trước", "tháng 13", "sáng nay") thì **không trả số**, chỉ nói những kỳ ONE hiểu. Lãi lỗ cộng đủ các tháng trong kỳ, thiếu tháng nào thì nói.
- **Điều kiện ONE không lọc được** ("doanh thu của công ty Minh An") thì dòng đầu nói rõ số tính chung tất cả. Hỏi đơn chưa giao, đơn hủy thì không lấy doanh thu ra trả lời.
- **Phần đọc kèm** (phiếu sửa đang mở, nợ nhà cung cấp) dùng giờ đọc riêng (§151): chưa đọc lần nào thì nói chưa đọc được, không nói "không có"; cũ quá 24 giờ thì báo cũ.
- **Không đoán:** câu ngoài danh mục trả `understood: false` kèm câu gợi ý. Câu trả lời luôn ghi lại câu ONE đã hiểu, khoảng ngày và giờ đọc số; nguồn cũ quá 24 giờ thì báo. Hàng tồn lâu chỉ trả lời khi có đủ 90 ngày bán hàng.
- **API web:** `POST /org/ask` `{"question"}` (admin+, 1–200 ký tự) → `{understood, key, title, period, lines[], rows[{name, value}], more, href, as_of, stale, note, suggestions[]}`. Dùng POST để câu hỏi (có thể có tên khách) không nằm trong nhật ký truy cập. Câu hỏi không lưu, không ghi log.
- **API cho app:** `POST /ext/v1/ask` (khóa app, quyền mới `answers.read`, không tích sẵn) → `{understood, text, suggestions}`; `text` là một tin chữ thường tối đa 1.900 ký tự. App chỉ được đưa cho giám đốc của chính công ty. Đường này **không bao giờ** trả lãi, giá vốn hay giá trị tồn kho.
- Tên khách che số điện thoại, email như các màn khác. Mỗi câu trả lời đọc trong một giao dịch chỉ đọc, giới hạn 15 giây.
- Quay lại: bỏ tích quyền `answers.read` ở App kết nối là app hết hỏi được. `alembic downgrade 127_repair_jobs` từ chối khi còn app giữ quyền này.

## 153. ONE học từ tin chủ sửa (ONE-229) — E2 (migration 129; không gọi model, không gửi gì thêm; chỉ đổi chữ khi chủ duyệt)

Chủ sửa cùng một câu cho nhiều khách thì ONE đề xuất sửa mẫu. Chủ duyệt thì tin soạn sau đó mới dùng câu mới.

- **`case_drafts.facts`**: mẫu gốc (`base`), tin AI soạn ở dạng mẫu (`pattern`, `{khach}`, `{cong_ty}`, `{so_tien}`, `{den_han}`, `{qua_han}`, `{hang}`, `{link}`) và giá trị đã điền. Cùng quyền xem và cùng hạn xóa 90 ngày với tin. Trigger không cho đổi khi tin đã quyết.
- **Học** (`wording.py`, mỗi lượt AI làm thay): lấy tin chủ đã sửa rồi gửi, thay tên, số tiền… bằng ô, so từng câu với mẫu. Cùng một thay đổi ở ít nhất 3 khách thì tạo một dòng `message_wordings` trạng thái `proposed`. Câu chủ đã quyết (dùng, bỏ, tắt) không đề xuất lại. Tin soạn trước migration này không có `facts` nên không học.
- **Câu mới phải:** giữ `{khach}`, `{so_tien}`, `{link}` nếu câu cũ có; chỉ dùng ô mà loại tin đó có; tối đa 700 ký tự; không có link, số điện thoại, email, số tiền, số tài khoản hay ngày gõ tay, kể cả "30 tháng 12" (422 `text|slot|keep|link|personal|number`).
- **Áp dụng:** thay đúng câu trùng nguyên văn trong mẫu; câu sửa tiếp trên câu đã sửa vẫn đúng dù bật câu nào trước; mỗi câu gốc chỉ một thay đổi đang dùng. Mục "Mẫu đang dùng" là mẫu gốc cộng các câu đang dùng lúc xem. Tin không có câu đó, hoặc thiếu giá trị (ví dụ nợ không có ngày hạn), giữ câu gốc. Tin đang chờ không đổi, trừ khi chủ bấm Soạn lại. Chỉ trong tổ chức đó; mẫu gốc trong mã không đổi.
- **Tự quyền A+:** câu đang dùng nằm trong hash mẫu của quy tắc (`autonomy.live_hashes`). Đổi hay bỏ một câu là quy tắc của loại tin đó dừng (`template_changed`), chủ phải duyệt lại. Loại tin chưa đổi câu nào thì hash như cũ, quy tắc đang chạy không bị dừng khi lên bản này.
- **Hay bị bỏ:** 30 ngày qua chủ tự làm từ 5 tin một loại và không ít hơn số tin đã gửi thì trang nhắc xem lại mẫu.
- **API (chỉ owner):** `GET /org/agent-staff/wordings`; `POST /org/agent-staff/wordings` `{"template", "before", "after"}` (chủ tự sửa một câu; 409 `changed` khi câu đó không còn); `POST /org/agent-staff/wordings/{id}` `{"on", "after"?}`. Màn: AI làm thay › Mẫu tin, hiện ô dạng [tên khách].
- Quay lại: tắt từng câu ở Mẫu tin. `alembic downgrade 128_answers_read` từ chối khi chủ đã quyết câu nào.

## 154. Menu gọn (ONE-230) — E2 (không migration; chỉ đổi cách hiện, không đổi quyền, không bỏ trang nào)

- **Chưa dùng:** `GET /me` thêm `unused`: các trang mà bảng phía sau còn trống với tổ chức này (`menu.py`; chỉ trả cho admin và owner, vai trò khác nhận `[]`). Web gom chúng vào nhóm gấp "Chưa dùng" cuối menu. Có dòng dữ liệu đầu tiên thì trang tự về nhóm cũ. Trang thiết lập (nguồn dữ liệu, app kết nối, nhân viên…) không bao giờ nằm trong danh sách này.
- **Menu gọn 5 mục** cho owner và admin: Hôm nay, Duyệt buổi sáng, Chờ duyệt, Việc của tôi, Hỏi ONE; mục nào vai trò không thấy thì thay bằng Hiệu quả ONE, Doanh thu tháng. Chọn ở cuối menu, nhớ theo trình duyệt (cookie `one_menu`), mặc định tắt. Thanh luồng việc và đường dẫn trực tiếp vẫn đủ mọi trang.
- Ẩn theo loại hình bán hàng (ONE-166) giữ nguyên; ẩn theo gói đi cùng giới hạn theo gói.
- Quay lại: bấm "Hiện đủ menu"; hoặc revert.

## 155. Mở khách mới trong một buổi (ONE-231) — E2 (migration 130; không gọi model, không gửi gì ra ngoài)

Trang **Bắt đầu** (`/start`, admin xem, chủ làm): đưa dữ liệu vào rồi bật từng việc nhắc. Không cần lệnh máy chủ sau khi tổ chức đã được tạo ở trang quản trị nền tảng.

- **Nối phần mềm một lần:** `POST /org/start/shop` (owner) `{"kind": "kiotviet"|"sapo", "shop", "secret"}` tạo đủ các nguồn phần mềm đó cho, trong một giao dịch, và xếp lịch đọc ngay. Khóa niêm phong riêng cho từng nguồn như mọi nguồn khác. Đã có nguồn cùng loại dữ liệu thì 409 (hai nguồn là đơn bị tính hai lần).
- **Tải file đúng như phần mềm xuất ra:** `POST /org/start/file/{customers|products|orders|receivables|inventory}` (owner, body là file, tối đa 5 MB). API đọc riêng dòng tên cột trong tiến trình con có giới hạn (20 giây), so không dấu với danh sách tên thường gặp (`start_api.ALIASES`) và tạo nguồn `xlsx_upload` như ở Nguồn dữ liệu. Tên cột xuất hiện hai lần thì không đoán. Thiếu cột bắt buộc: 422 `Missing columns: …` (tên trường, không phải nội dung file). Trả `missing`: cột không bắt buộc nhưng thiếu thì việc nhắc không chạy được (mã khách của đơn, hạn trả của công nợ, điện thoại).
- Tải lại file cùng loại dùng lại nguồn cũ; cột chủ đã tự chỉ mà file mới vẫn có thì giữ (kể cả khi file bớt một cột khác), trường còn thiếu mà file mới có cột thì nhận thêm (trang báo thiếu Hạn trả, chủ thêm cột rồi tải lại). Trang hiện các cột ONE đã nhận. Tải khách hoặc sản phẩm sau thì file đơn, công nợ, tồn kho đã có được đọc lại để khớp. `sync_due()` trả nguồn sản phẩm, khách trước các nguồn khác.
- **Bật việc nhắc:** bảng `process_switches` (`collect`, `repurchase`, `review_ask`). **Không có dòng = tắt**: tổ chức mới không tự có Việc cho tới khi chủ bật. Migration bật sẵn cả ba cho mọi tổ chức đang có, nên không đổi gì với họ. Worker hỏi công tắc trước khi mở Việc; tắt chỉ dừng Việc mới, Việc đang mở vẫn tự đóng khi quá hạn như thường. `POST /org/start/processes` (owner) `{"key", "enabled"}`, có ghi audit `process.switch`.
- `GET /org/start` (admin+): nguồn từng loại với lần đọc gần nhất, và số Việc mỗi quy trình đang tắt sẽ mở ở lượt đầu (chạy thử trong savepoint rồi hoàn tác, không ghi gì).
- Bật không gửi gì cho khách: Việc mở ra vẫn theo các bước duyệt đang có.
- Quay lại: tắt từng công tắc. `alembic downgrade 129_message_wordings` từ chối khi có công tắc đang tắt (bản cũ sẽ tự chạy lại); tổ chức mới chưa bật gì thì sau khi hạ sẽ có Việc như trước.

## 156. Giới hạn theo gói (ONE-232) — E2 (migration 131; không gọi model, không đổi hóa đơn)

- **`plan_limits`**: mỗi tổ chức tối đa một dòng (`KHOIDAU`, `TANGTRUONG`, `DOANHNGHIEP`, cộng lượt chạy và nguồn mua thêm). Chỉ trang quản trị nền tảng ghi được (`platform_org_set_plan`), tổ chức chỉ đọc dòng của mình. **Không có dòng = không giới hạn**: mọi tổ chức đang có không đổi gì cho tới khi đặt gói.
- Mức từng gói nằm trong `plans.py`, khớp `docs/PRICING.md`.
- **Cách đếm:** agent đang bật; nguồn = một hệ thống đã nối (một gian hàng KiotViet cho 5 loại dữ liệu là một nguồn, mọi file tải lên gộp là một); người dùng đang hoạt động, kể cả chủ; lượt = một lần agent chạy có gọi model trong tháng dương lịch giờ Việt Nam, gọi nhiều lần trong một lần chạy vẫn là một, lượt đã hoàn chi phí thì không tính.
- **Chỉ chặn việc thêm:** thêm hoặc bật lại agent, người, nguồn quá mức trả 402 `Plan limit: agents|users|sources` và không ghi gì. Cái đang có vẫn chạy khi hạ gói. Hết lượt thì agent không gọi model nữa và không nhận việc mới (như hết ngân sách: lịch chạy bỏ qua kỳ đó, "AI làm Việc" trả việc cho người với lý do hết ngân sách), trang Sức khỏe hệ thống và Hôm nay báo chủ; lần chạy đang dở được chạy nốt.
- **API:** `GET /org/plan` (admin+) → `{"plan": null | {code, name, limits[{what, used, limit}]}}`; `GET /me` thêm `not_in_plan` (gói Khởi đầu không có lịch nội dung, kênh đăng, số liệu kênh, quảng cáo: web bỏ khỏi menu, quyền không đổi).
- **Tạo tổ chức theo gói:** chọn gói thì chỉ tạo agent của gói đó; để trống ngân sách thì lấy ngân sách của gói.
- Gói ở đây tách khỏi gói tính tiền trong Sổ cái ONE: đổi một bên phải tự đổi bên kia.
- Quay lại: chọn "Không giới hạn" cho từng tổ chức. `alembic downgrade 130_process_switches` từ chối khi còn tổ chức đang đặt gói.

## 157. Khôi phục tổ chức từ file sao lưu (ONE-233) — E2 (migration 132; không gọi model, không gửi gì)

File `.onebk` (ONE-176) thành một **tổ chức mới, đang tạm ngưng**. Tổ chức cũ, nếu còn, không đổi gì.

- **Khóa riêng không lên máy chủ** (ADR-0008 D8): trên máy tính của founder, `python backup.py unlock <file khóa> <file.onebk>` in một mã chỉ mở được đúng file đó. Trang quản trị nhận file, mã mở, mã tổ chức mới và mã 6 số mới. File tải lên nằm trong file tạm không tên, đóng là mất; tối đa 200 MB, 3 lần mỗi 24 giờ.
- **Mọi id đổi mới**, ở mọi chỗ id xuất hiện, kể cả trong JSON. Người dùng: tài khoản còn trên hệ thống (cùng id, hoặc cùng email) thì dùng lại; không còn thì tạo mới, **chưa có mật khẩu**.
- **Tắt sẵn khi vào**, để hai bản của một tổ chức không cùng nhắn một khách: quy trình tự động, "AI làm thay" của từng phòng và lịch agent tắt; quy tắc A+ dừng; khóa app thu hồi; kênh gửi gỡ; nguồn dữ liệu chờ nhập khóa mới; tin, thư, lượt đồng bộ, lượt agent đang chờ bị hủy; việc gửi chưa rõ kết quả giữ là chưa rõ và không gửi lại.
- **Sau khi bấm Mở lại:** kế hoạch tháng, tuần tự lập chạy lại như mọi tổ chức (chỉ trong ONE, không có công tắc theo tổ chức). SĐT, MST băm theo từng tổ chức nên khách cũ chỉ ghép được với khách hỏi mới sau khi nối lại nguồn và đồng bộ.
- **Sổ đồng ý:** người đã từ chối giữ nguyên (đối chiếu bằng mã băm). Người đang đồng ý thành lịch sử, chủ nhập lại danh sách mới gửi được: địa chỉ cũ niêm phong theo id cũ nên không mở được.
- **Không có trong file nên không khôi phục được:** mật khẩu, phiên đăng nhập, người nhận đơn sàn đã niêm phong.
- **Ghi trong một giao dịch**, lỗi ở đâu thì không còn gì. Khóa ngoại, CHECK, unique vẫn giữ; chỉ trigger chặn lúc thêm dòng (việc phải bắt đầu từ nháp…) tắt trong lúc ghi bảng đó, nên các bảng ấy khóa ghi tới khi xong; chờ khóa quá 10 giây thì từ chối. Cột hay bảng mà phiên bản này không còn thì bỏ và **ghi rõ số dòng bị bỏ** trên trang.
- Hàm `platform_restore_begin/user/rows` chỉ role `one_platform` gọi được, và chỉ trong đúng giao dịch đã bắt đầu khôi phục, cho đúng tổ chức mới. Hai nhật ký đều ghi.

## 158. Thư báo thao tác phá hủy (ONE-234) — E2 (migration 133; chỉ gửi cho founder)

- Worker gửi một thư nội dung cố định tới `ONE_FOUNDER_EMAIL` khi trang quản trị nền tảng có: tạm ngưng, làm sạch, xóa, xóa hẳn, khôi phục từ file, đặt lại mật khẩu chủ. Trống = không gửi. Cần `SMTP_*`; không phụ thuộc `OUTBOUND_EMAIL_ENABLED` (công tắc đó là thư cho khách).
- Địa chỉ lấy từ môi trường, không từ cơ sở dữ liệu: ai vào được trang quản trị cũng không đổi được nơi nhận.
- `platform_notices`: mỗi sự kiện báo một lần; gửi lỗi thì thử lại sau 10 phút, tối đa 6 lần, rồi ghi lỗi vào log worker. Kết quả không rõ cũng thử lại, nên có thể nhận hai thư giống nhau. Sự kiện quá 3 ngày, hoặc trước migration này, không báo.
- `one_app` chỉ gọi được hai hàm `platform_notice_next/sent`, không đọc bảng nền tảng nào. Nếu role này bị chiếm, kẻ đó đánh dấu "đã báo" được; nhật ký nền tảng vẫn còn nguyên.

## 159. Video trong lịch không dồn vào vài sản phẩm (ONE-236) — E2 (không migration; ONE không gửi ra ngoài, không gọi model)

Founder 26/12/2026: lịch video tháng 1 lặp một sản phẩm 4–5 lần, có hai video cách nhau 2 ngày, ý chính giống hệt nhau. Nguyên nhân: danh sách chỉ lấy 10 mã bán chạy, một sản phẩm bán dưới nhiều tên chiếm nhiều chỗ, chia lần lượt không nhìn ngày và tháng trước; video chỉ có một mẫu ý chính.

- **Nguồn chủ đề** (mọi kênh, Giao bù): đọc 60 mã bán chạy 90 ngày, gộp mã cùng sản phẩm, giữ 20. Cùng sản phẩm = cùng chữ đầu và chung một mã model ("Mực nạp chai 12A 140g" và "Mực nạp 12A / 303"; "Trống drum 12A" là sản phẩm khác); tên không có mã thì phải giống mọi chữ. Dung tích, khối lượng, số tờ, khổ giấy không tính là mã; mã từ 4 số chỉ so phần số ("TN2385", "TN-2385"; "6030w", "6030"), mã ngắn hơn so cả đuôi ("107w" khác "135w").
- **Chọn video** (`content_plan.pick_video`; lập lịch tay, tự lập ngày 25, tăng số bài, Giao bù): sản phẩm không có video nào trong vòng 14 ngày trước và sau, ít làm nhất trong 3 tháng trước, rồi tới bán chạy hơn. Không đủ sản phẩm thì lấy sản phẩm cách xa nhất. Giao bù giữ thứ tự chủ đề xem nhiều trước, vẫn cách 14 ngày.
- **Góc nội dung**: sản phẩm có 6 góc (giới thiệu, cách chọn đúng, hướng dẫn dùng, lỗi hay gặp, hỏi đáp, hậu trường), từ khóa 3 góc; mỗi video lấy góc chưa dùng cho sản phẩm đó, hết góc thì lấy góc lâu nhất chưa dùng. Vẫn là mẫu câu, không giá, không số liệu.
- `POST /org/content-plan/videos/refresh` (admin+) `{"month"}` → `{"month", "replaced", "items"}`: từ ngày mai, video quá gần video cùng sản phẩm hoặc trùng chủ đề được chuyển "bỏ qua" và một mục mới (mã chiến dịch mới) vào đúng ngày đó, chỉ khi mục mới tốt hơn. App đã nhận mục cũ đọc thấy `skipped` rồi bỏ, nhận mục mới như mọi mục. Giữ nguyên: video đã đăng, video người đã lưu sửa. Bấm lại không đổi thêm; ONE không đọc được sản phẩm nào thì không thay gì. Audit `content_plan.video_refresh {month, replaced}`.
- Lịch đã lập không tự đổi; chủ bấm "Thay video trùng sản phẩm" ở Lịch nội dung. Bài web và Facebook vẫn chia lần lượt như cũ.
- Quay lại: revert PR; mục đã thay vẫn dùng được.

## 160. Lịch nội dung: ô tình trạng, danh sách gọn, lịch tháng (ONE-238) — chỉ web (không đổi API, không migration)

Founder 27/12/2026: "thiết kế lại trang lịch nội dung để dễ quản lý". Bảng cũ mở sẵn form sửa ở mọi dòng, không lọc được, không thấy mục trễ.

- Địa chỉ `/content-plan?month=&xem=&kenh=&kieu=&muc=`; giá trị lạ bị bỏ qua. `xem`: `can-xu-ly`, `sap-dang`, `da-dang`, `bo-qua`, `tat-ca`; `kenh`: khóa kênh; `kieu=lich`: lịch tháng (không hiện mục bỏ qua); `muc`: mục vừa lưu hoặc vừa bấm từ lịch tháng.
- **Cần để ý** = chưa đăng và đã qua ngày (giờ Việt Nam), hoặc lỗi đăng, cần đối soát, bị từ chối, hết hạn duyệt, chờ chủ duyệt. Web tự tính từ `state` và `planned_on`; không lưu gì mới.
- **Bỏ qua** xét theo `status` (bài chưa đăng), không theo `state`: bài đã soạn có `state` theo phiếu duyệt. Bỏ qua không hủy phiếu duyệt; dòng đó vẫn có link tới phiếu.
- Form sửa gấp trong "Chi tiết, sửa" và không gửi `status`; nút "Bỏ qua" / "Khôi phục" chỉ gửi `status`. Bài đã đăng không còn form sửa; mục bỏ qua phải khôi phục trước khi sửa.
- Quay lại: revert PR.

## 161. Cổng duyệt: kế hoạch ONE tự lập chỉ sang app khi chủ duyệt (ONE-239, ADR-0010 luật 3) — E2 (migration 134; ONE không gửi ra ngoài, không gọi model)

Founder 29/12/2026: ONE phân tích và đưa kế hoạch hành động, "tôi xem và nhấn duyệt sau đó mới triển khai cho 2 app". Trước đây kế hoạch tháng và giao bù ghi thẳng vào lịch, app nhận trước khi chủ xem.

- **`action_plans`**: mỗi kế hoạch ONE tự lập có việc cho app là một dòng (`month`, `topup`; một dòng mỗi kỳ), trạng thái `pending` → `approved` | `rejected` | `expired`, hoặc `empty` khi không có gì cho app. Trả lời một lần (trigger chặn đổi lại), không xóa.
- **Mục nội dung** của kế hoạch có `status = 'proposed'` và `action_plan_id`. Mọi chỗ đọc `planned` tự bỏ qua mục này: app không thấy (`GET /ext/v1/content-plan`), không nhận được dù biết id (404), không thành "Bài trễ", ONE không soạn bài từ mục đó. Duyệt thì thành `planned`; bỏ thì `skipped`.
- **Chỉ tiêu từng người** do kế hoạch tháng chia mang `staff_targets.action_plan_id`; `GET /ext/v1/staff-targets` chỉ trả khi kế hoạch được duyệt kèm chỉ tiêu, trang của nhân viên cũng vậy. Tháng đã có người bấm Chia chỉ tiêu thì kế hoạch không chia lại. Chỉ tiêu phòng ban là số nội bộ của ONE, không cần duyệt.
- **Hạn trả lời**: kế hoạch tháng hết ngày 7 của tháng đó; giao bù hết thứ Ba tuần sau (trước kỳ giao bù kế tiếp, không quá cuối tháng). Quá hạn: worker bỏ cả bản, đóng Việc, ghi audit `action_plan.expire`. Tháng đó chủ vẫn lập lịch tay được; ONE không đề xuất lại cùng kỳ.
- `GET /org/action-plans` (admin+): bản đang chờ với từng dòng, và 10 bản đã trả lời gần nhất. `POST /org/action-plans/{id}/decide` (owner) `{"decision": "approve"|"reject", "items": [id], "targets": bool}`: duyệt thì chỉ dòng gửi lên và chưa qua ngày được giao, còn lại bỏ; không còn dòng nào thì 422 `nothing`; đã trả lời hoặc quá hạn thì 409. Audit `action_plan.approve|reject {kind, period, items, items_dropped, targets}`.
- Sửa chữ, đổi ngày, bỏ, khôi phục từng mục ở Lịch nội dung vẫn được khi đang chờ; khôi phục không vượt cổng (mục trở lại `proposed`; kế hoạch đã bỏ thì 409; mục chủ không chọn trong kế hoạch đã duyệt thì chỉ chủ khôi phục được, vai khác 403).
- Việc "Duyệt kế hoạch tháng", "Giao bù": bấm "Báo xong" không phải là duyệt, API từ chối khi kế hoạch còn chờ. Trả lời kế hoạch thì Việc tự đóng.
- Web: trang **Kế hoạch chờ duyệt** (`/action-plans`), Duyệt buổi sáng và bản tin sáng đếm số bản đang chờ.
- **Người làm thì không qua cổng**: lập lịch tay, đổi số bài, thay video trùng, đặt hoặc chia chỉ tiêu. Dữ liệu trước migration này không thuộc kế hoạch nào và giữ nguyên (đã giao rồi).
- **ZNS hỏi thăm sau sửa** (§112, ONE-164): worker thôi mở lượt mới vì app bán hàng tự chọn khách; lượt đã giao vẫn nhận kết quả hoặc tự hết hạn.
- Câu trả lời đánh giá Google app trả về `already_replied`: trang hiện "Đánh giá đã có câu trả lời khác trên Google, app không ghi đè".
- Quay lại: revert PR. `alembic downgrade 133_platform_notices` từ chối khi đã có dòng `action_plans` (bản cũ sẽ đưa cả mục chưa duyệt cho app).

## 162. Hai chiều với app: lý do app bỏ việc, lịch app tự xếp, nhắc có kế hoạch chờ duyệt (ONE-240, ADR-0010 đợt 3) — E2 (migration 135; ONE không gửi ra ngoài, không gọi model)

- **App không gửi tin ONE**: `POST /ext/v1/outbox/{id}/result` nhận `{"result": "skipped", "reason": "app_sent"|"app_off"|"over_cap", "app_ref"?}`. `reason` bắt buộc khi và chỉ khi `skipped`. Tin đóng (`app_outbox.status = 'skipped'`, `skip_reason`), nháp quay về chủ, Việc ghi lý do; không tính là gửi lỗi nên không ngắt mạch quy tắc tự quyền.
- **Lấy tin theo chỗ trống**: `POST /ext/v1/outbox/take` nhận thêm `{"limit": 0..1000}` (số tin app còn nhận hôm nay); mỗi lần vẫn tối đa 20. Không gửi body thì như cũ.
- **App bỏ mục nội dung**: `POST /ext/v1/content-plan/{id}/skip` nhận thêm `"reason": "app_taken"|"over_cap"|"app_user"` (app cũ không gửi). Lưu ở `content_plan_items.skip_reason`, xóa khi khôi phục; hiện ở Lịch nội dung và trong "Đã trả lời gần đây" của trang Kế hoạch chờ duyệt (`recent[].app_dropped {lý do: số mục}`).
- **Lịch app tự xếp**: `POST /ext/v1/schedule` (quyền `content.read`) `{"from": ngày, "days": 1..31, "items": [{"day", "channel", "topic"}], "off": [kênh]}`, kênh `wordpress|facebook_page|zalo_oa|google_business|video`, `off` thêm `campaign`; tối đa 300 mục, chủ đề 200 ký tự, `from` lệch hôm nay không quá 1 ngày. Mỗi lần thay cả bản cũ (`app_schedules`, một dòng mỗi app). Quá 2 ngày không gửi lại thì ONE coi như không có.
- **ONE dùng lịch đó**: kế hoạch tháng và giao bù không đề xuất bài vào ngày app đã có bài cùng kênh, không đề xuất kênh app tắt nhận; giao bù xếp chủ đề app sắp đăng xuống cuối. Lịch app đổi sau khi ONE lập kế hoạch: `pending[].items[].clash` = `busy`|`off`, trang duyệt hiện lý do và để sẵn không chọn; chủ vẫn chọn lại được.
- **ONE đọc nhật ký tin của app** (`sent_messages`, §110): app đã gửi khách tin chăm sóc (`debt_reminder`, `zns_debt`, `repurchase`, `zns_followup`) trong 7 ngày thì ONE chưa mở Việc mời mua lại và chưa soạn tin cho khách đó; hạn của bước lùi một lần tới hết 7 ngày, Việc ghi lý do. Tin xác nhận đơn và báo sửa xong không tính. Khách ghép theo mã trong nguồn dữ liệu gắn với app.
- **Nhắc có kế hoạch chờ duyệt**: `GET /ext/v1/plan-alert` (quyền `reports.read`, chỉ đọc) → `{"plans": [{"key", "text"}]}`; `key` là `plan:<id>`, ngày hết hạn là `plan:<id>:last`. App nhắn giám đốc mỗi `key` một lần. Chỉ có số mục và hạn, không có nội dung.
- App cũ với ONE mới, và ONE cũ với app mới, đều chạy: phần mới bỏ qua được ở cả hai phía.
- Quay lại: revert PR, `alembic downgrade 134_action_plans` (tin `skipped` thành `failed`, mất lý do bỏ và lịch app; app gửi lại lịch ở lượt đồng bộ sau).

## 163. Khách gửi form web do app bán hàng tự trả lời (ONE-242, ADR-0010) — E2 (không migration; ONE không gửi ra ngoài, không gọi model)

Founder 30/12/2026: hai app chạy độc lập, ONE tắt vẫn đủ chức năng. App bán hàng tự đọc cùng nguồn form web (§89) và tự giao người trả lời, nên ONE không giao thêm một Việc nữa cho cùng khách.

- `POST /ext/v1/inquiries` nhận item `source: "website"` với `id` là mã của nguồn form web (`q-…`, `o-…`). Item này **không bao giờ tạo** khách hỏi; chỉ gắn với khách hỏi ONE đã đọc từ web (`ext_ref = web:<id>`) trong `app_inquiries`. `replied_at` chuyển khách hỏi sang `replied` như §96. ONE chưa đọc tới thì vẫn tính `skipped.source`, app gửi lại lượt sau.
- Trả thêm `website: [mã ONE đã có]` khi lượt gửi có item web. Mục web không tính vào trần 30 khách hỏi/giờ/app. ONE bản cũ không có trường này, app bản cũ không gửi item web: cả hai chiều vẫn chạy.
- **Không mở Việc trùng**: khi một app còn nối đã nhận ít nhất một form web trong 30 ngày, form web mới vẫn thành khách hỏi (KPI, nguồn khách đủ) nhưng không mở Việc 5 phút.
- **Lưới an toàn**: khách hỏi web còn `new`, chưa app nào nhận sau 10 phút kể từ lúc ONE ghi, thì lượt đọc sau (mỗi 60 giây) mở Việc như trước, kể cả khi nguồn web đang lỗi. App tắt, tắt mục Nối website, hoặc bị ngắt kết nối đều rơi vào trường hợp này.
- Quay lại: revert PR; dữ liệu không đổi dạng.

## 164. Công tắc theo từng tổ chức cho các quy trình tự mở Việc từ dữ liệu và kế hoạch (ONE-243) — E2 (migration 136; không gọi model, không gửi gì ra ngoài)

Founder 30/12/2026: tạm ngừng tính năng mới, tối ưu cái đã có; ONE vẫn là công ty độc lập, phục vụ được khách không có app nào. Số thật 30 ngày của tổ chức đầu tiên: kế hoạch ngày mở 95 Việc, chưa Việc nào xong, 85 Việc đã leo lên chủ, và không có cách tắt riêng cho một tổ chức. Chạy thử một tổ chức mới không có app: ngoài ba quy trình chủ bật, ONE tự mở thêm Việc gọi lại khách cũ, nhập hàng và kế hoạch tháng.

- `process_switches` nhận thêm năm khóa: `sales_push` (Việc gọi lại khách lâu không mua và chào khách lớn, §85), `restock` (§150), `repair` (Việc gọi khách sắp hết bảo hành, §151), `auto_plan` (kế hoạch tháng, tuần và giao bù ONE tự lập, §118–§119), `day_plan` (kế hoạch ngày, CEO tự chia Việc, §124).
- Luật như §155: **không có dòng = tắt**. Migration 136 bật sẵn cả năm cho mọi tổ chức đang có nên không đổi gì với họ; tổ chức tạo sau đó không tự có Việc hay kế hoạch nào cho tới khi chủ bật. Tắt chỉ dừng Việc và kế hoạch mới; Việc đang mở giữ nguyên (kế hoạch ngày cũ: chủ hủy từng yêu cầu ở Yêu cầu giao phòng ban, Việc của nó hủy theo).
- Phần tự đóng vẫn chạy khi tắt, như `repurchase` ở §155: `sales_push.close_idle` đóng Việc gọi lại khách cũ và chào khách lớn đã chờ chủ quá hạn không ai xử lý (§130); `daily_plan.close_finished` đóng kế hoạch ngày đã qua mà Việc đã xong hết hoặc không có Việc nào (§124).
- Worker hỏi công tắc của tổ chức trước mỗi lượt: `sales_push.open_due`, `restock_p7.open_due`, `repair_p4.open_due` (trong cùng giao dịch); `month_plan.run`, `run_week`, `run_topup` hỏi `auto_plan`; `daily_plan.run_evening`, `apply` hỏi `day_plan`. Không đọc được công tắc thì lượt đó tính là lỗi của bước, không chạy. Hai việc dọn dẹp chạy cho mọi tổ chức như cũ: kế hoạch quá hạn duyệt hết hiệu lực (§161), Việc cho bài đăng trễ (§123).
- Các biến máy chủ `*_ENABLED` vẫn là cầu dao cho cả máy chủ; công tắc này là của từng tổ chức.
- `POST /org/start/processes` (owner) nhận thêm năm khóa, audit `process.switch` như cũ. `GET /org/start` trả cả tám quy trình; `would_open` là số Việc lượt đầu sẽ mở (chạy thử rồi hoàn tác) với sáu quy trình mở Việc từ dữ liệu, và `null` với `auto_plan`, `day_plan` (gọi agent, theo giờ, không chạy thử được).
- Trang **Bắt đầu** hiện cả tám công tắc. `GET /org/action-plans` trả thêm `auto_plan` (bool); khi tắt, trang Kế hoạch chờ duyệt nói rõ ONE đang không tự lập kế hoạch thay vì hẹn ngày 25.
- **Chưa có công tắc theo tổ chức** (ngoại lệ, có chủ ý trong ticket này): Việc gọi/ghé doanh nghiệp (`prospects`, §80) chỉ mở từ danh sách chủ tự dán vào; nhận xét kết quả chiến dịch (`brief_review`, §116) và Việc bài đăng trễ (`plan_daily.run_late`, §123) chỉ chạy khi đã có chiến dịch hoặc lịch nội dung được giao; Việc từ dữ liệu đi vào (khách hỏi, việc app gửi) không tự sinh. Các phần này vẫn theo biến máy chủ.
- Quay lại: bật lại công tắc. `alembic downgrade 135_app_two_way` từ chối khi có công tắc mới đang tắt (bản cũ sẽ tự chạy lại); tổ chức tạo sau migration chưa bật gì thì sau khi hạ sẽ có Việc như trước.

## 165. Bước chạy nền lỗi thì ghi được nguyên nhân (ONE-244) — E2 (migration 137, một cột chẩn đoán; không gọi model, không gửi gì ra ngoài)

Founder 30/12/2026: tạm ngừng tính năng mới, tối ưu cái đã có. Vòng chạy nền có 47 chỗ bắt lỗi, mỗi chỗ chỉ ghi tên bước (§144). Sáng 30/12 trang Sức khỏe báo "tin ZNS theo dõi" lỗi mỗi giờ nhưng không nói vì sao; phải đọc lại code mới tìm ra (ONE-241).

- **Nguyên nhân** = loại lỗi + chỗ lỗi sâu nhất **trong mã của ONE** (tệp, dòng, hàm), ví dụ `TypeError review_asks.py:151 expire_followups`; lỗi database thêm mã SQLSTATE (`IntegrityError 23514 cases.py:120 open_case`). Tối đa 120 ký tự, chỉ gồm `A-Z a-z 0-9 _ . : < > ? -` và dấu cách.
- **Không bao giờ ghi nội dung thông báo lỗi**: nó có thể chứa tên khách, số điện thoại, câu SQL và tham số. Luật của §144 (không có tên khách hay nội dung lỗi) giữ nguyên.
- Cách lấy: `system_health.Recorder` nhận bản ghi lỗi của worker ngay trong khối `except`, nên lỗi đang xử lý chính là nguyên nhân (`system_health.cause`). Không sửa 47 chỗ bắt lỗi, không đổi cách đếm. Bản ghi lỗi không nằm trong `except` thì không có nguyên nhân, vẫn được đếm.
- Ghi ở hai nơi: log (`one.health`, mức WARNING: `cause of '<bước>': <nguyên nhân>`; không tính là một lần lỗi nữa) và `service_health.last_cause` cùng lúc với số lần lỗi. Lần lỗi sau không rõ nguyên nhân thì giữ nguyên nhân đã ghi. Nhịp không ghi được thì giữ cả số lần và nguyên nhân cho nhịp sau.
- `GET /org/health`: mỗi dòng `steps` thêm `cause` (chuỗi hoặc `null`). Trang **Sức khỏe hệ thống** thêm cột "Mã lỗi cho kỹ thuật"; web chỉ hiện chuỗi đúng dạng trên. Ai đọc được dòng nào theo RLS của §144.
- Quyền: `one_app` được `UPDATE (last_cause)`; CHECK của cột chặn mọi chuỗi sai dạng.
- Kèm theo (Low của review #502, §164): khi "Kế hoạch ngày" đang tắt, `daily_plan.close_finished` chỉ đóng kế hoạch của **ngày đã qua**; kế hoạch của hôm nay để yên cho chủ tự chia.
- Quay lại: `alembic downgrade 136_more_process_switches` bỏ cột (chỉ là dữ liệu chẩn đoán, worker ghi lại ở lần lỗi sau).

## 166. Trang Bắt đầu báo Việc chưa ai nhận (ONE-245) — E2 (không migration, chỉ đọc)

Founder 30/12/2026: ONE phục vụ được khách không có app nào; tạm ngừng tính năng mới, tối ưu cái đã có. Chạy thử một tổ chức mới chỉ có chủ: 27 trên 33 Việc ONE mở ra không ai nhận, vì tự giao chỉ chọn người có hồ sơ nhân viên đúng phòng (§84) và "AI làm thay" (§98) chưa bật; trang Bắt đầu không nói gì về việc này.

- `GET /org/start` trả thêm `unassigned`: Việc đang mở chưa có người nhận, theo phòng (`[{department, department_name, count}]`, cùng số với trang Nhân viên).
- Trang **Bắt đầu**, bước 3: khi còn Việc chưa ai nhận thì nêu số theo phòng và hai lối đi đã có sẵn: làm một mình thì bật **AI làm thay** cho phòng đó; có nhân viên thì thêm người vào đúng phòng rồi bấm **Giao tự động theo phòng**. Không tự giao, không đổi luật giao Việc.
- ONE-247 (Low của review #506): mỗi dòng `unassigned` thêm `ai`: `off` (phòng giao AI được, chưa bật), `on` (đã bật: Việc còn lại đang chờ khách hoặc chờ tới lượt cuộc gọi của chủ, §98–§99), `none` (phòng không giao Việc cho AI được, cần người). Trang chỉ khuyên bật AI cho phòng `off`; quản lý (admin) không có quyền vào AI làm thay và thêm nhân viên nên thấy lời "nhờ chủ" thay cho link.
- Kèm theo (Low của review #504, §165): dòng log `one.health` nêu cả tổ chức mà lượt chạy lỗi (`cause of '<bước>' for organization <id>: …`); thêm test cho việc cắt 120 ký tự và giữ nguyên nhân khi nhịp không ghi được.
- Quay lại: revert PR.

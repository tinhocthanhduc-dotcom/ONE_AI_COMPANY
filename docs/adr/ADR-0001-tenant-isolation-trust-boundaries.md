# ADR-0001 — Cách ly tenant và ranh giới tin cậy

- Trạng thái: Đề xuất (chờ Founder duyệt khi merge ONE-001)
- Ngày: 06/12/2026 · Ticket: ONE-001 (#4)
- Liên quan: `docs/ARCHITECTURE.md`, `docs/GOVERNANCE.md`, `docs/security/THREAT-MODEL.md`, `docs/DATA-CONTRACT.md`

## Bối cảnh
ONE phục vụ nhiều tổ chức (Thành Đức là khách hàng thử nghiệm đầu tiên, sau đó khách hàng bên ngoài) và chạy Agent AI có thể đọc dữ liệu, gọi model và đề xuất hành động. Rủi ro lớn nhất ở giai đoạn đầu là: (1) dữ liệu tổ chức này lọt sang tổ chức khác, (2) Agent làm việc vượt quyền hoặc vượt ngân sách, (3) mã do AI viết hoặc nội dung đầu vào (prompt injection) leo thang thành quyền ghi production. Cần chốt mô hình trước khi viết schema (ONE-002) và auth (ONE-003).

## Quyết định

### D1. Một database PostgreSQL dùng chung, cách ly theo `organization_id`, có hai lớp chặn
1. **Lớp ứng dụng:** mọi truy vấn nghiệp vụ đi qua repository nhận `TenantContext` (organization_id lấy từ phiên đã xác thực, không bao giờ từ body/query do client gửi). Không có hàm truy vấn nghiệp vụ nào không nhận context.
2. **Lớp database:** bật Row-Level Security (RLS) trên mọi bảng có `organization_id`. Ứng dụng đặt `SET LOCAL app.organization_id` trong mỗi transaction; policy so sánh cột với setting đó. Ứng dụng kết nối bằng role không sở hữu bảng (không phải superuser, không `BYPASSRLS`).
3. Khóa ngoại giữa bảng nghiệp vụ dùng khóa ghép `(organization_id, id)` để không thể tham chiếu chéo tenant ngay cả khi lớp ứng dụng có lỗi.

### D2. Deny-by-default
Không có role, membership hoặc policy phù hợp thì từ chối. Thiếu `app.organization_id` thì RLS trả về 0 dòng và chặn ghi. Endpoint mới mặc định yêu cầu xác thực.

### D3. Hai mặt phẳng điều khiển tách biệt
- **Dev Control** (GitHub, runner Codex/Claude): xây hệ thống. Có quyền ghi mã nguồn qua PR, không có credentials production, không đọc dữ liệu khách hàng.
- **Business Control** (ONE OS): chạy Agent kinh doanh. Có quyền dữ liệu theo tenant, không có quyền ghi mã nguồn, không có GitHub token, không có Docker socket.
- Không chia sẻ secret, mạng quản trị hoặc tài khoản dịch vụ giữa hai mặt phẳng.

### D4. Agent là chủ thể (principal) có quyền hạn hẹp hơn người giao việc
Mỗi lần chạy Agent nhận một **capability** gồm: tenant, task, danh sách tool được phép, hạn mức chi phí đã reserve, hạn thời gian. Quyền hiệu lực = giao của quyền người giao việc, quyền vai trò Agent và capability. Agent không tự cấp quyền, không tự duyệt approval của chính mình.

### D5. Nội dung từ model và từ bên ngoài là dữ liệu không tin cậy
Output model, email, trang web, file tải lên không được hiểu là lệnh. Hành động có hiệu ứng ngoài hệ thống (gửi tin, chi tiền, đổi quyền, deploy) chỉ chạy qua policy check + approval của người, không chạy trực tiếp từ output model.

### D6. Audit append-only ở quyền ứng dụng
`audit_events` chỉ được INSERT bởi role ứng dụng (REVOKE UPDATE/DELETE). Sửa sai bằng sự kiện bù, không sửa dòng cũ.

## Phương án đã cân nhắc
| Phương án | Lý do không chọn bây giờ |
|---|---|
| Database riêng mỗi tenant | Chi phí vận hành, migration và backup nhân theo số tenant; quá nặng cho 1 người vận hành. Xem lại khi có khách hàng yêu cầu cách ly vật lý hoặc hợp đồng bắt buộc. |
| Schema riêng mỗi tenant | Migration phức tạp, dễ lệch schema; lợi ích cách ly không hơn RLS đáng kể ở quy mô hiện tại. |
| Chỉ lọc ở ứng dụng, không RLS | Một lỗi quên `WHERE organization_id` là lộ dữ liệu; không đạt yêu cầu "enforce tại API + database" trong ARCHITECTURE.md. |

## Hệ quả
- ONE-002 phải: tạo role ứng dụng không sở hữu bảng, bật RLS + `FORCE ROW LEVEL SECURITY`, khóa ghép, test hai tenant.
- Migration chạy bằng role owner riêng, không dùng role đó trong runtime.
- Truy vấn tổng hợp liên tenant (báo cáo vận hành của Founder) phải đi qua đường riêng, có audit, không dùng trong luồng Agent.
- Chi phí: mỗi transaction thêm một `SET LOCAL`; chấp nhận được.

## Điều kiện xem lại
- Có khách hàng yêu cầu cách ly vật lý/vùng dữ liệu.
- Số tenant hoặc tải làm RLS thành nút thắt đo được.
- Trước khi lên Level 3 (Sprint 8 security audit).

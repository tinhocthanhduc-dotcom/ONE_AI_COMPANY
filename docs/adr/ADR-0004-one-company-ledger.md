# ADR-0004 — Sổ cái của chính ONE

- Trạng thái: Đề xuất (có hiệu lực khi PR ONE-038 PR2 được review PASS và merge)
- Ngày: 08/12/2026 · Ticket: ONE-038 (#90)
- Liên quan: ADR-0001 (cách ly tenant, truy vấn liên tenant), `docs/DATA-CONTRACT.md` §38, `apps/api/cost_report.py`

## Bối cảnh
ONE là một công ty tự vận hành: bán dịch vụ cho các tổ chức khách (Thành Đức là khách đầu tiên), trả tiền model AI và máy chủ, chủ góp vốn. Đến ONE-037, hệ thống chỉ có số liệu của **khách** (biz_*) và chi phí AI **theo từng tổ chức**; chưa có sổ của **chính ONE**: gói dịch vụ, hóa đơn, thu tiền, chi phí, lãi lỗ, vốn. Agent Finance/Auditor vì vậy không thể theo dõi ONE.

## Quyết định

### D1. Công ty ONE là một tổ chức bình thường, chỉ định bằng cấu hình triển khai
- Biến môi trường `ONE_HOUSE_ORG_ID` (UUID) chỉ ra tổ chức của ONE. Không có API đặt hay đổi giá trị này; chỉ người quản trị triển khai (Founder) đổi được.
- API sổ cái `/org/ledger/*` chỉ trả lời khi phiên đang ở đúng tổ chức đó; tổ chức khác, hoặc khi biến chưa đặt, nhận **404** (không lộ tính năng).
- Bảng sổ cái có `organization_id` + RLS + khóa ghép như mọi bảng nghiệp vụ (ADR-0001 D1). Không thêm role hay quyền mới.

### D2. Sổ đơn, chứng từ bất biến, tiền là số nguyên VND
- Bảng: `ledger_plans` (gói dịch vụ, giá tháng), `ledger_customers` (khách của ONE, có thể liên kết `client_org_id` tới một tổ chức trên nền tảng), `ledger_subscriptions` (khách dùng gói từ tháng nào), `ledger_invoices` (hóa đơn), `ledger_payments` (thu tiền), `ledger_expenses` (chi phí: `ai`, `server`, `other`), `ledger_capital` (chủ góp/rút vốn).
- Không sửa số tiền, không xóa: role ứng dụng chỉ được `INSERT` và `UPDATE` vài cột trạng thái (GRANT theo cột); trigger chặn `DELETE`/`TRUNCATE` và chặn chuyển trạng thái sai. Ghi sai thì **hủy (void) có lý do** rồi ghi lại; dòng hủy vẫn nằm trong sổ.
- Hóa đơn: `draft` → `issued` (chủ xác nhận đã phát hành) → có thể `void` khi chưa có khoản thu nào còn hiệu lực. Số hóa đơn `ONE-YYYY-NNNN` tăng dần trong năm, cấp khi tạo.
- Thu tiền chỉ ghi vào hóa đơn `issued`; tổng thu còn hiệu lực không vượt số tiền hóa đơn (trigger khóa dòng hóa đơn khi kiểm, chặn cả khi hai yêu cầu chạy song song).
- Từ gói dịch vụ, chủ bấm "tạo hóa đơn nháp tháng M": mỗi đăng ký còn hiệu lực tạo tối đa một hóa đơn không hủy cho tháng đó (unique một phần).

### D3. Số liệu do code tính, không do model
Lãi lỗ theo kỳ (doanh thu = hóa đơn đã phát hành có ngày phát hành trong kỳ; chi phí theo ngày chi; lãi = doanh thu − chi phí), tiền đã thu, công nợ và quá hạn tại cuối kỳ, MRR (tổng giá các đăng ký còn hiệu lực), vốn góp/rút, tiền mặt sổ sách (vốn ròng + đã thu − đã chi), lợi nhuận giữ lại và vốn chủ sở hữu, biên đóng góp theo khách (doanh thu − chi phí AI của tổ chức khách). Dòng `void` không được tính.

### D4. Chi phí AI: nhập theo tháng đã đóng, qua đường liên tenant riêng có audit
- Chủ ONE bấm "nhập chi phí AI tháng M" (M đã kết thúc theo giờ VN). Code mở **giao dịch riêng cho từng tổ chức nguồn** (mỗi khách đã liên kết `client_org_id` và chính tổ chức ONE), gọi `cost_report.build_report` (chỉ đọc) để lấy **một con số**: tổng chi phí thực trong tháng. Ở tổ chức nguồn ghi audit `ledger.ai_cost_read` (actor `system`, kèm tổ chức ONE và tháng) trong cùng giao dịch, nên khách thấy được ONE đã đọc gì.
- Ở tổ chức ONE ghi một dòng `ledger_expenses` (`category = ai`, `source = cost_report`, tổ chức nguồn, tháng), kể cả khi bằng 0 để biết tháng đó đã nhập. Unique một phần chặn nhập trùng; muốn nhập lại thì hủy dòng cũ.
- Đây là "truy vấn tổng hợp liên tenant" mà ADR-0001 yêu cầu đi đường riêng: chỉ owner của tổ chức ONE gọi, có audit hai phía, không có trong luồng agent, chỉ lấy tổng (không chi tiết task/agent).
- Rủi ro chấp nhận: owner tổ chức ONE (Founder, người vận hành nền tảng và trả hóa đơn AI) có thể liên kết một tổ chức bất kỳ và đọc tổng chi phí AI của nó; mỗi lần đọc để lại audit ở tổ chức đó.

### D5. Quyền và giới hạn hành động
- Xem sổ: `admin` trở lên của tổ chức ONE. Ghi sổ (gói, khách, hóa đơn, thu, chi, vốn, nhập chi phí AI): `owner`.
- Sổ cái **chỉ ghi nhận**: không gửi hóa đơn, không thu hay chi tiền thật, không tạo approval hay outbound. Gửi hóa đơn cho khách sau này đi qua approvals + outbound (chủ duyệt).

### D6. Agent Finance và Auditor theo dõi ONE (PR3)
Khi chạy ở tổ chức ONE, Finance thêm facts `ledger.*` (chỉ số, không tên khách); Auditor thêm cờ: hóa đơn quá hạn, tiền mặt sổ sách âm, tháng trước chưa nhập chi phí AI. Ở tổ chức khác không có facts này.

## Phương án đã cân nhắc
| Phương án | Lý do không chọn bây giờ |
|---|---|
| Sổ kép (bút toán Nợ/Có, hệ thống tài khoản) | Đúng chuẩn kế toán nhưng nặng cho một người vận hành; sổ đơn + chứng từ bất biến đủ để tính lãi lỗ, công nợ, tiền, vốn. Xem lại khi cần báo cáo thuế/kiểm toán. |
| Bảng sổ cái cấp nền tảng không có `organization_id` | Phải thêm role/quyền đặc biệt ngoài RLS; trái ADR-0001 D1. |
| Đánh dấu tổ chức ONE bằng cột trong `organizations` đặt qua API | Một lỗi quyền có thể biến tổ chức bất kỳ thành "ONE" và đọc chi phí của tổ chức khác; cấu hình triển khai an toàn hơn. |
| Đọc chi phí AI trực tiếp liên tenant mỗi lần xem báo cáo | Truy vấn liên tenant chạy thường xuyên, khó audit; nhập theo tháng đã đóng cho số ổn định và một dấu vết rõ. |

## Hệ quả
- Migration `022_one_ledger`: 7 bảng, RLS, GRANT theo cột, trigger trạng thái; downgrade từ chối khi sổ đã có dữ liệu.
- Triển khai phải đặt `ONE_HOUSE_ORG_ID` cho API; chưa đặt thì sổ cái tắt.
- Dữ liệu sổ của ONE là dữ liệu tài chính mức C (DATA-CONTRACT): chỉ admin+ của tổ chức ONE thấy; agent chỉ nhận số.

## Điều kiện xem lại
- Có kế toán/thuế yêu cầu sổ kép hoặc hóa đơn điện tử.
- Có nhiều đơn vị kinh doanh cần sổ riêng.
- Khách yêu cầu không cho ONE đọc tổng chi phí AI của họ.

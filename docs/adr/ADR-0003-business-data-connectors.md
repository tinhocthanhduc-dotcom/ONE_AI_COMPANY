# ADR-0003: Hồ sơ doanh nghiệp, mô hình dữ liệu chung và bộ kết nối

- Trạng thái: **Đề xuất, chờ Founder duyệt** (tài liệu thiết kế; chưa có code).
- Ngày: 08/12/2026 · Ticket: ONE-032 (#75) · Triển khai dự kiến: ONE-033 trở đi (mục "Lộ trình").
- Liên quan: ADR-0001 (D1 cách ly tenant, D5 output model không tin cậy), ADR-0002 (agent không cầm DB, không SQL thô), ONE-017 (Finance lấy số từ code), ONE-031 (mở khách hàng chuẩn).

## Bối cảnh
ONE là nền tảng cho **nhiều doanh nghiệp**; Thành Đức chỉ là khách hàng thử đầu tiên (Founder, 08/12/2026). Hiện agent chỉ có dữ liệu nội bộ của ONE (chi phí, task, approval). Để agent làm việc thật (doanh thu, tồn kho, công nợ, khách hàng), ONE cần:
1. biết doanh nghiệp là ai mà không viết cứng kiến thức của một khách hàng vào code hay prompt;
2. đọc dữ liệu kinh doanh từ những nguồn rất khác nhau (Google Sheets, Excel, DB riêng, phần mềm bán hàng, phần mềm kế toán, website);
3. giữ nguyên các kiểm soát đã có: cách ly tenant bằng RLS, số liệu do code tính, approval trước hành động ra ngoài, không để secret vào prompt hay log.

## Quyết định đề xuất

### D1. Hồ sơ doanh nghiệp theo từng tổ chức
- Bảng `business_profiles` (có `organization_id`, RLS FORCE), **phiên bản append-only** như `policy_versions`: ngành, sản phẩm/dịch vụ chính, nhóm khách mục tiêu, khu vực, giọng văn, đơn vị tiền tệ, múi giờ, ghi chú. Owner sửa trên web, mỗi lần sửa là một phiên bản mới, có audit.
- Agent nhận hồ sơ như **dữ liệu** trong phần input (giới hạn độ dài, đánh dấu là nội dung do khách cung cấp), không phải chỉ dẫn hệ thống. Không có câu nào về một khách hàng cụ thể trong code hay prompt mẫu.
- `onboard` (ONE-031) tạo hồ sơ rỗng phiên bản 1; owner điền sau.

### D2. Mô hình dữ liệu chung (một bộ bảng cho mọi khách)
Bảng chuẩn, mỗi dòng có `organization_id`, `source_id`, `external_id`, `synced_at`; khóa duy nhất `(organization_id, source_id, external_id)`; RLS FORCE; `one_app` chỉ đọc, chỉ tiến trình đồng bộ được ghi:

| Bảng | Nội dung tối thiểu |
| --- | --- |
| `biz_products` | mã, tên, nhóm, đơn vị, giá bán, giá vốn (nếu có), trạng thái |
| `biz_customers` | mã, tên hiển thị, nhóm khách, tỉnh/thành; **không lưu SĐT/email/địa chỉ chi tiết** ở v1 (xem điểm chốt 1) |
| `biz_orders` + `biz_order_lines` | ngày, khách, trạng thái, tổng tiền, giảm giá, kênh; dòng: sản phẩm, số lượng, đơn giá |
| `biz_inventory` | sản phẩm, kho, số lượng, thời điểm chụp |
| `biz_receivables` | khách, số phải thu, hạn, đã thu, trạng thái |

- Tiền lưu số nguyên đơn vị nhỏ nhất (như ngân sách). Ngày giờ lưu UTC, hiển thị theo múi giờ trong hồ sơ.
- Trường thiếu ở nguồn thì để trống, không đoán. Mỗi lần đồng bộ ghi số dòng nhận, ghi, bỏ qua và lý do bỏ qua (chỉ mã lỗi, không ghi giá trị).
- Trường riêng của từng khách: cột `extra jsonb` có giới hạn kích thước, agent không đọc mặc định.

### D3. Bộ kết nối theo **loại nguồn**, không theo khách hàng
- Bảng `data_sources`: `organization_id`, `kind` (`google_sheets`, `xlsx_upload`, `postgres_ro`, `mysql_ro`, `kiotviet`, `sapo`, `misa_amis`, `gsc`…), cấu hình không bí mật (ví dụ ID bảng tính, tên sheet), **bảng ánh xạ cột → trường chuẩn**, lịch đồng bộ, trạng thái. Bảng `sync_runs` ghi từng lần chạy.
- Mỗi `kind` là một module Python cùng một giao diện: `read(config, secret, since) → các bản ghi chuẩn`. **Chỉ đọc**: dùng quyền/scope chỉ đọc của nguồn (ví dụ Google `spreadsheets.readonly`, user DB chỉ có `SELECT`). Không có hàm ghi ngược về nguồn.
- Thêm khách mới = thêm một dòng `data_sources` và bảng ánh xạ, **không viết code**. Chỉ khi gặp loại nguồn mới mới viết module mới (một ticket, có test hợp đồng với nguồn giả).
- Kết nối mạng chỉ tới host thuộc loại nguồn đó (allowlist theo `kind`); DB riêng của khách chỉ qua địa chỉ owner khai báo, chặn địa chỉ nội bộ của chính ONE.

### D4. Đồng bộ theo lịch vào bảng chuẩn; agent không gọi nguồn trực tiếp
- Đồng bộ là một loại task của worker (dùng lại lease, retry, timeout của ONE-007), chạy theo lịch (mặc định mỗi giờ) và khi owner bấm "Đồng bộ ngay". Đồng bộ không gọi model nên không tốn ngân sách model; có trần số dòng và thời gian mỗi lần.
- Agent chỉ đọc **bảng chuẩn** qua hàm tính số liệu viết bằng code (giống `cost_report` cho Finance), nhận về số đã tính sẵn. Agent không có tool gọi Google, DB khách hay API bên ngoài, và không chạy SQL.
- MCP: **chưa dùng** cho agent ở giai đoạn này (thêm một đường ra ngoài khó kiểm soát). Có thể dùng làm cách *triển khai* một module kết nối sau này nếu có server MCP chính thức và chỉ đọc, qua ticket riêng.

### D5. Bí mật kết nối
- Không lưu bí mật dạng rõ trong DB, không đưa vào prompt, log, audit hay phản hồi API. API chỉ trả "đã cấu hình / chưa".
- Đề xuất v1: mã hóa trong DB bằng AES-GCM, khóa chính đặt trong `.env` trên máy chủ (`ONE_SECRETS_KEY`), dữ liệu kèm (AAD) là `organization_id` + `source_id` để không chép được bí mật sang tổ chức khác. Chỉ tiến trình đồng bộ giải mã được. Đổi khóa có lệnh riêng. (Điểm chốt 2.)
- Cách nhập bí mật: owner dán vào form web (chỉ ghi, không đọc lại), hoặc người vận hành nhập ẩn bằng lệnh như `onboard`.

### D6. Cách ly và quyền
- Mọi bảng mới có `organization_id` + RLS FORCE + test chéo tổ chức. Tiến trình đồng bộ lấy tổ chức từ task đã claim, không từ cấu hình.
- Quyền: owner cấu hình và xóa nguồn; admin xem trạng thái đồng bộ; agent và viewer không thấy cấu hình nguồn.
- Xóa nguồn: dừng lịch, xóa bí mật ngay; dữ liệu đã đồng bộ xóa theo thời gian lưu giữ (Founder vẫn cần chốt thời gian lưu giữ, như ghi chú từ ONE-001).

## Lộ trình triển khai (sau khi duyệt)
1. **ONE-033**: bảng `business_profiles` + web sửa hồ sơ + agent nhận hồ sơ; gộp nợ `hide_parameters=True` cho engine của `onboard`/`evals` (review ONE-031).
2. **ONE-034**: bảng chuẩn D2 + `data_sources`/`sync_runs` + khung đồng bộ trong worker + nguồn giả để test.
3. **ONE-035**: kết nối **Google Sheets** (service account, scope chỉ đọc, owner chia sẻ bảng tính cho email của service account) + tải lên Excel/CSV. Thử với dữ liệu Thành Đức.
4. **ONE-036**: hàm số liệu bán hàng/tồn kho/công nợ cho Finance/Auditor, rồi agent Sales/Operations.
5. Sau đó, theo nhu cầu khách thật: DB chỉ đọc (PostgreSQL/MySQL), KiotViet, Sapo, MISA AMIS, Google Search Console. Mỗi loại cần xác minh tài liệu API chính thức và điều khoản của nhà cung cấp trong ticket riêng (KiotViet và Sapo có API cho nhà phát triển; MISA AMIS có kết nối API nhưng phạm vi cần kiểm tra).

## Điểm cần Founder chốt
1. **Dữ liệu cá nhân khách hàng** (SĐT, email, địa chỉ): v1 không lưu (đề xuất), hay lưu dạng mã hóa để sau này chăm sóc khách?
2. **Nơi giữ bí mật kết nối**: mã hóa trong DB với khóa trong `.env` (đề xuất), hay chờ chọn dịch vụ quản lý bí mật riêng?
3. **Nguồn đầu tiên**: Google Sheets + Excel (đề xuất, chung nhất cho khách nhỏ), hay đọc thẳng DB của ứng dụng Thành Đức trên Z2?
4. **Tần suất đồng bộ mặc định**: mỗi giờ (đề xuất) hay mỗi ngày.
5. **Thời gian lưu dữ liệu** sau khi khách ngừng dùng hoặc xóa nguồn (ví dụ 30 ngày).

## Hệ quả
- Một mô hình dữ liệu cho mọi khách: agent và báo cáo viết một lần, dùng cho tất cả.
- Mất một phần độ chi tiết riêng của từng phần mềm (để trong `extra`, không dùng mặc định).
- Dữ liệu agent thấy trễ tối đa một chu kỳ đồng bộ.
- Thêm bề mặt tấn công (kết nối ra ngoài, bí mật): bù bằng chỉ đọc, allowlist host, mã hóa bí mật, RLS, test chéo tổ chức.

## Phương án đã cân nhắc
- **Agent gọi thẳng nguồn qua tool/MCP khi cần:** dữ liệu mới nhất, nhưng mỗi lần chạy agent tốn thêm request ra ngoài, khó tính số liệu bằng code, khó cách ly và dễ bị lệnh chèn lợi dụng. Không chọn ở giai đoạn này.
- **Viết riêng cho từng khách (bảng/agent theo khách):** nhanh cho khách đầu tiên, nhưng trái mục tiêu nền tảng chung. Không chọn.
- **Dùng n8n/Dify làm lớp tích hợp:** đã loại khỏi sản phẩm bán vì giấy phép (đánh giá OSS 06/12/2026).

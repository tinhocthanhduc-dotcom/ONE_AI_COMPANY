# ADR-0003: Hồ sơ doanh nghiệp, mô hình dữ liệu chung và bộ kết nối

- Trạng thái: **Founder đồng ý nội dung** trong kênh dự án ngày 08/12/2026 lúc 09:58 (giờ VN): "đồng ý cả 5" (5 điểm chốt bên dưới theo đề xuất). Có hiệu lực khi PR merge sau review độc lập PASS.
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
Bảng chuẩn, mỗi dòng có `organization_id`, `source_id`, `external_id`, `synced_at`; khóa duy nhất `(organization_id, source_id, external_id)`; khóa ngoại ghép `(organization_id, id)` như ADR-0001 D1.3; RLS FORCE; `one_app` chỉ đọc; chỉ role `one_sync` (D4) được ghi:

| Bảng | Nội dung tối thiểu |
| --- | --- |
| `biz_products` | mã, tên, nhóm, đơn vị, giá bán, giá vốn (nếu có), trạng thái |
| `biz_customers` | mã, tên hiển thị, nhóm khách, tỉnh/thành; **không lưu SĐT/email/địa chỉ chi tiết** ở v1 (điểm chốt 1) |
| `biz_orders` + `biz_order_lines` | ngày, khách, trạng thái, tổng tiền, giảm giá, kênh; dòng: sản phẩm, số lượng, đơn giá |
| `biz_inventory` | sản phẩm, kho, số lượng, thời điểm chụp |
| `biz_receivables` | khách, số phải thu, hạn, đã thu, trạng thái |

- Tiền lưu số nguyên đơn vị nhỏ nhất (như ngân sách). Ngày giờ lưu UTC, hiển thị theo múi giờ trong hồ sơ.
- Trường thiếu ở nguồn thì để trống, không đoán. Mỗi lần đồng bộ ghi số dòng nhận, ghi, bỏ qua và lý do bỏ qua (chỉ mã lỗi, không ghi giá trị).
- Trường riêng của từng khách: cột `extra jsonb` có giới hạn kích thước, agent không đọc mặc định.
- Phân loại dữ liệu: mọi trường `biz_*` và hồ sơ doanh nghiệp là **dữ liệu không tin cậy** khi đưa vào prompt; đi qua `model_input` như task input. Tên khách hàng và trường có thể định danh người được xếp mức R (DATA-CONTRACT): mặc định không gửi cho nhà cung cấp model, chỉ gửi khi chính sách liệt kê trong `model_allowed_r_fields`.

### D3. Bộ kết nối theo **loại nguồn**, không theo khách hàng
- Bảng `data_sources`: `organization_id`, `kind` (`google_sheets`, `xlsx_upload`, `postgres_ro`, `mysql_ro`, `kiotviet`, `sapo`, `misa_amis`, `gsc`…), cấu hình không bí mật (ví dụ ID bảng tính, tên sheet), **bảng ánh xạ cột → trường chuẩn**, lịch đồng bộ, trạng thái. Bảng `sync_runs` ghi từng lần chạy.
- Mỗi `kind` là một module Python cùng một giao diện: `read(config, secret, since) → các bản ghi chuẩn`. **Chỉ đọc**: dùng quyền/scope chỉ đọc của nguồn (ví dụ Google `spreadsheets.readonly`, user DB chỉ có `SELECT`). Không có hàm ghi ngược về nguồn.
- Thêm khách mới = thêm một dòng `data_sources` và bảng ánh xạ, **không viết code**. Chỉ khi gặp loại nguồn mới mới viết module mới (một ticket, có test hợp đồng với nguồn giả).
- **Ràng buộc nguồn với tổ chức (chống đọc chéo).** Mọi khách chia sẻ cho cùng một tài khoản dịch vụ (Google) thì ONE đọc được bảng tính của mọi khách; biết ID bảng tính của khách khác không được phép là đủ để kéo dữ liệu. Quy tắc: khi owner thêm nguồn, ONE sinh **mã xác minh ngẫu nhiên riêng cho nguồn đó** (không đoán được, không lặp giữa các tổ chức); owner dán mã vào một sheet tên `ONE_VERIFY` (ô A1) của bảng tính. ONE chỉ kích hoạt nguồn khi đọc thấy đúng mã, và **kiểm lại mỗi lần đồng bộ**; sai hoặc mất mã → dừng nguồn, không ghi dữ liệu, audit `source.verify_failed`. Một bảng tính đã gắn với tổ chức này thì tổ chức khác không thêm được. Áp dụng tương tự cho mọi nguồn dùng tài khoản dùng chung của ONE; nguồn dùng thông tin đăng nhập riêng của khách (DB, API key KiotViet/Sapo) thì bản thân bí mật là bằng chứng sở hữu. Phương án sau: OAuth của khách với scope `drive.file` + Google Picker (ticket riêng).
- **Chống SSRF và giới hạn đường ra.** Tiến trình đồng bộ chỉ kết nối tới host trong allowlist của `kind` (ví dụ `sheets.googleapis.com`, `oauth2.googleapis.com`), chỉ HTTPS/TLS, cổng cố định. Với nguồn mà owner nhập địa chỉ (DB riêng): chặn loopback, RFC1918, link-local (gồm `169.254.169.254`), CGNAT `100.64.0.0/10`, IPv6 loopback/ULA/link-local, tên dịch vụ Docker và tên không có dấu chấm; **phân giải DNS rồi kiểm IP ngay lúc mở kết nối** (chống đổi DNS giữa lúc kiểm và lúc nối); chỉ cổng DB chuẩn hoặc cổng khai báo trong khoảng cho phép; bắt buộc TLS. Ngoại lệ nguồn trong mạng nội bộ của khách chỉ do **người vận hành** bật cho từng nguồn, có audit; không bao giờ trỏ được vào máy chủ ONE (db, api, worker).
- **Trần theo tổ chức:** số nguồn, số dòng mỗi lần đồng bộ, cỡ file tải lên, tần suất "Đồng bộ ngay"; đọc file Excel bằng thư viện không chạy công thức hay macro (chỉ lấy giá trị đã lưu), chặn file nén bất thường (zip bomb).
- **DB nguồn:** giao dịch `READ ONLY`, `statement_timeout`, câu SELECT sinh từ bảng ánh xạ; không nhận SQL tự do từ owner hay model.

### D4. Đồng bộ theo lịch vào bảng chuẩn; agent không gọi nguồn trực tiếp
- Đồng bộ chạy trong **service riêng `sync`** (container riêng, cùng mã nguồn, cơ chế lease/retry/timeout như ONE-007), theo lịch (mặc định mỗi giờ) và khi owner bấm "Đồng bộ ngay". Đồng bộ không gọi model nên không tốn ngân sách model; có trần số dòng và thời gian mỗi lần.
- Service `sync` **không có khóa Claude/OpenAI**, không có khóa GitHub; worker agent không có khóa giải mã bí mật kết nối. Đường ra Internet của `sync` chỉ tới allowlist ở D3.
- Role DB mới **`one_sync`**: không BYPASSRLS, chịu RLS FORCE, lấy tổ chức từ việc đồng bộ đã claim; chỉ được ghi `biz_*`, `sync_runs` và cập nhật trạng thái `data_sources`; đọc được ciphertext bí mật. `one_app` (API, worker agent) chỉ đọc `biz_*`.
- Agent chỉ đọc **bảng chuẩn** qua hàm tính số liệu viết bằng code (giống `cost_report` cho Finance), nhận về số đã tính sẵn. Agent không có tool gọi Google, DB khách hay API bên ngoài, và không chạy SQL.
- MCP: **chưa dùng** cho agent ở giai đoạn này (thêm một đường ra ngoài khó kiểm soát). Có thể dùng làm cách *triển khai* một module kết nối sau này nếu có server MCP chính thức và chỉ đọc, qua ticket riêng.

### D5. Bí mật kết nối
- Không lưu bí mật dạng rõ trong DB, không đưa vào prompt, log, audit hay phản hồi API. API chỉ trả "đã cấu hình / chưa".
- v1 (điểm chốt 2: mã hóa trong DB, khóa trong `.env`): dùng **mã hóa khóa công khai** (sealed box, libsodium/PyNaCl). Cặp khóa sinh trên máy chủ:
  - **khóa công khai** (`ONE_SECRETS_PUBLIC_KEY`) ở API: API chỉ mã hóa được, **không giải mã được**;
  - **khóa bí mật** (`ONE_SECRETS_PRIVATE_KEY`) chỉ nằm trong `.env` của service `sync`; API và worker agent không có.
- Bản mã gắn với `organization_id` + `source_id` (đưa vào nội dung được mã hóa và kiểm lại khi giải mã) để không chép được sang tổ chức hay nguồn khác. Lưu kèm `key_id` để đổi khóa; có lệnh vận hành đổi khóa (giải mã bằng khóa cũ, mã hóa lại bằng khóa mới, trong service `sync`).
- Cột bản mã: `one_app` **không có quyền SELECT** (quyền theo cột); chỉ `one_sync` đọc được.
- Cách nhập bí mật: owner dán vào form web (chỉ ghi, không đọc lại), hoặc người vận hành nhập ẩn bằng lệnh như `onboard`.

### D6. Cách ly và quyền
- Mọi bảng mới có `organization_id` + RLS FORCE + test chéo tổ chức. Tiến trình đồng bộ lấy tổ chức từ task đã claim, không từ cấu hình.
- Quyền: owner cấu hình và xóa nguồn; admin xem trạng thái đồng bộ; agent và viewer không thấy cấu hình nguồn.
- Xóa nguồn: dừng lịch, xóa bí mật ngay; dữ liệu đã đồng bộ của nguồn đó xóa sau 30 ngày (điểm chốt 5).
- Khách ngừng dùng (tổ chức chuyển `suspended`): dừng mọi lịch đồng bộ ngay, xóa bí mật kết nối; dữ liệu `biz_*` của tổ chức xóa sau 30 ngày (điểm chốt 5), có lệnh vận hành và audit.

## Lộ trình triển khai (sau khi duyệt)
1. **ONE-033**: bảng `business_profiles` + web sửa hồ sơ + agent nhận hồ sơ; gộp nợ `hide_parameters=True` cho engine của `onboard`/`evals` (review ONE-031).
2. **ONE-034**: bảng chuẩn D2 + `data_sources`/`sync_runs` + role `one_sync` + service `sync` + mã hóa sealed box + chặn SSRF + nguồn giả để test. NC bắt buộc: `one_app` không đọc được bản mã; API không giải mã được; bản mã chép sang org/nguồn khác bị từ chối; địa chỉ nội bộ/loopback/169.254.169.254/tên dịch vụ Docker và đổi DNS sang IP nội bộ bị chặn; `one_sync` không ghi được tổ chức khác; service `sync` không có biến khóa model.
3. **ONE-035**: kết nối **Google Sheets** (service account, scope chỉ đọc, owner chia sẻ bảng tính cho email của service account, xác minh bằng sheet `ONE_VERIFY`) + tải lên Excel/CSV. NC bắt buộc: org A khai ID bảng tính của org B → bị từ chối (không có mã của A); mã bị xóa/sửa giữa chừng → dừng nguồn, không ghi; một bảng tính không gắn được vào hai tổ chức; Excel có công thức/macro/zip bomb → chỉ đọc giá trị hoặc từ chối. Thử với dữ liệu Thành Đức.
4. **ONE-036**: hàm số liệu bán hàng/tồn kho/công nợ cho Finance/Auditor, rồi agent Sales/Operations.
5. Sau đó, theo nhu cầu khách thật: DB chỉ đọc (PostgreSQL/MySQL), KiotViet, Sapo, MISA AMIS, Google Search Console. Mỗi loại cần xác minh tài liệu API chính thức và điều khoản của nhà cung cấp trong ticket riêng (KiotViet và Sapo có API cho nhà phát triển; MISA AMIS có kết nối API nhưng phạm vi cần kiểm tra).

## Điểm Founder đã chốt (08/12/2026, "đồng ý cả 5")
1. **Dữ liệu cá nhân khách hàng**: v1 **không lưu** SĐT, email, địa chỉ chi tiết.
2. **Bí mật kết nối**: mã hóa trong DB, khóa trong `.env` trên máy chủ. Sau review, cách làm cụ thể là **cặp khóa** (sealed box, D5): web/API chỉ có khóa công khai nên chỉ mã hóa được; khóa bí mật để giải mã chỉ nằm trong `.env` của service `sync`.
3. **Nguồn đầu tiên**: Google Sheets + tải lên Excel/CSV.
4. **Đồng bộ mặc định**: mỗi giờ, kèm nút "Đồng bộ ngay".
5. **Lưu dữ liệu sau khi xóa nguồn hoặc khách ngừng dùng**: 30 ngày, rồi xóa.

### Sửa đổi điểm 1 (11/12/2026, ONE-099)
Sáng 11/12/2026 (08:40 giờ VN) Founder "chốt" định vị "phòng kinh doanh thuê ngoài, tính tiền theo đơn", trong đó có việc **khớp đơn đầu tiên trong phần mềm bán hàng theo SĐT/MST** của khách hỏi. Từ đó điểm 1 được sửa như sau:
- Vẫn **không lưu** SĐT, email, địa chỉ chi tiết của khách hàng đồng bộ.
- SĐT và MST của khách hàng được đọc từ nguồn **chỉ để tính mã băm có khóa** rồi bỏ số gốc: HMAC-SHA256 với `ONE_CONTACT_HASH_KEY`, thông điệp `match:<id tổ chức>:<loại>:<số chuẩn hóa>`. Có id tổ chức trong thông điệp nên cùng một số cho ra mã khác nhau ở mỗi tổ chức; người đọc được DB không nối được một người qua nhiều khách của ONE.
- Đây là bút danh hóa, không phải ẩn danh: ai có cả DB lẫn khóa thì dò lại được số (không gian SĐT nhỏ). Khóa chỉ nằm trong `.env` của api, worker, sync; không nằm trong DB hay bản sao lưu DB. Khóa dùng chung với sổ đồng ý (ONE-052): **không đổi khóa** sau khi đã dùng, đổi là mất cả ghép đơn lẫn sổ đồng ý.
- Chi tiết: DATA-CONTRACT §79.

### Sửa đổi điểm 1 lần 2 (17/12/2026, ONE-167)
Founder 17/12/2026 21:22 VN, sau khi được nêu chính sách sàn và Nghị định 13: "vẫn cần lưu" người nhận của đơn sàn.
- Chỉ áp dụng cho file xuất đơn Shopee / TikTok Shop (ONE-166): **tên người nhận, SĐT, địa chỉ nhận hàng như file xuất** (sàn thường che SĐT). Các nguồn khác vẫn theo điểm 1.
- Bảng `biz_order_recipients`, một dòng mỗi đơn, **niêm phong** (sealed box) bằng `ONE_RECIPIENT_PUBLIC_KEY` ở service `sync`, gắn với id tổ chức và id đơn. Chỉ API giữ `ONE_RECIPIENT_PRIVATE_KEY` (cặp khóa riêng, `python -m secret_box keygen-recipient`), mở **từng đơn một** chỉ cho owner, ghi audit `order.recipient_view`, tối đa 100 đơn/người/24 giờ. Không có API liệt kê hàng loạt; không bao giờ đưa cho model.
- Owner xóa được người nhận của một đơn (`order.recipient_erase`): bỏ bản niêm phong, giữ dòng đánh dấu `erased_at` để tải lại file cũ không khôi phục; dòng đi theo đơn (xóa nguồn → xóa sau 30 ngày).
- Rủi ro còn lại: ai chiếm được cả DB lẫn `.env` của api đọc được người nhận. Dùng thông tin này để liên hệ khách ngoài sàn có thể trái chính sách của sàn; trách nhiệm thuộc chủ shop (đã nêu với Founder).

## Hệ quả
- Một mô hình dữ liệu cho mọi khách: agent và báo cáo viết một lần, dùng cho tất cả.
- Mất một phần độ chi tiết riêng của từng phần mềm (để trong `extra`, không dùng mặc định).
- Dữ liệu agent thấy trễ tối đa một chu kỳ đồng bộ.
- Thêm bề mặt tấn công (kết nối ra ngoài, bí mật): bù bằng chỉ đọc, xác minh sở hữu nguồn, allowlist host và chặn SSRF, service `sync` tách khỏi khóa model, khóa giải mã chỉ ở `sync`, RLS, test chéo tổ chức.
- Thêm một container (`sync`) và một role DB (`one_sync`) phải vận hành.

## Phương án đã cân nhắc
- **Agent gọi thẳng nguồn qua tool/MCP khi cần:** dữ liệu mới nhất, nhưng mỗi lần chạy agent tốn thêm request ra ngoài, khó tính số liệu bằng code, khó cách ly và dễ bị lệnh chèn lợi dụng. Không chọn ở giai đoạn này.
- **Viết riêng cho từng khách (bảng/agent theo khách):** nhanh cho khách đầu tiên, nhưng trái mục tiêu nền tảng chung. Không chọn.
- **Dùng n8n/Dify làm lớp tích hợp:** đã loại khỏi sản phẩm bán vì giấy phép (đánh giá OSS 06/12/2026).

# ADR-0006 — Tự động hóa toàn bộ phòng ban: mức tự động, kênh ra ngoài, công cụ và thứ tự làm

- Trạng thái: **Founder đồng ý nội dung** trong kênh dự án ngày 08/12/2026 lúc 22:58 (giờ VN): "đồng ý" (cả 7 điểm chốt theo đề xuất bên dưới). Có hiệu lực khi PR merge sau review độc lập PASS. Tài liệu thiết kế, chưa có code.
- Ngày: 08/12/2026 · Ticket: ONE-045 (tài liệu) · Triển khai: ONE-046 trở đi (mục D9)
- Liên quan: ADR-0001 (cách ly tenant, output model không tin cậy), ADR-0003 (dữ liệu chung, bộ kết nối chỉ đọc, bí mật sealed box), ADR-0004 (sổ cái của ONE), ADR-0005 (gửi email có chủ duyệt), `docs/automation/DEPARTMENTS.md` (quy trình chuẩn từng phòng ban), `docs/GOVERNANCE.md`

## Bối cảnh
Đến ONE-044, Office AI ONE có đủ 11 agent (CEO, Strategy, Research, Product, Marketing, Sales/CSKH, Operations, Finance, Engineering, Auditor; Customer Care đang gộp trong Sales), lịch chạy tự động (ONE-039), sổ cái của chính ONE (ONE-038), nguồn dữ liệu Excel/CSV + Google Sheets (ONE-035) và một kênh ra ngoài duy nhất là email từng thư có chủ duyệt (ONE-042).

Các agent mới **soạn**; phần lớn việc vẫn do chủ tự làm bằng tay: copy bài lên web/Facebook, tự tra từ khóa, tự nhập đơn hàng từ phần mềm bán hàng, tự đối soát tiền về, tự trả lời khách. Founder (08/12/2026) đặt mục tiêu: **mọi phòng ban tự động hóa, có quy trình rõ ràng và công cụ tốt nhất hiện có**, khách mục tiêu là cửa hàng bán lẻ và dịch vụ nhỏ ở Việt Nam. Ví dụ Founder nêu cho Marketing: tự đăng web/Facebook sau duyệt, đọc Google Search Console chọn từ khóa, lịch nội dung cả tháng và đo bài nào ra khách, email chăm sóc hàng loạt.

ADR này chốt **khung chung** cho mọi phòng ban (D1–D8) và **thứ tự làm** (D9). Quy trình từng bước của từng phòng ban nằm ở `docs/automation/DEPARTMENTS.md`.

## Quyết định đề xuất

### D1. Ba mức tự động, gắn cho từng bước của mọi quy trình
| Mức | Tên | Ai làm | Ví dụ |
| --- | --- | --- | --- |
| **A** | Tự làm | Agent/worker tự chạy theo lịch, chỉ ghi dữ liệu **nội bộ** ONE | Đồng bộ đơn hàng, tính số liệu, soạn bài, xếp lịch nội dung, cảnh báo tồn kho, ghi nhận tiền về đã khớp mã |
| **B** | Chờ chủ duyệt | Agent chuẩn bị đầy đủ; **owner** bấm duyệt từng việc; worker thực hiện đúng nội dung đã duyệt | Đăng bài web/Facebook, gửi email/Zalo, trả lời đánh giá Google, đổi giá trên web |
| **C** | Chủ làm | Hệ thống chỉ nhắc và chuẩn bị giấy tờ; người thật làm ngoài hệ thống | Chi tiền, ký hợp đồng, phát hành hóa đơn điện tử, nộp thuế, tuyển/cho nghỉ nhân sự |

Luật không đổi (GOVERNANCE, ADR-0005): **mọi thứ đi ra ngoài hệ thống, chi tiền, ký hợp đồng ≥ mức B**; chi tiền và ký hợp đồng là **mức C** (ONE không giữ quyền chuyển tiền, không giữ chữ ký số). Mức A chỉ được ghi vào DB của chính tổ chức đó.

### D2. Một khung "kênh ra ngoài" cho mọi nơi đăng/gửi
Tổng quát hóa ADR-0005 thay vì viết luồng riêng cho từng kênh:
- Mỗi kênh là một `channel` trong `channels.py` (đã có giao diện `send`, `supports_idempotency`, `supports_lookup`), approval `outbound.<kênh>` (`outbound.email` đã có; thêm `outbound.wordpress`, `outbound.facebook_page`, `outbound.zalo_oa`, `outbound.gbp_reply`).
- Luồng giữ nguyên: bản nháp agent → admin/owner **chuẩn bị** (sửa nội dung, chọn đích) → **owner duyệt** (hash nội dung, hết hạn) → worker gửi → kết quả và đối soát trên trang Gửi đi.
- **Đăng hẹn giờ** không phá luật duyệt: payload có `publish_at`; approval gắn hash nội dung + thời điểm; worker chỉ thực hiện khi tới giờ và approval còn hiệu lực. Với nơi có lịch riêng (WordPress `status=future`, Facebook `scheduled_publish_time` 10 phút–30 ngày), worker đẩy lên ngay sau duyệt dưới dạng hẹn giờ để chủ thấy được trên chính nền tảng.
- *(ONE-046, L2)* Approval của bài hẹn giờ còn hiệu lực tới `publish_at` (hết hạn = max(24 giờ, `publish_at`), tối đa 30 ngày); khi duyệt, `publish_at` phải còn ≥ 10 phút; worker không đăng muộn quá 15 phút. Bài đã đẩy lên nền tảng được gỡ bằng một approval `withdraw` riêng (WordPress: về `draft`, không xóa), không tính hạn mức ngày.
- **Duyệt nhiều việc một lần**: trang Chờ duyệt cho chọn nhiều mục và bấm một nút, nhưng **mỗi mục vẫn là một approval riêng** (hash riêng, audit riêng). Không có approval "cả lô mở" cho nội dung chưa xem.
- Mọi kênh mới: mặc định **tắt** bằng biến môi trường; bí mật kênh (token, mật khẩu ứng dụng) chỉ ở tiến trình gửi, không ở API/web/DB rõ; hạn mức/ngày theo kênh; chống trùng 24 giờ; lỗi mơ hồ không gửi lại nếu kênh không có idempotency (ADR-0005 D6).
- Kênh có API idempotent hoặc tra cứu được (WordPress: tìm theo `meta`/slug; Facebook: đọc lại bài theo id; Brevo: `messageId`) dùng chế độ `idempotent`/`lookup` để tự hòa giải thay vì bắt chủ kiểm tay.

### D3. Bí mật kênh do khách cung cấp, theo từng tổ chức
ADR-0005 dùng một tài khoản SMTP chung trong `.env` của worker. Nền tảng nhiều doanh nghiệp cần **thông tin đăng nhập riêng của từng khách** (Page token, mật khẩu ứng dụng WordPress, token Zalo OA, API key Brevo/KiotViet):
- Lưu theo mô hình bí mật của ADR-0003 D5 (sealed box: API chỉ mã hóa, chỉ tiến trình dùng nó giải mã; gắn `organization_id` + id kết nối; `one_app` không SELECT cột bản mã).
- Tách khóa: khóa giải mã **bí mật kênh gửi** chỉ ở worker gửi; khóa giải mã **bí mật nguồn đọc** chỉ ở service `sync`. Lộ một bên không mở được bên kia.
- Quyền tối thiểu: Google `webmasters.readonly`, GA4 `analytics.readonly`; Facebook chỉ `pages_manage_posts`, `pages_read_engagement`; WordPress một user vai trò **Author/Editor riêng cho ONE**, không Administrator; KiotViet/Sapo chỉ dùng hàm đọc.
- Token có hạn (Facebook, Zalo OA, Google OAuth) được làm mới trong tiến trình giữ bí mật; hết hạn/thu hồi → kênh/nguồn tự dừng, báo chủ, không thử vô hạn.

### D4. Nguồn đọc mới đi theo ADR-0003 (chỉ đọc, đồng bộ vào bảng chuẩn)
Thêm `kind` mới cho `data_sources`, agent vẫn **không gọi API ngoài**, chỉ đọc bảng chuẩn qua hàm số liệu:

| `kind` | Đọc gì | Bảng chuẩn đích |
| --- | --- | --- |
| `kiotviet`, `sapo` | sản phẩm, tồn kho, khách, đơn/hóa đơn, công nợ | `biz_*` hiện có |
| `gsc` (Google Search Console) | truy vấn, trang, lượt hiển thị, nhấp, CTR, vị trí theo ngày | mới: `biz_search_terms` |
| `ga4` (tùy chọn, sau) | phiên, nguồn truy cập, chuyển đổi theo trang/UTM | mới: `biz_web_traffic` |
| `facebook_page_insights` | lượt tiếp cận, tương tác của bài ONE đã đăng | mới: `biz_post_stats` |
| `bank_feed` (SePay/Casso webhook) | giao dịch tiền **vào**: số tiền, nội dung, thời gian | mới: `biz_payments_in` |

- Nguồn đẩy về bằng webhook (SePay/Casso, KiotViet) nhận qua endpoint riêng có **xác thực chữ ký/khóa** (KiotViet: HMAC-SHA256 `x-signature`), lưu thô có giới hạn rồi service `sync` chuẩn hóa; không tin nội dung webhook, chống phát lại bằng id giao dịch.
- Webhook ngân hàng chỉ **đọc thông báo tiền về**; ONE không có quyền chuyển tiền (D1 mức C).
- **ONE-051 (thực hiện, #107 M3):** PR1 chỉ cho tài khoản của **chính ONE** → bảng `bank_transactions` + sổ cái ONE (ADR-0004), chưa làm `biz_payments_in` của khách. Webhook nhận ở API (không qua `sync`), xác thực rồi lưu ngay một dòng bất biến; worker giữ khóa API xác nhận lại giao dịch theo id trước khi ghi thu. SePay ký HMAC-SHA256 trên body thô như M3. **Lệch M3 có chủ đích:** Casso v2 chỉ hỗ trợ HMAC-**SHA512** trên JSON sắp khóa (không phải body thô) — mạnh hơn SHA-256 và vẫn có timestamp 5 phút; bù bằng bước xác nhận lại qua API bắt buộc. Tự ghi thu chỉ khi đúng một số hóa đơn + hóa đơn đã phát hành + số tiền bằng đúng số còn nợ; còn lại owner gán/bỏ qua (D1 mức B). Chi tiết DATA-CONTRACT §50.

### D5. Đo kết quả: mọi việc ra ngoài phải đo được bằng code
- Mỗi bài/tin gửi đi có **mã chiến dịch** (`ONE-<org>-<id ngắn>`): gắn vào link dưới dạng UTM (`utm_source`, `utm_medium`, `utm_campaign`), vào mã giảm giá hoặc nội dung chuyển khoản khi có.
- Kết quả tính bằng code từ dữ liệu đồng bộ, không để model tự kết luận: lượt nhấp/hiển thị (GSC theo trang), tương tác (Facebook insights), đơn có mã/khách quay lại trong N ngày (`biz_orders`), tiền về khớp mã (`biz_payments_in`).
- Nguyên tắc quy kết đơn giản, nói rõ giới hạn: "đơn có mã" là chắc; "khách nhận tin rồi mua trong 14 ngày" là **có liên quan**, không phải nhân quả. Báo cáo ghi rõ loại nào.
- Agent Strategy/CEO đọc bảng kết quả để đề xuất tăng/giảm loại nội dung, kênh, nhóm khách.

### D6. Dữ liệu liên hệ khách và đồng ý nhận tin (điều kiện cho gửi hàng loạt)
Luật Bảo vệ dữ liệu cá nhân 91/2025/QH15 có hiệu lực 01/01/2026: dùng dữ liệu khách để quảng cáo/tiếp thị cần **đồng ý rõ ràng, có bằng chứng**, phải có **cơ chế từ chối nhận**, mức phạt tới 3 tỷ đồng hoặc theo doanh thu vi phạm. Gmail coi người gửi gần 5.000 thư/ngày là bulk sender: bắt buộc SPF, DKIM, DMARC và **hủy đăng ký một chạm** (RFC 8058) cho thư tiếp thị.

Vì vậy gửi hàng loạt (email/Zalo) chỉ làm khi có:
- Bảng **`contact_consents`** theo tổ chức: kênh, địa chỉ (mã hóa như bí mật, chỉ worker gửi đọc rõ), mục đích, nguồn và thời điểm đồng ý, bằng chứng, trạng thái (đồng ý / đã rút / bị trả về). Đây là thay đổi điểm chốt 1 của ADR-0003 (v1 không lưu email/SĐT) → Founder đã chốt (điểm 1).
- Liên kết hủy nhận trong mọi thư/tin tiếp thị, header `List-Unsubscribe` + `List-Unsubscribe-Post`; xử lý tự động (mức A) và có hiệu lực ngay, tối đa 48 giờ.
- Danh sách chặn dùng chung trong tổ chức: đã rút/bị trả về/báo spam → không bao giờ nằm trong lô sau.
- Gửi qua nhà cung cấp có API (Brevo/Resend) với tên miền đã xác thực của khách; SMTP Gmail chỉ dùng cho thư lẻ (ADR-0005).
- **ONE-052 (thực hiện):** bảng `contact_consents` (DATA-CONTRACT §52). Địa chỉ niêm phong bằng khóa kênh (chỉ worker mở), hash HMAC làm danh sách chặn; trạng thái một chiều, không cấp lại từ phía cửa hàng; xóa dữ liệu theo yêu cầu giữ lại hash; không xóa dòng (lưu ≥ 1 năm theo NĐ 91/2020, #107 L4). Liên kết hủy nhận ký HMAC, không lưu token; GET chỉ xác nhận, POST rút ngay (RFC 8058). Chưa làm: khách tự đăng ký trên web (double opt-in) và đánh giá tác động chuyển dữ liệu ra nước ngoài (ticket pháp lý riêng, #107 L4) — phải có trước khi gửi qua nhà cung cấp nước ngoài ở ONE-053.
- **ONE-053 (thực hiện, DATA-CONTRACT §53):** 1 approval = 1 nội dung + 1 danh sách ≤ 200 người đã lọc `granted`. Brevo **không** có khóa idempotency được tài liệu hóa (lệch giả định ở điểm chốt 2): chống gửi trùng bằng sổ người nhận của ONE (ghi `sending` trước mỗi lần gọi, mơ hồ = `unknown`, không gửi lại). Lọc lại lúc gửi do hàm DB bảo đảm. NĐ 91/2020: `[QC]`, thông tin người gửi, dòng từ chối cuối thư, 1 thư/người/24 giờ. Khách tự đăng ký qua website chưa được gửi (chưa có double opt-in). Kênh mặc định tắt; bật sau khi Founder đánh giá chuyển dữ liệu ra nước ngoài và mua gói.

### D7. Tách Customer Care khỏi Sales
Sales (tìm khách, mua lại, báo giá) và Customer Care (trả lời câu hỏi, khiếu nại, bảo hành, đánh giá) có nhịp và thước đo khác nhau. Thêm agent thứ 12 `customer_care`:
- Đọc hộp thư đến khi có kênh nhận (Zalo OA webhook, Facebook Page messages, email hộp thư hỗ trợ, đánh giá Google Business Profile), phân loại (hỏi giá, đặt hàng, kỹ thuật, khiếu nại, khác), đánh độ ưu tiên, soạn trả lời **chờ duyệt** (mức B).
- Trả lời câu hỏi lặp lại (giờ mở cửa, địa chỉ, chính sách đổi trả) **chỉ từ một bộ câu trả lời mẫu chủ đã duyệt trước**; chủ có thể bật riêng nhóm này sang tự gửi (mức A cho nội dung đã duyệt sẵn) trong giới hạn 24 giờ/48 giờ của nền tảng. Mặc định tắt.
- Thước đo: thời gian phản hồi đầu, tỉ lệ giải quyết, số khiếu nại mở quá hạn.
- **ONE-054 PR1 (thực hiện, DATA-CONTRACT §54):** hộp thư do nhân viên ghi (chưa có kênh nhận tự động), câu trả lời mẫu owner duyệt, agent `customer_care` phân loại + soạn nháp. Nội dung tin khách chỉ gửi model khi owner thêm `support_message` vào `model_allowed_r_fields`; tên khách không bao giờ gửi. Mọi trả lời chờ người: email qua `outbound.email` có chủ duyệt, kênh khác nhân viên tự gửi. Chế độ tự gửi theo mẫu (#107 M4) **chưa làm**, cần Founder chốt riêng.
- **ONE-055 PR1 (thực hiện, DATA-CONTRACT §55):** nguồn đọc `google_business` (OAuth client riêng của khách + refresh token người quản lý; Google không cho service account), lưu đánh giá không kèm tên người đánh giá, nội dung che liên hệ; agent `customer_care` soạn nháp trả lời đánh giá (model chỉ thấy số sao trừ khi policy cho `review_comment`). Chủ tự dán trả lời trên Google. PR2 (nếu cần): `outbound.google_review` – đăng trả lời qua `PUT …/reviews/{id}/reply` sau khi chủ duyệt.
- **ONE-066 PR1 (thực hiện, DATA-CONTRACT §61):** hộp thư Messenger. Nguồn đọc `facebook_messenger` (token Page có `pages_messaging`, chỉ GET; Meta cần Advanced Access để đọc tin của người không có vai trò trên Page) → `biz_conversations` (mã hội thoại, PSID để trả lời, giờ tin cuối của khách/Page, tin khách sau lần Page trả lời cuối đã che liên hệ; không tên; xóa sau 30 ngày khách im lặng). Agent `customer_care` soạn `chat_drafts` (nội dung chỉ tới model khi policy có `support_message`; PSID và tên không bao giờ). Gửi: approval `outbound.facebook_message` trên kết nối `facebook_page` sẵn có, chỉ owner duyệt, chỉ **trả lời** trong cửa sổ 24 giờ từ tin cuối của khách (`messaging_type=RESPONSE`, không thẻ tin nhắn, không tiếp thị → không cần sổ đồng ý ONE-052); approval hết hạn trước khi cửa sổ đóng; worker kiểm lại cửa sổ + Page của nguồn = Page của kết nối ngay trước khi gửi; lỗi mơ hồ → `needs_reconciliation`, không gửi lại. Cờ riêng `OUTBOUND_MESSENGER_ENABLED` (mặc định tắt), hạn mức riêng `OUTBOUND_MESSENGER_DAILY_LIMIT` (50). Vẫn không tự gửi theo mẫu (#107 M4). PR2: Zalo OA cùng khung, mặc định tắt, chỉ bật khi có OA gói có API.

### D8. Ngoài phạm vi (giữ mức C hoặc không làm)
- Chạy quảng cáo trả tiền (Facebook/Google Ads): chỉ **đề xuất** ngân sách/nội dung; chủ tự bấm chi tiền trên nền tảng.
- Phát hành hóa đơn điện tử, nộp thuế, bảo hiểm: chỉ chuẩn bị số liệu/bản nháp; kế toán/chủ phát hành bằng phần mềm hóa đơn đã đăng ký (MISA meInvoice, Viettel S-Invoice…).
- Ghi ngược vào phần mềm bán hàng (KiotViet/Sapo: tạo đơn, đổi giá, đổi tồn): **không** ở giai đoạn này; nguồn vẫn chỉ đọc (ADR-0003 D3).
- Tự liên hệ người lạ chưa từng đồng ý (cold email/SMS/Zalo hàng loạt): không làm.
- MCP cho agent: vẫn chưa (ADR-0003 D4).

### D9. Thứ tự làm theo giá trị ra tiền
Nguyên tắc xếp: (1) việc giúp khách hiện có mua lại/thu được tiền sớm nhất, (2) tận dụng khung đã có (kênh duyệt, bộ kết nối), (3) chi phí công cụ thấp, (4) rủi ro pháp lý thấp trước.

| Đợt | Ticket | Phòng ban | Việc | Vì sao trước |
| --- | --- | --- | --- | --- |
| 1 | ONE-046 | Marketing | Kênh đăng **WordPress** có duyệt (bài + hẹn giờ) | Website là tài sản SEO lâu dài, API ổn định, miễn phí, dùng lại khung ONE-042 |
| 1 | ONE-047 | Marketing | Nguồn **Google Search Console** + agent chọn từ khóa từ dữ liệu thật | Chọn đúng từ khóa có lượt tìm thay vì đoán; chỉ đọc, miễn phí |
| 1 | ONE-048 | Sales/Ops/Finance | Nguồn **KiotViet** (rồi Sapo) chỉ đọc | Khách bán lẻ đa số đã dùng phần mềm bán hàng; bỏ bước xuất Excel tay, số liệu mỗi giờ |
| 2 | ONE-049 | Marketing | Kênh đăng **Facebook Page** có duyệt | Kênh bán chính của cửa hàng nhỏ; cần Meta app (xem điểm chốt 3) |
| 2 | ONE-050 | Marketing/Strategy | **Lịch nội dung tháng** + đo hiệu quả bài (UTM, GSC theo trang, Facebook insights, đơn có mã) | Đóng vòng "đăng → đo → sửa"; cần 046, 047, 049 |
| 2 | ONE-051 | Finance | **Tiền về tự ghi nhận** qua SePay/Casso webhook → khớp công nợ khách và hóa đơn ONE | Thu tiền nhanh, bớt đối soát tay; chỉ đọc |
| 3 | ONE-052 | CSKH/Marketing | **Sổ đồng ý nhận tin** + hủy nhận một chạm | Điều kiện pháp lý cho gửi hàng loạt (D6) |
| 3 | ONE-053 | CSKH/Marketing | **Email chăm sóc hàng loạt** qua Brevo theo phân khúc, duyệt từng thư mẫu + danh sách | Mua lại từ khách cũ, chi phí thấp; cần 052 |
| 3 | ONE-043 | CSKH | **Zalo OA** tin tư vấn có duyệt (khi chủ có OA gói có API) | Kênh khách VN dùng nhiều nhất; phụ thuộc gói OA |
| 4 | ONE-054 | CSKH | Agent **Customer Care** riêng + hộp thư đến (Zalo/Facebook/email) + câu trả lời mẫu | Giảm thời gian trả lời; cần kênh nhận |
| 4 | ONE-055 | CSKH/Marketing | **Google Business Profile**: đọc đánh giá, soạn trả lời chờ duyệt | Uy tín địa phương; API cần Google cấp quyền (mất vài ngày) |
| 4 | ONE-056 | CEO/Auditor | **Bảng điều hành tuần**: CEO gom KPI mọi phòng, Auditor kiểm số và cờ | Chủ nhìn một trang thay vì 11 báo cáo  PR1 (DATA-CONTRACT §56): bảng do code tính + kiểm số, 3 việc nên làm theo luật; không gọi model |
| 2 | ONE-059 | Engineering | **Runner CLI nội bộ** (`one-runner`, container, chỉ đọc) cho 3 việc: evals đêm, tóm tắt log lỗi, kiểm sao lưu | Bớt việc vận hành tay; rẻ; theo D10 |
| 4 | ONE-060 | Engineering | ModelGateway nhận **model local kiểu OpenAI-compatible** + bộ eval tiếng Việt việc đơn giản | Chuẩn bị máy chủ AI riêng, đo trước khi mua. PR1 (DATA-CONTRACT §60): khóa `local:openai-compatible`, chỉ máy mạng nội bộ, preset eval `vi-simple`; chạy thật khi có máy |
| 5 | ONE-057 | Sales (của ONE) | **Phễu khách tiềm năng** cho chính ONE: form website, nguồn lead, trạng thái, soạn tiếp cận chờ duyệt | ONE tự tìm khách cho chính mình (mục tiêu dự án)  PR1 (DATA-CONTRACT §57): bảng lead + form công khai + phễu; PR2: agent soạn tiếp cận chờ duyệt (sau khi chốt gói/giá) |
| 5 | ONE-058 | Finance | Bản nháp **hóa đơn điện tử** xuất file cho phần mềm hóa đơn (mức C) | Bớt nhập tay; phát hành vẫn do người làm. PR1 (DATA-CONTRACT §58): file Excel nháp từ hóa đơn sổ cái ONE, thuế suất do owner chọn mỗi lần xuất, ghi ký hiệu-số sau phát hành; hóa đơn cho tổ chức khách (Thành Đức...) để PR sau |

Mỗi ticket có issue riêng, writer Claude, review độc lập, phần lớn thuộc ngoại lệ E2 (luồng dữ liệu ra ngoài, secret). Ticket mở kênh gửi thật nào cũng **mặc định tắt**; bật thật là việc vận hành Founder tự làm.

### D10. Việc nội bộ lặp lại giao cho CLI chạy không người (Claude Code / Codex CLI), rồi tiến tới model chạy tại chỗ
Founder (08/12/2026): tận dụng Codex CLI / Claude Code trên máy chủ cho việc nội bộ lặp đi lặp lại, ít cần phân tích; hướng tới máy chủ AI riêng.

**Việc hợp với CLI** (đầu vào cố định, đầu ra là file/báo cáo nội bộ, sai thì không mất tiền):
- Chạy bộ đánh giá agent (ONE-027) hằng đêm và tóm tắt cái gì tụt điểm.
- Đọc log worker/sync/API 24 giờ qua, gom lỗi theo loại, viết bản tóm tắt cho agent Engineering.
- Kiểm vận hành: sao lưu DB đêm qua có chạy và khôi phục thử được không, dung lượng đĩa, chứng chỉ sắp hết hạn, nguồn dữ liệu nào ngừng đồng bộ.
- Việc giấy tờ trong repo: soạn nháp issue/ticket từ báo cáo Engineering, cập nhật bảng BACKLOG, kiểm link tài liệu chết.

**Không giao cho CLI**: mọi thứ chạm dữ liệu khách của khách, bí mật production, gửi/đăng ra ngoài, chi tiền, deploy, merge, sửa code trên máy production. Bản nháp nội dung cho khách vẫn đi qua agent ONE (có ngân sách, bộ lọc, approval), không qua CLI.

**Cách gọi an toàn** (bắt buộc cho mọi lần chạy):
- User Linux riêng `one-runner`: không sudo, **không thuộc nhóm `docker`** (nhóm docker tương đương root), không đọc được thư mục và `.env` của ONE hay app khác trên máy.
- Chạy trong container riêng (không mount Docker socket), trần RAM/CPU (ví dụ 1,5 GB, 1 CPU), thời gian tối đa, mạng chỉ ra `api.anthropic.com`, `api.openai.com`, `github.com`.
- Thư mục làm việc là một bản clone/worktree riêng; mặc định **chỉ đọc**: `claude --bare -p ... --permission-mode dontAsk --allowedTools "Read,Grep,Bash(pytest *)" --max-budget-usd <trần>`; `codex exec` (mặc định sandbox read-only). Chỉ việc giấy tờ mới được `--sandbox workspace-write` / `acceptEdits`, và chỉ trên nhánh riêng, không bao giờ push `main`.
- Khóa API **riêng cho runner**, đặt trần chi tiêu tháng ở nhà cung cấp; không dùng khóa model production của ONE; token GitHub fine-grained chỉ đọc (hoặc chỉ tạo issue). Dùng `--bare` để không tự nạp hook/MCP từ repo (tránh repo bị cài lệnh chạy ngầm).
- Kết quả trả về dạng JSON có schema (`--output-format json --json-schema`, `codex exec --output-schema`), ONE nhập như một báo cáo nội bộ; chi phí từng lần (`total_cost_usd`) ghi vào sổ chi phí AI của ONE.
- Lịch chạy bằng systemd timer có timeout; chạy lỗi 3 lần liên tiếp → dừng, báo chủ.
- Dùng khóa API trả theo lượng, không dùng gói thuê bao cá nhân cho việc tự động (điều khoản và hạn mức của gói thuê bao không dành cho chạy máy).

**ONE-059 PR1 (đã làm, đáp ứng M1 phần script):** `infra/ops/one_ops.py` chạy bằng **unit systemd root** với mã cố định (chép vào `/usr/local/lib/one-ops`, không chạy từ repo), `MemoryMax`, `TimeoutStartSec`, IO idle. Sao lưu `pg_dump -Fc`, khôi phục thử vào DB tạm rồi xóa, log che thành số đếm theo mã trong danh sách cho phép; JSON đầu ra chỉ có số/mã/đạt-không đạt, `validate_report` chặn chuỗi khác. Evals model giả chạy trong project compose riêng: **Postgres riêng trên tmpfs, mạng `internal`, không khóa model** (M2 phần evals). Phần CLI (user `one-runner`, rootless Podman, proxy egress allowlist) làm ở PR2 và chỉ đọc file JSON này. Hướng dẫn: `docs/automation/OPS-NIGHTLY.md`.

**ONE-059 PR2 – Founder chọn 09/12/2026 (thay điểm 6 phần CLI trên Z2):** agent Engineering của **tổ chức ONE** đọc `latest.json` (worker mount chỉ đọc `/ops`, `ops_report.py` kiểm lại, chỉ số `ops.*`), báo cáo trên web, chi phí vào sổ chi phí AI sẵn có. **Không cài CLI trên Z2** lúc này; CLI không người (user `one-runner`, không quyền ghi repo, không nhóm docker) để dành khi có máy chạy riêng hoặc model tại chỗ (ONE-060).

**Chạy trên Z2 hay máy riêng — cân nhắc lại:** trước đây khuyên không chạy agent viết code trên Z2. Giữ nguyên với việc **ghi code**. Việc **chỉ đọc** theo cách gọi trên chạy được trên Z2, nhưng rủi ro còn lại:
1. Z2 có 16 GB RAM và đang chạy app Thành Đức + Postgres + ONE; mỗi phiên CLI kèm chạy test có thể chiếm 1–2 GB → app chậm giờ cao điểm. Chỉ chạy ban đêm, một phiên một lúc, có trần RAM.
2. Log và dữ liệu đưa cho CLI có thể chứa câu lừa (prompt injection) khiến CLI chạy lệnh lạ; chặn bằng chỉ-đọc, danh sách lệnh cho phép và container không mạng nội bộ.
3. Lỗi cấu hình quyền (lỡ thêm vào nhóm docker, lỡ mount thư mục app) là mở toàn bộ máy production.
*Đã chốt (điểm 6):* chạy thử trên Z2 theo đúng giới hạn trên cho 3 việc đầu (evals, tóm tắt log, kiểm sao lưu) trong 2 tuần; nếu thấy hữu ích thì chuyển sang **một máy chạy riêng** (mini PC hoặc VPS nhỏ 4–8 GB) để Z2 chỉ còn chạy ứng dụng.

**Lộ trình sang model chạy tại chỗ (máy chủ AI riêng):**
- *Bước 1 – mở cửa trong code:* ModelGateway thêm nhà cung cấp kiểu "OpenAI-compatible" (Ollama, vLLM, llama.cpp server). Mọi guard hiện có giữ nguyên (ngân sách tính theo giờ máy thay vì token, lọc output, không tool ngoài).
- *Bước 2 – đo trước khi mua:* thêm bộ đánh giá tiếng Việt cho các việc đơn giản (phân loại tin khách, tóm tắt log, trích số từ văn bản, viết lại câu) vào ONE-027; chạy thử model mở cỡ nhỏ (4–12B, ví dụ Gemma 4 E4B/12B, Qwen3 cỡ 8B, lượng tử hóa 4-bit) trên máy có GPU sẵn có. Chỉ chuyển một việc sang local khi điểm đạt ngưỡng ngang model API rẻ đang dùng cho việc đó.
- *Bước 3 – máy chủ AI riêng (mức C, Founder duyệt chi):* khi đủ việc đạt ngưỡng và chi phí API cho các việc đó vượt khấu hao máy. Cấu hình định hướng: GPU 24–32 GB VRAM để chạy model 27–31B lượng tử hóa (ví dụ Qwen3.6-27B, Gemma 4 31B), RAM 64 GB, **tách khỏi Z2**. Việc cần suy luận sâu (Strategy, CEO, Auditor, review code) vẫn dùng model API.
- Z2 (16 GB, không GPU) **không** nên chạy model local cùng app: model 4B chạy CPU chậm và chiếm RAM của app.

## Điểm chốt (Founder đồng ý cả 7 theo đề xuất, 08/12/2026 22:58 giờ VN)
1. **Lưu liên hệ khách có đồng ý** (D6): cho phép bảng `contact_consents` lưu email/SĐT đã mã hóa, chỉ dùng cho khách đã đồng ý. Thay điểm chốt 1 của ADR-0003. *Đã chốt theo đề xuất: đồng ý, làm ở ONE-052.*
2. **Email hàng loạt** (D6, ONE-053): mở rộng ADR-0005 từ "một approval một thư" sang "một approval = một nội dung + một danh sách đã lọc đồng ý (tối đa N người, xem trước toàn bộ danh sách)", qua Brevo API có idempotency. *Đã chốt theo đề xuất: đồng ý, N mặc định 200/lô, hạn mức ngày giữ riêng.*
3. **Facebook**: Meta yêu cầu app có quyền `pages_manage_posts`. Hai cách: (a) mỗi khách tự tạo app Meta của mình ở chế độ dùng riêng (nhanh, không cần Meta duyệt, mỗi khách mất ~30 phút thiết lập); (b) một app Office AI ONE chung qua App Review + xác minh doanh nghiệp (mất nhiều tuần, cần pháp nhân). *Đã chốt theo đề xuất: (a) cho Thành Đức và 5 khách đầu, (b) khi có ≥ 5 khách trả tiền.*
4. **Chi phí công cụ trả phí** (mức C, chủ tự mua): Zalo OA gói Tăng trưởng 2,5 triệu/năm (gói thấp hơn không có API); SePay/Casso theo gói; Brevo có gói miễn phí giới hạn thư/ngày. *Đã chốt theo đề xuất: chưa mua gì cho tới khi tới ticket cần; mỗi khoản Founder duyệt riêng.*
5. **Tách Customer Care thành agent thứ 12** (D7). *Đã chốt theo đề xuất: đồng ý, làm ở ONE-054.*
6. **CLI nội bộ** (D10): chạy thử trên Z2 với user riêng, chỉ đọc, ban đêm, 3 việc đầu; sau 2 tuần quyết định có chuyển sang máy riêng. *Đã chốt theo đề xuất: đồng ý thử trên Z2; không cho CLI ghi code trên Z2.*
7. **Thứ tự** D9. *Đã chốt theo đề xuất: làm đợt 1 (ONE-046, 047, 048) ngay sau khi ADR được duyệt.*

## Phương án đã cân nhắc
- **Dùng nền tảng tự động hóa có sẵn (n8n, Zapier, Make) làm lớp kết nối:** nhanh có kết nối, nhưng bí mật khách nằm ở hệ thống thứ ba, khó áp RLS/approval/hạn mức/audit của ONE, khó bán như một sản phẩm. Có thể dùng n8n tự host làm *công cụ thử nghiệm* cho Founder, không làm đường chính.
- **Cho agent gọi API ngoài trực tiếp qua tool/MCP:** linh hoạt nhưng mở đường ra ngoài khó kiểm, trái ADR-0003 D4. Giữ mô hình "sync đọc vào bảng chuẩn, worker gửi theo approval".
- **Duyệt cả lịch nội dung tháng một lần:** tiện nhưng chủ dễ bấm duyệt mà không đọc 30 bài. Giữ mỗi bài một approval, có nút chọn nhiều.
- **Ghi ngược vào KiotViet/Sapo (tạo đơn, đổi giá):** giá trị cao nhưng sai là mất tiền thật; để sau khi các kênh đọc và gửi đã ổn, qua ADR riêng.

## Hệ quả
- Marketing, Sales/CSKH, Finance có đường đi trọn vòng: lấy dữ liệu thật → soạn → chủ duyệt → đăng/gửi → đo → điều chỉnh.
- Số kênh ra ngoài tăng từ 1 lên 5–6: bề mặt rủi ro lớn hơn; bù bằng một khung kênh chung (D2), bí mật tách theo tiến trình (D3), mặc định tắt và hạn mức từng kênh.
- Bắt đầu lưu dữ liệu liên hệ cá nhân (nếu Founder chốt điểm 1): phải có chính sách quyền riêng tư cho khách của khách, quy trình xóa theo yêu cầu, và nhật ký đồng ý.
- Rollback từng phần: tắt biến môi trường của kênh/nguồn; không đụng dữ liệu cũ.

## Nguồn tham khảo (kiểm 08/12/2026)
- Google Search Console API `searchanalytics.query`: https://developers.google.com/webmaster-tools/v1/searchanalytics/query
- Facebook Pages API, đăng bài: https://developers.facebook.com/documentation/pages-api/posts
- WordPress Application Passwords: https://developer.wordpress.org/rest-api/using-the-rest-api/application-passwords/
- Gói Zalo OA và API từ 01/06/2026: https://quasa.io/vi/media/chon-goi-zalo-oa-the-nao-khi-api-chi-mo-tu-tang-truong
- KiotViet webhook (chữ ký HMAC): https://www.kiotviet.vn/huong-dan-su-dung-kiotviet/hotel-ket-noi-api/thiet-lap-webhook/
- SePay webhook: https://developer.sepay.vn/en · Casso webhook: https://developer.casso.vn/webhook/thiet-lap-webhook-thu-cong
- Gmail sender guidelines: https://support.google.com/mail/answer/14229414
- Luật BVDLCN và tiếp thị: https://voh.com.vn/phap-luat/co-duoc-su-dung-du-lieu-khach-hang-de-quang-cao-tiep-thi-lai-khong-645977.html
- Claude Code chạy không người (`claude -p`, `--bare`, `dontAsk`): https://code.claude.com/docs/en/headless
- Codex CLI `codex exec` (mặc định sandbox chỉ đọc): https://learn.chatgpt.com/docs/non-interactive-mode
- Model mở chạy local 2026 (Qwen3.6, Gemma 4): https://gearvn.com/blogs/cong-nghe/model-ai-local
- Google Business Profile API (truy cập phải xin): https://developers.google.com/my-business/content/faq

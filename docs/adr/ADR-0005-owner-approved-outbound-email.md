# ADR-0005 — Gửi email ra ngoài có chủ duyệt

- Trạng thái: Có hiệu lực (ONE-042). D9 thêm bởi ONE-147 (sửa luật E1), có hiệu lực khi Founder duyệt PR đó đúng head SHA và merge. Founder đã chốt các điểm D2, D4, D5, D7 ngày 08/12/2026 22:26 (giờ VN) qua kênh dự án.
- Ngày: 08/12/2026 · Ticket: ONE-042
- Liên quan: ADR-0001 (cách ly tenant), ADR-0003 điểm 1 (không lưu email/điện thoại khách trong dữ liệu kinh doanh v1), ONE-005/007 (approvals, outbound_actions, worker gửi), `docs/GOVERNANCE.md` (gửi thật và secret cần Founder duyệt), `docs/DATA-CONTRACT.md` §43

## Bối cảnh
Đến ONE-041, agent Sales/CSKH và Marketing chỉ soạn bản nháp; chủ phải tự copy đi gửi. Hệ thống đã có khung an toàn cho việc gửi ra ngoài từ ONE-005/007: approval gắn hash nội dung và policy, bảng `outbound_actions` có khóa claim, lease, `execution_key`, trạng thái `needs_reconciliation`, và worker chỉ chạy kênh giả. Đây là thay đổi rủi ro cao nhất từ trước tới nay: lần đầu dữ liệu đi ra ngoài hệ thống tới người thật.

## Quyết định

### D1. Luồng: bản nháp → chủ chuẩn bị → chủ duyệt → worker gửi
1. Admin/owner mở báo cáo Sales/CSKH hoặc Marketing, chọn một bản nháp, **gõ email người nhận** và sửa tiêu đề/nội dung: `POST /org/outbound/prepare`.
2. API tạo approval `outbound.email` (hết hạn sau 24 giờ), người đề xuất là **agent viết báo cáo** (`requested_by_type=agent`), payload `{to, subject, body, source{report_id, draft_index, kind}}`. Người bấm chuẩn bị được ghi ở audit `outbound.prepare`. Nhờ đó một công ty một người vẫn tách được "agent đề xuất / người duyệt" mà CHECK `decided_by <> requested_by` đòi hỏi.
3. Chủ duyệt trên trang Chờ duyệt (thấy đủ người nhận, tiêu đề, nội dung) → một dòng `outbound_actions` chờ gửi.
4. Worker gửi khi kênh email bật; trang **Gửi đi** cho xem kết quả.
Không có nút "gửi ngay", không gửi hàng loạt; mỗi approval là một thư cho một người.
`POST /org/approvals` không nhận `outbound.*` (403, ONE-061): bước 1–2 là đường duy nhất người dùng tạo được approval gửi đi.

### D2. Chỉ owner duyệt việc gửi ra ngoài
`POST /org/approvals/{id}/decide` với mọi `outbound.*` cần vai trò **owner** (admin chỉ chuẩn bị). Khi duyệt, API kiểm lại payload (D3), hạn mức (D4) và chống trùng; sai → 409, approval vẫn chờ. Từ chối không cần payload hợp lệ.

### D3. Thư tối giản, kiểm ở ba chỗ
Một người nhận, văn bản thuần UTF-8, không đính kèm, không CC/BCC, không HTML; tiêu đề ≤ 150 ký tự một dòng, nội dung 1–5.000 ký tự; không ký tự điều khiển (chặn chèn header). Payload chỉ có các khóa `to, subject, body, source`. Kiểm khi chuẩn bị, khi duyệt và ngay trước khi gửi (`outbound_email.check_payload`). Approval gắn hash nội dung: sửa sau khi duyệt là mất hiệu lực (ONE-005).

### D4. Hạn mức và chống trùng
- Tối đa `OUTBOUND_DAILY_LIMIT` thư được duyệt mỗi ngày (giờ VN) cho mỗi tổ chức, mặc định **30**, trần 500, 0 = khóa hẳn; kiểm khi duyệt dưới khóa advisory theo tổ chức (hai lần duyệt cùng lúc không vượt được).
- Không tạo yêu cầu thứ hai giống hệt khi yêu cầu cũ còn chờ; không duyệt một thư giống hệt (cùng hash) đã duyệt trong 24 giờ.
- Một thư không bao giờ bị gửi tự động lần hai (D6), nên số thư thật đi ra ≤ số lần duyệt.

### D5. Kênh email: SMTP chung, mặc định tắt
- Worker bật kênh thật khi `OUTBOUND_EMAIL_ENABLED=1` và đủ `SMTP_HOST`, `SMTP_PORT` (465 TLS hoặc 587 STARTTLS bắt buộc), `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`. Dùng được Gmail của cửa hàng (mật khẩu ứng dụng) hoặc Brevo SMTP. Cấu hình thiếu/sai → không bật kênh nào, ghi log lỗi (không lộ mật khẩu).
- Kênh thật thay hoàn toàn kênh giả: khi bật, `OUTBOUND_FAKE_HANDLER` bị bỏ qua để không có thư nào bị đánh dấu "đã gửi" giả.
- Mật khẩu SMTP chỉ nằm trong môi trường của worker (không vào API, web, DB, audit, log). Kết nối chỉ tới địa chỉ IP công khai đã kiểm (`egress.resolve_public`), chứng chỉ TLS được xác minh theo tên máy.
- Bật kênh thật và đặt mật khẩu là hành động vận hành Founder tự làm trên Z2 (GOVERNANCE: gửi thật, secret).

### D6. Lỗi mơ hồ không bao giờ gửi lại
SMTP không có khóa idempotency hay tra cứu, nên kênh chạy chế độ `no_lookup`:
- Lỗi **trước** khi trao nội dung (kết nối, TLS, đăng nhập, người gửi/nhận bị từ chối, DATA bị từ chối rõ ràng) → `failed` kèm mã ngắn; không tự thử lại.
- Lỗi **trong/sau** khi trao nội dung (mất kết nối, hết giờ, mã trả lời lạ) → `needs_reconciliation` / `delivery_unknown`; worker **không gửi lại**. Chủ kiểm hộp thư Đã gửi rồi bấm "đã gửi" hoặc "không gửi được" (`POST /org/outbound/{id}/reconcile`, owner, có audit). Muốn gửi lại thì chuẩn bị và duyệt lại.
- `Message-ID` = `execution_key` để chủ hoặc máy chủ nhận đối chiếu.

### D7. Zalo để sau
Tin tư vấn Zalo OA chỉ gửi được cho người đã quan tâm OA và tương tác trong 7 ngày (theo user_id của OA); gửi theo số điện thoại phải dùng ZNS (mẫu duyệt trước, có phí). ONE-042 giữ Zalo ở kênh giả/tắt; ONE-043 làm khi Founder có OA đã xác thực.

### D8. Dữ liệu và quyền xem
- Email người nhận chỉ nằm trong payload approval (RLS theo tổ chức). Payload `outbound.*` chỉ admin+ đọc; viewer/operator thấy `{"hidden": true}`. ADR-0003 điểm 1 giữ nguyên: dữ liệu kinh doanh vẫn không lưu email/điện thoại khách.
- Audit `outbound.prepare` (id báo cáo, số thứ tự bản nháp, có sửa không, độ dài), `approval.decide`, `outbound.claim/result`, `outbound.reconcile`: **không** có địa chỉ hay nội dung thư.

### D9. Ngoại lệ: gửi theo quy tắc tự quyền A+ (ONE-147, sửa luật E1)
D1 "mỗi approval là một thư, chủ duyệt từng thư" giữ nguyên cho mọi tin, **trừ** tin thuộc một quy tắc tự quyền theo GOVERNANCE mục "Gửi theo quy tắc tự quyền (A+)" và ADR-0007 D5. Với tin đó:
- Owner duyệt **quy tắc** (approval loại `autonomy.rule`, hash toàn bộ quy tắc gồm hash mẫu, phân khúc, kênh, hạn mức, khung giờ, hạn hiệu lực ≤ 30 ngày) thay cho duyệt từng thư.
- Mỗi tin vẫn đi qua `outbound_actions` với approval kỹ thuật do quy tắc cấp (`requested_by_type=agent`, `decided_by_type=rule`, ghi id quy tắc), hash nội dung, kiểm payload D3 ở ba chỗ, hạn mức D4 (hạn mức của quy tắc nằm **trong** hạn mức ngày của tổ chức, không cộng thêm), chống trùng, D6 không gửi lại khi lỗi mơ hồ.
- Nội dung chỉ là mẫu điền bằng code; payload có `template_hash` và các giá trị điền, worker dựng lại tin từ mẫu và so hash trước khi gửi.
- Cầu dao, danh sách "không bao giờ tự gửi" và ngoại lệ khách hỏi mới theo GOVERNANCE.
- D7 (Zalo) cập nhật: Founder chọn ngày 12/12/2026 17:36 (giờ VN) Zalo OA + ZNS là kênh tự gửi; code kênh ZNS làm khi có OA đã xác thực và mẫu được Zalo duyệt.
- Chưa có code: phần này là luật cho phép. Code (ADR-0007 C12) phải qua review độc lập như mọi thay đổi gửi ra ngoài, mặc định tắt.

## Phương án đã cân nhắc
- **Nhà cung cấp có API + idempotency (Brevo API, Resend):** an toàn hơn khi lỗi mơ hồ (gửi lại an toàn), nhưng thêm phụ thuộc và tài khoản mới. Để sau; khung `delivery_mode=idempotent` đã sẵn.
- **Người chuẩn bị là người đề xuất (`requested_by_type=user`):** đúng nghĩa đen hơn nhưng owner duy nhất không tự duyệt được, công ty một người bị kẹt. Chọn agent làm người đề xuất + audit người chuẩn bị + chỉ owner duyệt.
- **Lưu email khách trong biz_customers:** trái ADR-0003 điểm 1; người nhận nhập tay từng lần là đủ cho quy mô hiện tại.
- **Kiểm hạn mức khi gửi thay vì khi duyệt:** phức tạp hơn và thư đã duyệt có thể kẹt không rõ lý do; kiểm khi duyệt cho chủ biết ngay.

## Hệ quả
- Chủ gửi được email thật từ bản nháp của agent sau khi tự đọc và duyệt; mọi bước có audit.
- Admin không còn duyệt được `outbound.*` (trước đây được); test ONE-005/007 đổi sang owner duyệt.
- Rủi ro còn lại: chủ duyệt nhầm nội dung/người nhận (con người chịu trách nhiệm); tài khoản SMTP bị lộ trên máy chủ (chỉ worker có); thư `pending` có approval đã hết hạn nằm lại trong hàng đợi (không gửi, như trước).
- Rollback: đặt `OUTBOUND_EMAIL_ENABLED=0` rồi khởi động lại worker; không có migration.

# ADR-0009 — Phân vai ONE và các app phòng ban: mỗi dữ liệu một nơi gốc, mỗi quyết định một nơi, mỗi kênh một app

- Trạng thái: **Founder đồng ý nội dung** trên thẻ quyết định trong kênh dự án ngày 20/12/2026 lúc 08:15 (giờ VN): "Chốt, dọn lần lượt 1→7". Có hiệu lực khi PR merge sau review độc lập PASS.
- **Thay một phần bởi ADR-0010** (29/12/2026): luật D2.2 và các dòng ở D1, D3, D4 nói ONE quyết còn app chỉ thực thi không còn hiệu lực. D2.1 và D2.3 giữ nguyên.
- Ngày: 20/12/2026 · Ticket: ONE-201 (tài liệu) · Triển khai: các PR ở mục D5
- Liên quan: ADR-0003 (dữ liệu chung + bộ kết nối), ADR-0006 (tự động hóa phòng ban), ADR-0007 (công ty tự vận hành, Việc), ONE-114 (App kết nối), ONE-121 (giao việc cho app), ONE-153 (Gửi qua Zalo nhờ app), ONE-158 (bản tin sáng), ONE-160 (đánh giá Google), ONE-161 (công tắc Tin gửi đi)

## Bối cảnh
Khách đầu tiên của ONE chạy song song hai app riêng của chính họ:

- **App bán hàng/vận hành** (trong tài liệu này gọi là *app QL*): đơn, kho, phiếu sửa, thu chi, công nợ, chấm công, KPI, hoa hồng, lương, Zalo Bot, Zalo OA/ZNS. ONE đọc qua cổng chỉ đọc `/one/v1` (ONE-123) và gửi việc qua App kết nối.
- **App marketing** (*app MKT*): soạn và đăng bài web/Facebook/Google/YouTube/TikTok/Zalo OA, trả lời bình luận và Messenger, chiến dịch, đánh giá Google, email Brevo, số liệu kênh.

Hai app có trước ONE nên nhiều việc bị làm ở hai, ba nơi. Từ 11/12 đến 19/12 đã chốt từng chỗ một (khách hỏi, nhắc nợ/nhắc mực, bản tin sáng, Messenger, đánh giá Google, chiến dịch), nhưng chưa có một luật chung, nên mỗi tính năng mới lại phải hỏi "ai làm". ADR này ghi luật chung và danh sách chỗ còn chồng.

ADR áp dụng cho mọi khách có app riêng nối vào ONE, không riêng khách đầu tiên. Khách không có app riêng dùng các bộ kết nối của ONE như cũ (ADR-0006).

## Quyết định

### D1. Vai của từng bên

| Bên | Vai | Làm | Không làm |
| --- | --- | --- | --- |
| **ONE** | Bộ não | Mục tiêu, kế hoạch tháng/tuần/ngày; quyết định liên hệ khách nào, lúc nào, bằng loại tin gì; mở và giao Việc; duyệt; chỉ tiêu và KPI; báo cáo điều hành (Hôm nay, bảng tuần, bản tin sáng); tiền của chính ONE | Không tự gửi tin cho khách khi khách có app giữ kênh; không giữ bản gốc dữ liệu nghiệp vụ; không tính lại theo công thức riêng một con số mà app đã là nguồn gốc |
| **App QL** | Sổ gốc nghiệp vụ + kênh Zalo | Đơn, kho, phiếu sửa, báo thu, công nợ, chi phí, chấm công, lương, hoa hồng, lãi ròng; gửi Zalo/ZNS theo lệnh ONE; tự động hóa nội bộ trong app (điều phối thợ, nhắc hẹn, nhắc chấm công) | Không tự quyết nhắc khách khi đã nối ONE (cờ "ONE quyết"); không tự đặt chỉ tiêu riêng cho phần ONE đã chia |
| **App MKT** | Xưởng nội dung + kênh công khai | Soạn, đăng bài và video mọi kênh công khai; trả lời bình luận, Messenger; chạy chiến dịch ONE giao; đăng trả lời đánh giá Google ONE đã duyệt; gửi email hàng loạt; đo số liệu từng kênh và báo về ONE | Không giữ khách hỏi; không tự đặt mục tiêu; không là nơi duyệt thứ hai cho việc ONE đã duyệt |

### D2. Ba luật
1. **Mỗi loại dữ liệu chỉ có một nơi gốc.** Nơi khác chỉ đọc lại (qua API có khóa), không sửa, không tính lại khác đi.
2. **Mỗi quyết định chỉ một nơi ra.** Quyết định thuộc ONE thì app chỉ thực thi; app không có nút làm cùng việc đó theo đường riêng khi đã nối ONE.
3. **Mỗi kênh gửi chỉ một app phụ trách.** Zalo cá nhân, Zalo OA, ZNS: app QL. Web, Facebook (bài, bình luận, Messenger), Google, YouTube, TikTok, email hàng loạt: app MKT. ONE chỉ gửi trực tiếp khi tổ chức không có app giữ kênh đó.

Khi một app chưa nối ONE, app chạy như cũ. Mọi chỗ "tắt đường riêng" trong app đều phải có điều kiện "đã nối ONE" (như `TD_ONE_QUYET_NHAC`, hay trang Khách hỏi của app MKT ẩn khi có `ONE_FEED_KEY`).

### D3. Đã rõ trước ADR này (giữ nguyên)

| Việc | Quyết | Gốc / thực thi | Chốt |
| --- | --- | --- | --- |
| Khách hỏi | ONE | Chỉ ghi ở ONE; app QL (Zalo người lạ) và app MKT (bình luận hỏi giá) đẩy vào ONE | 11/12, ONE-113/126/127 |
| Nhắc nợ, nhắc mực, mời mua lại | ONE | App QL gửi Zalo theo hàng chờ ONE | 13–14/12, ONE-153/154 |
| Bản tin sáng | ONE | App QL gửi chữ của ONE | 14/12, ONE-158 |
| Công tắc từng loại tin | ONE | App hỏi trước khi gửi | 15/12, ONE-161 |
| Messenger | App MKT | App MKT trả lời; ONE không gửi Messenger | 15/12 |
| Chiến dịch, lịch nội dung | ONE giao | App MKT làm và báo kết quả | 12/12 và 19/12, ONE-121/181–184 |
| Trả lời đánh giá Google | ONE duyệt | App MKT giữ kết nối Google, đăng câu đã duyệt | 15/12, ONE-160 |

### D4. Còn chồng và cách dọn (thứ tự Founder chốt)

| # | Chỗ chồng | Hiện trạng (code `main` 20/12) | Cách dọn |
| --- | --- | --- | --- |
| 1 | Chỉ tiêu nhân viên bán hàng | ONE chia chỉ tiêu doanh thu/đơn/doanh thu khách cũ đến từng người (ONE-120, `staff_targets`); app QL có bảng `kpi_targets` riêng (`kd_doanh_thu`…) do giám đốc nhập tay. Hai con số cho cùng một người, không bên nào biết bên kia | ONE là nơi đặt chỉ tiêu bán hàng. App QL lấy chỉ tiêu ONE đã chia (ghép người theo mã người bán = mã nhân viên của app) ghi vào `kpi_targets`, khóa sửa tay các ô đó khi đã nối ONE. Chỉ tiêu thợ, điều phối, kho, kế toán vẫn đặt ở app QL (ONE chưa có số đo cho các vai này). Hoa hồng và lương vẫn tính ở app QL |
| 2 | Lãi và tài chính | App QL có lãi gộp và lãi ròng tháng (trừ lương, chi phí, hàng hủy, kiểm kê). ONE tính `profit` (doanh thu − phí sàn − giá vốn, ONE-171) từ đơn đã đồng bộ, không có lương và chi phí. Hai con số "lãi" khác nhau | Khi tổ chức có app QL: ONE đọc lãi gộp/lãi ròng tháng từ app (cổng `/one/v1` thêm đường chỉ đọc), hiện con số đó và ghi rõ nguồn; `profit` của ONE chỉ dùng cho khách bán sàn không có app (ONE-205, DATA-CONTRACT §133) |
| 3 | "Nhân viên AI" | App QL có Nhân viên AI (điều phối thợ, nhắc hẹn, nhắc chấm công, soát lương; chỉ nhắn nội bộ). ONE có "AI làm thay" (soạn tin cho khách theo Việc) | Không trùng việc, chỉ trùng tên. Ranh giới: AI của ONE làm việc với khách và quyết định kinh doanh (theo Việc); AI của app QL chỉ tự động hóa thao tác nội bộ trong app. Không thêm AI nhắn khách ở app QL ngoài hàng chờ ONE. Đổi tiêu đề trang trên ONE thành "AI làm thay (việc với khách)" (ONE-202; menu giữ chữ ngắn) |
| 4 | Đánh giá Google | ONE-160 đã chốt duyệt ở ONE, app MKT đăng. App MKT vẫn còn trang cũ "Trả lời đánh giá" (dán đánh giá, AI soạn, chép tay) | Ẩn trang cũ ở app MKT khi đã nối ONE quyền đánh giá, giống trang Khách hỏi |
| 5 | Email hàng loạt | ONE có Brevo (ONE-053, chủ duyệt, sổ đồng ý); app MKT cũng có kênh Email Brevo riêng | Theo D2.3, email hàng loạt thuộc app MKT. ONE không gửi Brevo khi tổ chức có app nối quyền email; ONE giao chiến dịch email qua `briefs` và nhận số liệu về. Sổ đồng ý của ONE vẫn là nơi ghi đồng ý/từ chối |
| 6 | Bảng điều hành | App MKT có Điều hành, trợ lý phân tích tuần; app QL có Tổng quan; ONE có Hôm nay, bảng tuần, bản tin sáng | Chủ chỉ cần xem ONE. App giữ trang số liệu chi tiết của mình cho người làm. Trợ lý phân tích tuần của app MKT gửi kết luận về ONE (kết quả) thay vì là bảng điều hành thứ hai (ONE-206, DATA-CONTRACT §134) |
| 7 | Duyệt ở hai nơi | Việc chờ của app MKT đã thành Việc ONE (ONE-114) nhưng phải mở app để bấm duyệt | Trước mắt giữ link sang app. Bước sau: nút duyệt trên ONE gửi lệnh về app (cùng mẫu take/report như ONE-160) (ONE-207, DATA-CONTRACT §135) |

Ngoài 7 chỗ trên: bộ kết nối WordPress, Google Business Profile, lịch nội dung, Facebook (đăng bài **và trả lời Messenger**, ONE-066) của ONE (ADR-0006) **giữ lại** cho khách không có app MKT; với tổ chức có app MKT thì không bật. Từ ONE-203, app giữ quyền `channels.public` thì code ONE tự từ chối tạo và gửi ở các kênh này (DATA-CONTRACT §131), không chỉ dựa vào biến môi trường.

### D5. Triển khai
Mỗi chỗ một ticket riêng, làm lần lượt 1 → 7, theo quy trình thường (review độc lập, CI, mục E2 GOVERNANCE). PR ở repo app cần Founder duyệt merge như trước. Chỗ 3 và 6 chủ yếu là chữ và tài liệu.

## Hệ quả
- Một tính năng mới phải trả lời được ba câu trước khi code: dữ liệu gốc ở đâu, ai quyết, kênh nào gửi. Câu trả lời trái D1–D2 cần ADR mới.
- App QL và app MKT không mất tính năng khi chưa nối ONE.
- Khi bán ONE cho khách có app riêng khác, bảng D1 là mẫu để hỏi khách lúc mở tổ chức (ONBOARDING).

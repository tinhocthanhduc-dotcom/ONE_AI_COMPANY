# ADR-0007 — Từ bộ công cụ thành công ty tự vận hành: mô hình điều hành, "Việc" theo quy trình, tự quyền theo rủi ro, trí nhớ và nhân viên người

- Trạng thái: **Founder đồng ý nội dung** trên thẻ quyết định trong kênh dự án ngày 09/12/2026 lúc 21:57 (giờ VN): "Đồng ý cả 9 theo đề xuất". Điểm 2: câu hỏi THANHDUC-APP đã có phiếu sửa máy/hợp đồng mực chưa vẫn mở, trả lời trước C07/C08. Điểm 3 chỉ là đồng ý làm C11 để xét, A+ chưa có hiệu lực. Có hiệu lực khi PR merge sau review độc lập PASS. Tài liệu thiết kế, chưa có code.
- Ngày: 09/12/2026 · Ticket: ONE-072 (tài liệu) · Triển khai: các đợt ở mục D10
- Đi kèm: `docs/company/OPERATING-MODEL.md` (sơ đồ tổ chức, nhiệm vụ và công việc từng phòng ban, nhịp điều hành ngày/tuần/tháng), `docs/company/PROCESSES.md` (quy trình nghiệp vụ từng bước, ai làm gì, đầu vào/đầu ra, điểm chủ duyệt, bàn giao)
- Liên quan: ADR-0001 (cách ly tenant, output model không tin cậy), ADR-0003 (dữ liệu chung, nguồn chỉ đọc), ADR-0004 (sổ cái của ONE), ADR-0005 (gửi ra ngoài có chủ duyệt), ADR-0006 (mức A/B/C, kênh ra ngoài chung, quy trình phòng ban), `docs/GOVERNANCE.md`, issue #107 (M4 tự gửi theo mẫu chưa chốt)

## Bối cảnh
Đến ONE-071, Office AI ONE có 11 agent chạy theo lịch, 9 kênh/nguồn kết nối, trang duyệt, Bảng tuần, sổ cái ONE. Founder (09/12/2026) nhận xét: **"để vận hành một công ty thì như vậy chưa đủ, giống một bộ công cụ hỗ trợ"**, và yêu cầu mô hình điều hành có **quy trình từng bước rõ ràng, nhiệm vụ và công việc của từng phòng ban**.

Chẩn đoán (đối chiếu code `main` @ 45329ae):

| Thiếu | Hiện trạng trong code |
| --- | --- |
| **Vòng khép kín** | Mỗi lần agent chạy là một `task` độc lập, đầu ra là `agent_reports`. Không có đối tượng nào sống qua nhiều ngày để theo một việc tới kết quả (ví dụ: nhắc nợ → khách hứa trả → tiền về → đóng). |
| **Điều hành hằng ngày** | CEO chỉ chia một mục tiêu thành task con `research` (ONE-016, `SUBTASK_ROLES`). Chưa có mục tiêu tháng, KPI từng phòng, bản tin sáng, nghiệm thu. Bảng tuần (ONE-056) chỉ để xem. |
| **Nghiệp vụ lõi** | ONE chỉ **đọc** đơn, kho, công nợ (ADR-0003 D3). Không có phiếu sửa máy, điều kỹ thuật viên, giao mực định kỳ, nhập hàng. |
| **Tự quyền theo rủi ro** | Mọi việc ra ngoài là mức B, duyệt **từng tin**. Không có hạn mức tự quyền, không có "duyệt ngoại lệ". |
| **Trí nhớ và học** | Agent không nhớ khách. Lý do từ chối có ghi audit (ONE-028) nhưng không quay lại agent. |
| **Nhân sự thật** | `tasks.assignee_type` đã cho phép `user`, role `operator` đã có, nhưng không có trang việc của nhân viên, hạn xử lý, leo thang, KPI người. |

Nói gọn: ONE đang có **nhân viên soạn nháp**, chưa có **bộ máy điều hành**. ADR này thêm bộ máy đó mà **giữ nguyên** các luật: gửi ra ngoài, chi tiền, ký hợp đồng cần chủ (GOVERNANCE, ADR-0005, ADR-0006 D1).

## Quyết định đề xuất

### D1. Mô hình điều hành: Chủ → CEO → 4 khối → 12 phòng ban + nhân viên người
- **Chủ (Founder/owner):** đặt mục tiêu tháng, duyệt ngoại lệ và việc mức B/C, chốt quy tắc tự quyền, xem bản tin sáng 5 phút và họp tuần 30 phút.
- **CEO (agent):** điều phối hằng ngày. Không tự làm nghiệp vụ; đọc KPI và "Việc" quá hạn, giao việc, leo thang, nghiệm thu.
- **4 khối**, mỗi khối một chỉ số chính (chi tiết `OPERATING-MODEL.md`):
  - **Doanh thu:** Marketing, Sales, Customer Care.
  - **Vận hành – Dịch vụ:** Operations (kho, mua hàng, giao hàng), Dịch vụ kỹ thuật (phiếu sửa máy, mực định kỳ; agent mới `service`, nhân viên kỹ thuật là người).
  - **Tài chính – Kiểm soát:** Finance, Auditor.
  - **Chiến lược – Phát triển:** Strategy, Research, Product, Engineering.
- Mỗi phòng có: **chức năng**, **nhiệm vụ thường kỳ** (ngày/tuần/tháng), **quy trình phụ trách**, **KPI** tính bằng code, **quyền tự quyền** theo D5, và **người chịu trách nhiệm** (agent + nhân viên người nếu có).
- Thêm agent thứ 12 `service` (code hiện có 11 role, `main.py` `AGENT_ROLES`) (Dịch vụ kỹ thuật) vì sửa máy/mực định kỳ có nhịp, KPI và bàn giao khác Operations. Doanh nghiệp không có dịch vụ thì không bật.

### D2. Đơn vị điều hành trung tâm là **"Việc"** (bảng `cases`), chạy theo **quy trình định nghĩa bằng code**
- Một **Việc** là một nghiệp vụ có đầu–cuối, sống qua nhiều ngày: "thu nợ hóa đơn HĐ-0123", "sửa máy in phiếu SC-045", "giao mực kỳ 12/2026 cho khách X", "báo giá cho lead Y".
- Bảng `cases` (RLS theo tổ chức): `process_key`, `process_version`, `step_key` hiện tại, `status` (`open|waiting|done|cancelled|failed`), phòng chủ trì, người/agent phụ trách, hạn của bước (`step_due_at`) và hạn tổng (`due_at`), liên kết thực thể (`customer_ref`, `order_ref`, `receivable_ref`, `service_ticket_id`…), `outcome` (mã kết quả + số tiền nếu có), khóa idempotency (một thực thể + một quy trình → tối đa một Việc đang mở).
- Bảng `case_events` (append-only): mỗi bước chạy, bàn giao, quyết định, ghi chú nhân viên, bằng chứng, kết quả đồng bộ về. Đây là **dòng thời gian** chủ xem được.
- **Quy trình** (`processes/<key>.py`): danh sách bước, mỗi bước khai báo: ai làm (phòng/agent/vai trò người), **mức A/A+/B/C**, đầu vào, đầu ra, hạn (SLA), điều kiện sang bước sau, nhánh ngoại lệ, phòng nhận bàn giao. Đổi quy trình = đổi code qua PR (có review), không cho model tự đổi. Việc đang chạy giữ `process_version` cũ.
- **Bộ máy chạy** dùng lại hạ tầng có sẵn: worker hiện tại thêm vòng `case_tick` (giống `scheduler`): tìm Việc tới hạn bước → tạo `task` cho agent (như lịch chạy) hoặc giao `task` cho người → khi task xong/approval quyết định/dữ liệu đồng bộ báo đã xong → chuyển bước, ghi `case_events`. **Không** thêm Temporal/n8n/Camunda ở giai đoạn này: một PostgreSQL, một worker, dễ sao lưu và kiểm toán; xét lại khi > 50.000 Việc mở.
- **Phát hiện kết quả bằng dữ liệu, không bằng lời agent:** "khách đã trả" = công nợ trong `biz_receivables` giảm hoặc `bank_transactions` khớp; "đã giao mực" = nhân viên bấm xong kèm bằng chứng hoặc đơn xuất trong nguồn; "khách đã mua lại" = đơn mới trong `biz_orders`. Agent chỉ đề xuất, code quyết định chuyển bước.

### D3. Bàn giao giữa phòng ban là **chuyển bước của Việc**, không phải báo cáo
- Bàn giao = bước tiếp theo thuộc phòng khác. Code ghi `case_events(kind=handoff, from, to, reason)`, đặt phụ trách mới, hạn mới. Phòng nhận thấy Việc trong hàng đợi của mình.
- Mỗi bàn giao có **gói bàn giao** chuẩn theo quy trình (ví dụ Sales → Dịch vụ: khách, máy, lỗi mô tả, giá đã báo, lịch hẹn), kiểm schema như output agent (ADR-0001).
- **Bảng bàn giao chuẩn** giữa các phòng nằm ở `PROCESSES.md` mục 0.
- Không bàn giao được (không có người/agent phụ trách, quá hạn 2 lần) → **leo thang** lên CEO; CEO không xử lý được trong hạn → **ngoại lệ chờ chủ**.

### D4. Nhịp điều hành ngày / tuần / tháng
Chi tiết từng bước ở `OPERATING-MODEL.md` mục 3. Tóm tắt:
- **Hằng ngày 07:00–07:45** (giờ hồ sơ): đồng bộ dữ liệu → các phòng chạy việc định kỳ → code tính KPI ngày so với mục tiêu → CEO lập **Bản tin sáng**: 3 số chính, việc quá hạn, ngoại lệ cần chủ, việc giao hôm nay cho từng phòng/nhân viên. **17:30** chốt ngày: Việc xong/trễ, chuyển hạn có lý do.
- **Hằng tuần (Thứ Hai 07:30):** Bảng tuần (ONE-056) + **họp tuần**: mỗi phòng một dòng KPI tuần, nguyên nhân lệch, 3 việc tuần tới; chủ chốt trong 30 phút.
- **Hằng tháng (ngày 1–3):** Finance đóng sổ tháng → Auditor kiểm → Strategy đề xuất mục tiêu tháng sau → **chủ chốt mục tiêu** → CEO chia KPI cho phòng ban → Việc định kỳ tháng được tạo.
- Mục tiêu do **chủ đặt**; CEO chỉ chia và theo dõi. Agent không tự đổi mục tiêu hay KPI.

### D5. Tự quyền theo rủi ro: A / A+ / B / C, chủ duyệt **ngoại lệ** thay vì từng tin
Giữ 3 mức của ADR-0006 D1, thêm một mức giữa:

| Mức | Tên | Ai quyết | Điều kiện |
| --- | --- | --- | --- |
| **A** | Tự làm nội bộ | Agent/code | Chỉ ghi dữ liệu nội bộ của tổ chức; giao việc cho nhân viên nội bộ cũng là A |
| **A+** | Tự làm trong **quy tắc chủ đã duyệt trước** | Code kiểm quy tắc | Chỉ nội dung là **mẫu chủ đã duyệt, điền bằng code từ dữ liệu DB** (không câu chữ do model viết); người nhận đã đồng ý/đang trong cửa sổ trả lời; trong hạn mức số lượng và số tiền; mỗi lần thực thi vẫn có approval kỹ thuật do **quy tắc** cấp, hash nội dung, audit; tự dừng khi có tín hiệu xấu |
| **B** | Chủ duyệt từng việc | Owner | Mọi nội dung do model viết, khách mới (trừ câu xác nhận khách hỏi mới theo GOVERNANCE), số tiền vượt hạn mức, khiếu nại, giá đặc biệt, mọi việc **ngoài quy tắc** |
| **C** | Chủ/người thật làm | Người | Chi tiền, ký hợp đồng, phát hành hóa đơn điện tử, hoàn tiền, tuyển/cho nghỉ |

**Quy tắc tự quyền** (`autonomy_rules`): owner tạo và duyệt một quy tắc gồm: loại hành động, mẫu nội dung (hash), đối tượng (phân khúc khách), kênh, hạn mức/ngày, trần số tiền (ví dụ nhắc nợ ≤ 5 triệu), khung giờ gửi, hiệu lực tối đa 30 ngày (hết hạn phải duyệt lại). Duyệt quy tắc là **một approval của owner** có hash toàn bộ quy tắc.

**Tự dừng (cầu dao):** quy tắc tự tạm dừng khi: một khách phản hồi tiêu cực/khiếu nại, thư bị trả về hoặc báo spam vượt ngưỡng, Auditor gắn cờ, chạm hạn mức, hoặc owner bấm "Dừng tất cả tự quyền". Tạm dừng → mọi việc quay về mức B.

**Không bao giờ là A+:** chi tiền, hợp đồng, hóa đơn, hoàn tiền/đền bù, giá đặc biệt, khiếu nại, khách chưa từng giao dịch (trừ đúng một ngoại lệ do ONE-147 thêm: một câu xác nhận cố định, không giá, cho khách hỏi mới, đúng kênh khách nhắn, một lần mỗi lượt hỏi — GOVERNANCE mục "Gửi theo quy tắc tự quyền (A+)"), tiếp thị cho người chưa đồng ý (ADR-0006 D6), nội dung tự do của model.

**Chủ duyệt ngoại lệ:** trang Chờ duyệt mặc định chỉ hiện **ngoại lệ** (việc ngoài quy tắc, quá hạn, rủi ro) xếp theo mức tiền/rủi ro; việc A+ hiện ở "Đã tự làm hôm nay" để chủ xem lại, kèm nút dừng quy tắc.

A+ thay đổi điều luật "gửi ra ngoài cần chủ duyệt" (GOVERNANCE phần đầu, ADR-0005 D1, #107 M4) từ "duyệt từng việc" thành "duyệt quy tắc trước". Vì vậy **trước khi code A+** phải có một PR sửa luật nhóm E1 (GOVERNANCE + ADR-0005) được Founder duyệt kèm SHA. ADR này chỉ đề xuất. C11 = ONE-147 (GOVERNANCE mục "Gửi theo quy tắc tự quyền (A+)", ADR-0005 D9).

### D6. Trí nhớ và học từ phản hồi của chủ (có kiểm soát)
- **Trí nhớ khách** (`customer_memory`): sự kiện ngắn về khách (máy đang dùng, chu kỳ mực, người liên hệ ưa kênh nào, lần khiếu nại gần nhất, ghi chú nhân viên). Nguồn: dữ liệu đồng bộ (code tính) + ghi chú người (có tên người ghi). Không lưu suy đoán của model như sự thật. Phân loại R, chỉ đưa vào prompt các trường policy cho phép (`model_allowed_r_fields`), không tên/SĐT. Có hạn lưu và xóa theo yêu cầu (ADR-0006 D6).
- **Học từ phản hồi:** mỗi lần chủ **sửa** hoặc **từ chối** bản nháp, hệ thống lưu `feedback_events` (bản trước/sau hoặc mã lý do chọn từ danh sách + ghi chú). Hằng tuần code gom theo phòng/loại lỗi; agent của phòng đề xuất **bài học** ("không báo giá kèm phí vận chuyển cho khách nội thành", "xưng anh/chị") → **chủ duyệt** → thành `org_playbook` (tối đa 30 dòng/phòng), đưa vào phần đầu prompt ổn định (ONE-029). Bài học không duyệt thì không dùng.
- **Hạn lưu dữ liệu cá nhân mới (#170 L4)** — mỗi ticket phải ghi rõ số ngày lưu, phân loại, ai xem, xóa theo yêu cầu; đề xuất mặc định: ảnh bằng chứng/biên nhận/chữ ký khách (C03, C08): phân loại R, admin+ và người phụ trách Việc xem, lưu 12 tháng sau khi Việc đóng (đủ bảo hành và đối chiếu), xóa sớm khi khách yêu cầu nếu không còn nghĩa vụ; `feedback_events` (bản trước/sau có thể chứa tên, số nợ) (C13): che giá trị R trước khi lưu như output agent, owner xem, lưu 180 ngày, chỉ giữ mã lý do lâu hơn; `customer_memory` (C13): R, lưu tới khi khách ngừng giao dịch 24 tháng hoặc yêu cầu xóa; KPI nhân viên (C03, dữ liệu người lao động theo Luật 91/2025): chỉ owner xem, lưu 24 tháng, nhân viên được xem KPI của chính mình.
- Mỗi lần từ chối có lý do được chuyển thành **ca đánh giá** (ONE-027 evals) để đo agent có lặp lỗi không.
- Không có "tự sửa prompt/tự huấn luyện": mọi thay đổi hành vi qua bài học đã duyệt hoặc PR.

### D7. Nhân viên người là thành viên của bộ máy
- Nhân viên = membership role `operator` (đã có), gắn **phòng** và **kỹ năng** (ví dụ: kỹ thuật viên máy in, giao hàng, kế toán).
- **"Việc của tôi"** trên web (giao diện dùng được trên điện thoại): danh sách việc theo hạn, nút **Nhận – Đang làm – Xong (kèm ảnh/ghi chú/số tiền đã thu) – Không làm được (lý do)**. Hệ thống điều việc theo phòng/kỹ năng/khối lượng; CEO đề xuất, admin có thể đổi.
- Hạn xử lý theo bước; quá hạn → nhắc người → quá hạn lần 2 → leo thang CEO → chủ.
- **Truy cập (#170 M2):** hiện web và API chỉ mở ở `127.0.0.1` trên máy chủ (vào qua đường hầm SSH). Giai đoạn đầu (C03) "Việc của tôi" chỉ dùng **trong mạng cửa hàng** (máy tính/điện thoại nối Wi-Fi cửa hàng qua máy chủ trung gian nội bộ) hoặc đường hầm của từng người. Cho nhân viên ngoài cửa hàng (giao hàng, KTV) truy cập từ Internet (ví dụ Cloudflare Tunnel + Access, đăng nhập riêng, phiên ngắn trên điện thoại) là thay đổi bề mặt tấn công và deploy production → **Founder quyết định riêng** (điểm chốt 8), có ticket bảo mật riêng trước khi mở.
- **Thông báo cho nhân viên (#170 M1):** chỉ **trên web ONE** (huy hiệu số việc mới, danh sách theo hạn), mức A vì không rời hệ thống. Email, Zalo, Telegram tới nhân viên đều là gửi ra ngoài qua Internet (GOVERNANCE, ADR-0005) nên **không** là mức A: nếu cần, chỉ gửi câu cố định "Có N việc mới, mở ONE để xem" **không chứa dữ liệu khách**, kênh mặc định tắt, Founder duyệt bật riêng (cùng PR sửa luật C11 hoặc ticket riêng).
- KPI nhân viên (việc đúng hạn, tỉ lệ làm lại, tiền thu được) tính bằng code; **chỉ owner xem**. Agent không đánh giá, khen/phạt nhân viên; đó là việc của chủ (mức C).
- Nhân viên không thấy dữ liệu tài chính tổng, sổ cái, chi phí AI (giữ RBAC hiện có).

### D8. Nghiệp vụ lõi: ONE giữ "việc và phiếu dịch vụ", phần mềm bán hàng giữ "đơn, kho, hóa đơn"
- ADR-0003 D3 giữ nguyên: **không ghi ngược** vào KiotViet/Sapo/THANHDUC-APP. Đơn, tồn kho, hóa đơn vẫn lập ở phần mềm nguồn; ONE đọc lại để biết bước đã xong.
- ONE thêm dữ liệu **của chính ONE** cho những thứ phần mềm bán hàng nhỏ thường không có:
  - `service_tickets` (phiếu sửa máy: tiếp nhận, chẩn đoán, báo giá, duyệt của khách, sửa, bàn giao, bảo hành),
  - `recurring_plans` (hợp đồng/lịch mực định kỳ: khách, máy, loại mực, chu kỳ, kỳ giao tới),
  - `purchase_requests` (đề xuất nhập hàng: nháp đơn đặt nhà cung cấp; đặt và chuyển tiền là mức C).
- Nếu phần mềm nguồn đã có phiếu sửa/hợp đồng định kỳ (ví dụ THANHDUC-APP), ONE **đọc** qua nguồn (view `one_export.*`) thay vì nhập lại; chọn theo từng khách lúc mở khách hàng (ONE-031).

### D9. Chính ONE vận hành theo đúng mô hình này
ONE là một tổ chức trong hệ thống (ADR-0004). Quy trình riêng của ONE (tìm khách → demo → ký → mở khách hàng → thu phí tháng → gia hạn/hủy) chạy bằng cùng `cases`, cùng nhịp, cùng mức tự quyền. Đây là cách kiểm chứng mô hình trước khi bán cho khách khác.

### D10. Chia ticket theo đợt (số issue gán khi mở)
Nguyên tắc: (1) vòng ra tiền trước, (2) nền dùng chung trước vòng nghiệp vụ, (3) tự quyền A+ sau khi đã đo đủ dữ liệu duyệt tay, (4) mỗi ticket một PR có review độc lập, ngoại lệ E2 như thường lệ.

| Đợt | Mã | Việc | Ghi chú |
| --- | --- | --- | --- |
| 1 – Nền điều hành | C01 (ONE-073, #171) | `cases` + `case_events` + bộ máy chạy quy trình (`case_tick`) + trang **Việc** (danh sách, dòng thời gian) | Migration mới; chưa quy trình nghiệp vụ nào, chỉ quy trình thử |
| 1 | C02 (ONE-079, #181) | **Mục tiêu tháng + KPI phòng ban**: bảng `goals`, `kpi_targets`; hàm KPI bằng code cho 12 phòng | Chủ nhập mục tiêu; CEO chia theo công thức |
| 1 | C03 (ONE-081, #187) | **Nhân viên người**: phòng/kỹ năng cho membership, "Việc của tôi", nhận/xong/bằng chứng, nhắc + leo thang, thông báo chỉ trên web | Ảnh lưu `artifacts`, hạn lưu theo D6; chỉ dùng trong mạng cửa hàng (điểm 8) |
| 1 | C04 (ONE-082 #189; ONE-083, DATA-CONTRACT §67–68) | **Bản tin sáng + chốt ngày** của CEO (code tính, agent tóm tắt), trang Chờ duyệt lọc ngoại lệ | Mở rộng `SUBTASK_ROLES` cho mọi phòng |
| 2 – Vòng ra tiền | C05 (ONE-084, DATA-CONTRACT §69) | Quy trình **P6 Thu nợ** khép kín (nhắc 3 lần, hứa trả, khớp tiền về, leo thang) | Vòng đầu tiên chạy thật ở Thành Đức |
| 2 | C06 | Quy trình **P2 Báo giá → chốt đơn** + **P1 Khách đến hạn mua lại** theo Việc | Dùng lại Sales agent. PR1 ONE-085: P1 (DATA-CONTRACT §70); PR2 ONE-086: P2 (§71) |
| 2 | C07 | **P5 Mực định kỳ**: `recurring_plans`, tạo Việc giao mực theo kỳ, giao cho nhân viên, xác nhận | ONE-087: chu kỳ đoán từ dòng đơn, chủ xác nhận từng gói (DATA-CONTRACT §72). **Đã bỏ ở ONE-094** (Founder 10/12/2026) |
| 3 – Dịch vụ | C08 | **P4 Sửa máy**: `service_tickets`, agent `service` (thứ 12), điều kỹ thuật viên, báo giá sửa, bảo hành | |
| 3 | C09 | **P7 Nhập hàng**: đề xuất số lượng, `purchase_requests` nháp, nhận hàng đối chiếu | Đặt/chuyển tiền mức C |
| 3 | C10 | **P9 Khiếu nại – bảo hành** theo Việc (từ hộp thư CSKH) | |
| 4 – Tự quyền + học | C11 | **PR sửa luật E1**: GOVERNANCE + ADR-0005 cho phép A+ theo quy tắc | Founder duyệt kèm SHA trước C12 |
| 4 | C12 | `autonomy_rules` + thực thi A+ + cầu dao + "Đã tự làm hôm nay" | Mặc định tắt |
| 4 | C13 | **Trí nhớ khách** + **học từ phản hồi** (`feedback_events`, `org_playbook`, ca evals) | |
| 4 | C14 | Auditor kiểm vòng: Việc quá hạn, A+ lấy mẫu, KPI khớp nguồn | |
| 5 – Nhịp tháng + ONE | C15 | **Đóng sổ tháng + họp tuần + kế hoạch tháng** (P10, P11) | |
| 5 | C16 | ONE tự vận hành: P-ONE (lead → demo → mở khách → thu phí → gia hạn) bằng `cases` | |
| sau đợt 1 | C17 | **Truy cập an toàn từ ngoài cửa hàng** cho "Việc của tôi" (đường hầm + lớp đăng nhập, phiên ngắn) | Ticket bảo mật + deploy, Founder duyệt (điểm 8) |

Ước lượng: đợt 1 khoảng 4 PR, mỗi đợt sau 3–4 PR. Sau đợt 2 đã có vòng "thu nợ" và "mua lại" chạy thật ở Thành Đức để đo.

## Điểm chốt (Founder đồng ý cả 9 theo đề xuất, 09/12/2026 21:57 giờ VN)
1. **Việc (`cases`) + quy trình bằng code** trên PostgreSQL + worker hiện có, không thêm công cụ workflow ngoài. — Đề xuất: đồng ý.
2. **Phạm vi nghiệp vụ lõi (D8):** ONE giữ phiếu sửa máy, lịch mực định kỳ, đề xuất nhập hàng, việc nhân viên; đơn/kho/hóa đơn vẫn ở phần mềm nguồn. Nếu THANHDUC-APP đã có phiếu sửa máy/hợp đồng mực thì đọc từ đó. — Cần anh cho biết THANHDUC-APP có hai phần này chưa.
3. **Mức A+ (D5):** cho phép tự gửi **chỉ theo mẫu đã duyệt, điền bằng code**, có hạn mức và cầu dao, mặc định tắt. Chốt ở đây **chỉ là đồng ý làm C11 (PR sửa luật) để xét**, chưa phải đồng ý A+; A+ chỉ có hiệu lực khi anh duyệt PR C11 kèm SHA. — Đề xuất: đồng ý làm C11.
4. **Mục tiêu tháng do chủ đặt (D4);** CEO chia KPI theo công thức, chủ xem lại; agent không tự đổi mục tiêu. — Đề xuất: đồng ý.
5. **Nhân viên người (D7):** giao việc qua web ONE (role operator), **thông báo chỉ trên web** (email/Zalo nội bộ để sau, không dữ liệu khách, anh duyệt riêng); KPI nhân viên chỉ chủ xem. — Đề xuất: đồng ý.
6. **Học (D6):** chỉ bài học chủ đã duyệt mới vào prompt. — Đề xuất: đồng ý.
7. **Thứ tự đợt (D10);** đợt 1 + C05 (thu nợ) trước. — Đề xuất: đồng ý.
8. **Truy cập ngoài cửa hàng (D7, #170 M2):** giai đoạn đầu "Việc của tôi" chỉ dùng trong mạng cửa hàng/đường hầm; mở web ra Internet cho nhân viên đi ngoài là quyết định bảo mật + deploy riêng, làm sau đợt 1 bằng ticket bảo mật. — Đề xuất: đồng ý.
9. **Agent thứ 12 `service` (D1):** thêm chi phí model trong ngân sách agent như các agent khác (đề xuất Haiku, khoảng 15.000 đ/tháng, anh chốt khi bật); báo cáo chỉ admin+ xem. — Đề xuất: đồng ý.

## Hệ quả
- Tốt: mỗi việc có chủ, có hạn, có kết quả đo bằng dữ liệu; chủ chuyển từ duyệt từng tin sang đặt mục tiêu, chốt quy tắc và xử lý ngoại lệ; nhân viên người và agent dùng chung một hàng đợi.
- Chi phí: thêm khoảng 8 bảng, một vòng worker, 4–5 trang web; số lần gọi model tăng (bản tin sáng, bàn giao) — giữ trong ngân sách agent hiện có, phần tính toán làm bằng code.
- Rủi ro: (1) quy trình cứng nhắc so với thực tế cửa hàng → quy trình có nhánh "người xử lý tay" ở mọi bước; (2) A+ gửi nhầm → chỉ mẫu + cầu dao + hạn mức + Auditor lấy mẫu; (3) dữ liệu nguồn chậm làm chuyển bước sai → bước chờ dữ liệu có hạn và luôn có nút người xác nhận.
- Không làm: ghi ngược phần mềm bán hàng, chi tiền, ký hợp đồng, đánh giá/khen phạt nhân viên bằng agent, tự sửa prompt.

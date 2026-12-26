# Quy trình nghiệp vụ từng bước – Office AI ONE

Đi kèm ADR-0007 và `OPERATING-MODEL.md`. Mỗi quy trình chạy thành một **Việc** (`cases`, ADR-0007 D2): có bước hiện tại, người/agent phụ trách, hạn, dòng thời gian, kết quả. Bước chuyển khi **dữ liệu** xác nhận hoặc **người** bấm xong, không theo lời agent.

Mức: **A** tự làm nội bộ · **A+** tự làm theo quy tắc chủ đã duyệt trước (cần PR sửa luật, ADR-0007 D5; khi chưa có thì là B) · **B** chủ duyệt từng việc · **C** chủ/người thật làm. "Người" = nhân viên (role `operator`) làm và bấm xác nhận.

Quy tắc chung cho mọi quy trình:
- Mọi bước có nút **"Xử lý tay"**: người có quyền đánh dấu bước đã xong ngoài hệ thống kèm ghi chú.
- Quá hạn bước lần 1 → nhắc phụ trách; lần 2 → leo thang CEO; CEO không gỡ được trong 1 ngày làm việc → **ngoại lệ chờ chủ**.
- Một thực thể (khách, hóa đơn, phiếu) + một quy trình → tối đa **một Việc đang mở**.
- Mọi việc ra ngoài (gửi tin, đăng bài) đi qua `outbound.*` có approval như ADR-0005/0006; chi tiền, ký hợp đồng, phát hành hóa đơn là C.

---

## 0. Bàn giao chuẩn giữa phòng ban

| Từ → Đến | Khi nào | Gói bàn giao bắt buộc | Hạn nhận |
| --- | --- | --- | --- |
| Marketing → Sales | Có lead (form, tin nhắn, bình luận hỏi giá) | Nguồn, mã chiến dịch, nhu cầu, kênh liên hệ đã đồng ý | 2 giờ làm việc |
| CSKH → Sales | Tin khách hỏi giá/đặt hàng | Mã hội thoại, sản phẩm hỏi, số lượng | 1 giờ làm việc |
| CSKH → Dịch vụ | Khách báo lỗi máy | Mã khách, model máy, mô tả lỗi, địa chỉ khu vực, giờ khách rảnh | 2 giờ làm việc |
| Sales → Operations | Đơn đã chốt cần giao | Mã đơn trong phần mềm nguồn, giờ hẹn, địa chỉ khu vực, đã thu/chưa thu | Trong ngày |
| Sales → Dịch vụ | Khách chốt sửa máy / ký mực định kỳ | Khách, máy, giá đã báo, lịch hẹn / chu kỳ, loại mực | Trong ngày |
| Dịch vụ, Operations → Finance | Giao/sửa xong chưa thu hoặc thu một phần | Mã phiếu/đơn, số tiền, đã thu bao nhiêu, ảnh biên nhận | Trong ngày |
| Finance → Sales/CSKH | Nợ quá hạn cần người gọi | Hóa đơn, số còn nợ, lịch sử nhắc, lời hứa trả | 1 ngày |
| Operations → Sales/Marketing | Tồn chậm bán > 90 ngày | Mã hàng, số lượng, giá vốn, giá sàn đề xuất | Tuần |
| Mọi phòng → CEO | Không xử lý được, quá hạn lần 2 | Việc, bước, lý do | Ngay |
| CEO → Chủ | Ngoại lệ | Việc, đề xuất 2 phương án, tác động tiền | Bản tin sáng hoặc ngay nếu khẩn |

---

## P0. Khách hỏi → trả lời trong 5 phút (ONE-098)
**Mục tiêu:** mỗi người hỏi (gọi, Zalo, Facebook, website, đến cửa hàng, giới thiệu, Google Maps, quảng cáo) được ghi kèm nguồn và được trả lời trong 5 phút giờ làm việc. Đây là đầu phễu "đơn mới từ khách mới" (định vị Founder chốt 11/12/2026). **Kích hoạt:** ghi khách hỏi (nhân viên ở Việc của tôi hoặc admin ở trang Khách hỏi). **Kết thúc:** chốt đơn hoặc không mua có lý do.

| # | Bước | Ai | Mức | Đầu vào → Đầu ra | Hạn |
| --- | --- | --- | --- | --- | --- |
| 1 | Ghi khách hỏi: tên, SĐT hoặc MST, nguồn, cần gì | Người | Người | → `inquiries`, Việc "Trả lời khách hỏi" giao nhân viên Bán hàng ít việc nhất (không có thì chủ) | Ngay |
| 2 | Gọi/nhắn lại khách, đánh dấu "Đã trả lời" | Sales (người) | Người | → `first_reply_at` | 5 phút (giờ làm việc T2–T7 7:30–18:00; ngoài giờ tính từ giờ mở cửa kế tiếp). Quá hạn: nhắc, 10 phút sau báo CEO, 10 phút sau chờ chủ |
| 3 | Báo giá, hẹn, chốt đơn | Sales (người) | Người | → "Đã báo giá" / "Đã chốt đơn" / "Không mua" (lý do) | 2 ngày |

**KPI (trang Khách hỏi, 30 ngày, theo nguồn):** số khách hỏi, % trả lời đúng 5 phút, thời gian trả lời trung vị, chốt đơn, không mua. ONE-099: mỗi 10 phút hệ thống đối chiếu đơn đầu tiên trong phần mềm bán hàng theo SĐT/MST (mã băm), tự chốt khách hỏi và đóng Việc; trang Khách hỏi có số khách mới có đơn đầu trong tháng theo nguồn.

## P0b. Doanh nghiệp quanh khu vực → gọi/ghé (ONE-100)
**Mục tiêu:** chủ động tìm khách mới quanh cửa hàng. Chủ dán danh sách DN (mới thành lập, Google Maps); mỗi ngày nhân viên bán hàng nhận vài DN cùng quận để gọi hoặc ghé một vòng. DN quan tâm vào phễu P0.

| # | Bước | Ai | Mức | Đầu vào → Đầu ra | Hạn |
| --- | --- | --- | --- | --- | --- |
| 1 | Dán danh sách DN (tên, SĐT/MST, địa chỉ, quận, ngành, ngày đăng ký) | Chủ/quản lý | Người | → `prospects`, bỏ trùng | Khi có danh sách |
| 2 | Mở Việc "Gọi/ghé": tối đa 10/ngày, 20 đang mở, theo quận nhiều DN nhất; bỏ DN đã là khách | Hệ thống | A | → Việc giao nhân viên Bán hàng | Mỗi 15 phút |
| 3 | Gọi hoặc ghé, ghi kết quả: quan tâm / không quan tâm / không liên lạc được (ghi chú) | Sales (người) | Người | Quan tâm → khách hỏi P0 "Đã trả lời", giao chính người đó | 2 ngày |

**KPI (trang Tìm khách quanh đây):** số DN chờ theo quận, đang liên hệ, quan tâm, không quan tâm, đã là khách. Khách mới có đơn đầu từ nguồn "DN mới thành lập"/"Google Maps" xem ở bảng khách mới tháng (P0, ONE-099).

## P0c. Xin đánh giá + giới thiệu sau đơn (ONE-101)
**Mục tiêu:** khách vừa mua để lại đánh giá Google (khách mới tìm thấy cửa hàng) và giới thiệu người quen. Người được giới thiệu vào phễu P0.

| # | Bước | Ai | Mức | Đầu vào → Đầu ra | Hạn |
| --- | --- | --- | --- | --- | --- |
| 1 | Chọn đơn 2–14 ngày trước, mỗi khách 1 lần/180 ngày, khách mua lần đầu trước; tối đa 10/ngày | Hệ thống | A | → Việc "Xin đánh giá" giao nhân viên Bán hàng | Mỗi 15 phút |
| 2 | Hỏi khách hài lòng không, gửi link đánh giá, xin người giới thiệu; ghi kết quả | Sales (người) | Người | Đã hỏi (đánh giá có/không, người giới thiệu → khách hỏi nguồn Giới thiệu) / Không muốn / Không liên lạc được | 3 ngày |

**KPI (trang Đánh giá & giới thiệu, 90 ngày):** đã hỏi, số đánh giá, số người được giới thiệu, số người được giới thiệu thành khách mới có đơn.

## P0d. Quảng cáo Google, chủ duyệt chi (ONE-102, bản 1)
**Mục tiêu:** có thêm khách hỏi từ tìm kiếm Google với chi phí biết trước, đo được chi phí trên mỗi khách mới có đơn.

| # | Bước | Ai | Mức | Đầu vào → Đầu ra | Hạn |
| --- | --- | --- | --- | --- | --- |
| 1 | Soạn kế hoạch: từ khóa từ hàng bán chạy + khu vực, tiêu đề, mô tả, ngân sách | Hệ thống + admin | B | → kế hoạch nháp, Việc "Duyệt chi" cho chủ | Khi cần |
| 2 | Duyệt hoặc không duyệt mức chi tối đa (ngân sách/ngày × số ngày) | Chủ | C | → `approved` (mức chi cố định) / `rejected` (lý do) | 2 ngày |
| 3 | Tạo chiến dịch trên Google Ads đúng kế hoạch, bấm Đang chạy | Chủ (hoặc người chủ giao) | Người | → `running` | 2 ngày |
| 4 | Nhập chi phí, lượt nhấp mỗi tuần; dừng khi hết ngân sách | Admin | Người | → `ad_spend`, cờ vượt ngân sách | Hằng tuần |

**KPI (trang Quảng cáo Google, theo tháng):** chi phí, lượt nhấp, khách mới có đơn từ nguồn Quảng cáo Google, chi phí/khách mới.

## P0e. Duyệt khách mới và hóa đơn phí theo khách mới (ONE-104)
**Mục tiêu:** khách chỉ trả phí khi ONE mang về khách mới có đơn; số tính phí do chính khách duyệt.

| # | Bước | Ai | Mức | Đầu vào → Đầu ra | Hạn |
| --- | --- | --- | --- | --- | --- |
| 1 | Từ ngày 3 tháng sau, ONE đọc số khách mới tháng trước của khách (chỉ con số) | Hệ thống | A | → chờ duyệt / 0 khách | Mỗi giờ |
| 2 | Có khách mới chưa duyệt: Việc "Duyệt khách mới tháng trước" cho owner của khách; bỏ người không đúng (ghi lý do) rồi duyệt, một lần; quá 7 ngày ONE tự duyệt cả danh sách | Owner của khách | C | → `new_customer_reviews` | 7 ngày |
| 3 | Lập hóa đơn nháp trả sau: giá gói tháng + số duyệt × 300.000 đ; 0 khách thì không lập (miễn phí tháng) | Hệ thống | A | → `ledger_new_customer_months`, hóa đơn nháp, Việc "Phát hành hóa đơn" cho chủ ONE | Ngay |
| 4 | Phát hành hóa đơn (ngoài ONE) rồi bấm Đã phát hành | Chủ ONE | C | → issued, sang "Thu tiền khách ONE" | 3 ngày |

## P1. Tìm khách và khách đến hạn mua lại
**Mục tiêu:** mỗi khách cũ được nhắc đúng chu kỳ; mỗi lead được theo tới khi chốt hoặc đóng. **Kích hoạt:** hằng ngày 08:00 (khách đến hạn) hoặc khi có lead. **Kết thúc:** có đơn mới (→ P2/P3) hoặc đóng "không mua" có lý do.

| # | Bước | Ai | Mức | Đầu vào → Đầu ra | Hạn |
| --- | --- | --- | --- | --- | --- |
| 1 | Lọc khách đến hạn mua lại (chu kỳ mua mực trung bình, lần mua cuối), khách lâu không mua; lead mới từ Marketing/CSKH | Code + Sales | A | `biz_orders`, `one_leads`, hộp thư → danh sách Việc P1 | 08:00 |
| 2 | Xếp ưu tiên: giá trị mua TB × xác suất (theo lịch sử) | Code | A | → thứ tự Việc | 08:00 |
| 3 | Soạn tin nhắc theo kênh khách đã đồng ý (email/Messenger/Zalo); khách có trí nhớ (máy, mực hay dùng) thì cá nhân hóa | Sales | A | Hồ sơ DN, trí nhớ khách → bản nháp | 09:00 |
| 4 | Duyệt và gửi | Chủ | B (A+ theo mẫu "nhắc mua mực") | → `outbound.*` | Trong ngày |
| 5 | Chờ phản hồi 2 ngày làm việc | Code | A | Tin đến/đơn mới → bước 6 hoặc 7 | 2 ngày |
| 6 | Khách trả lời có nhu cầu → bàn giao Sales P2 | Code | A | → Việc P2 | Ngay |
| 7 | Không phản hồi → nhắc lần 2 (khác nội dung); sau 5 ngày → giao nhân viên gọi điện | Sales → Người | B / Người | → kết quả cuộc gọi | 5 ngày |
| 8 | Đóng: có đơn (dữ liệu `biz_orders` của khách sau ngày nhắc) / không mua (lý do: hết nhu cầu, mua nơi khác, giá) | Code / Người | A | → `outcome`, trí nhớ khách | — |

**KPI:** % khách đến hạn mua lại trong 14 ngày; doanh thu từ Việc P1; lý do mất khách (top 3).

## P1b. Gọi lại khách lâu không mua (ONE-109)
**Mục tiêu:** kéo khách đã ngừng mua quay lại bằng ưu đãi cuối năm. **Kích hoạt:** worker mỗi giờ, tối đa 10 Việc mới/ngày, 30 đang mở. **Kết thúc:** có đơn (tiền về = tổng đơn) hoặc đóng "không mua" có lý do.

| # | Bước | Ai | Mức | Đầu vào → Đầu ra | Hạn |
| --- | --- | --- | --- | --- | --- |
| 1 | Lọc khách quá hạn > 1 chu kỳ (≥ 45 ngày) hoặc mua 1 lần đã 90 ngày, tổng mua ≥ 500k; khách lớn trước | Code | A | `biz_orders` → Việc `winback` + gợi ý ưu đãi | Mỗi giờ |
| 2 | Gọi khách, hỏi lý do, chào ưu đãi | Người (Bán hàng) | Người | → hẹn / báo giá / không mua (lý do) | 48 giờ |
| 3 | Chờ 5 ngày rồi gọi lần 2 | Code → Người | A / Người | → báo giá / không mua | 5 ngày + 48 giờ |
| 4 | Khách quan tâm → "Chuyển sang báo giá" (P2, chủ duyệt giá) | Người | Người | → Việc P2 | Ngay |
| 5 | Đóng khi có đơn hoặc báo giá đóng không đơn | Code | A | → `outcome`, tiền về | — |

## P1c. Chào máy in / hợp đồng mực cho khách lớn (ONE-109)
**Mục tiêu:** bán thêm máy in hoặc hợp đồng mực định kỳ 10–30 triệu cho khách mua mực đều. **Kích hoạt:** worker mỗi giờ, tối đa 5 Việc mới/ngày, 15 đang mở. **Kết thúc:** có đơn hoặc đóng có lý do.

| # | Bước | Ai | Mức | Đầu vào → Đầu ra | Hạn |
| --- | --- | --- | --- | --- | --- |
| 1 | Lọc khách 180 ngày: ≥ 3 lần mua, ≥ 2 lần có mực, ≥ 6 triệu, còn mua trong 90 ngày | Code | A | `biz_orders`, `biz_order_lines` → Việc `upsell`, giá trị dự kiến | Mỗi giờ |
| 2 | Gọi/ghé chào máy in mới hoặc hợp đồng mực | Người (Bán hàng) | Người | → hẹn / báo giá / không cần (lý do) | 72 giờ |
| 3 | Chờ 7 ngày rồi gọi chốt | Code → Người | A / Người | → báo giá / không cần | 7 ngày + 48 giờ |
| 4 | "Chuyển sang báo giá" (P2: lãi < 10%, dưới niêm yết → chủ quyết) | Người | Người | → Việc P2 | Ngay |
| 5 | Đóng khi có đơn hoặc báo giá đóng không đơn | Code | A | → `outcome`, tiền về | — |

**KPI (P1b, P1c):** tiền về theo tháng (trang Doanh thu), tỉ lệ chuyển báo giá, lý do không mua.

**Nhóm đối chứng (ONE-155, DATA-CONTRACT §105):** P1, P1b, P1c giữ 10% khách đủ điều kiện (owner chỉnh 0–20%) không mở Việc; trang "Hiệu quả ONE" so tỷ lệ mua và tiền mua 30 ngày của hai nhóm để ra tiền thêm nhờ ONE. Thu nợ (P6) và khách hỏi (P0) không có đối chứng.

## P2. Báo giá → chốt đơn
**Kích hoạt:** khách hỏi giá (CSKH/Messenger/email/điện thoại), bàn giao từ P1. **Kết thúc:** đơn tạo trong phần mềm nguồn (→ P3/P4/P5) hoặc mất.

| # | Bước | Ai | Mức | Đầu vào → Đầu ra | Hạn |
| --- | --- | --- | --- | --- | --- |
| 1 | Ghi yêu cầu: sản phẩm/dịch vụ, số lượng, khách cũ/mới | CSKH/Sales/Người | A | Tin khách → Việc P2 | 1 giờ |
| 2 | Kiểm tồn và giá vốn, giá bán trong bảng giá | Code | A | `biz_products`, `biz_inventory` → còn hàng?, biên lãi | Ngay |
| 3 | Soạn báo giá (giá niêm yết, khuyến mãi đang chạy) | Sales | A | → bản nháp báo giá | 2 giờ |
| 4 | Giá dưới biên lãi tối thiểu, hoặc khách mới mua > hạn mức tiền | — | **C** (chủ quyết giá) | → giá chủ chốt | Trong ngày |
| 5 | Duyệt và gửi báo giá | Chủ | B (A+ chỉ khi đúng bảng giá, khách cũ, ≤ hạn mức) | → `outbound.*` | Trong ngày |
| 6 | Theo dõi: 2 ngày không phản hồi → nhắc; 5 ngày → nhân viên gọi | Code → Người | A / B | | 5 ngày |
| 7 | Khách đồng ý → nhân viên tạo đơn **trong phần mềm bán hàng** (ONE không ghi ngược) | Người | Người | → mã đơn | Trong ngày |
| 8 | Code thấy đơn trong `biz_orders` → bàn giao: hàng hóa → P3; sửa máy → P4; mực định kỳ → P5 | Code | A | → Việc mới | Lần đồng bộ sau |
| 9 | Đóng: thắng/thua (lý do) | Code / Người | A | → `outcome` | — |

**KPI:** thời gian yêu cầu → báo giá; tỉ lệ báo giá → đơn; biên lãi bình quân đơn từ báo giá.

**Bản code (ONE-086):** process `quote`; bước 5 làm ở mức B (chủ duyệt), người soạn tự gửi khách; mức A+ chưa bật (C12). Ngưỡng hiện là hằng số trong code: lãi gộp tối thiểu 10%, hạn mức khách mới 20.000.000 đ (DATA-CONTRACT §71).

## P3. Xử lý đơn và giao hàng
**Kích hoạt:** đơn mới trong `biz_orders` cần giao. **Kết thúc:** đã giao + đã thu (hoặc bàn giao P6).

| # | Bước | Ai | Mức | Đầu vào → Đầu ra | Hạn |
| --- | --- | --- | --- | --- | --- |
| 1 | Nhận đơn từ đồng bộ, kiểm đủ hàng | Code | A | `biz_orders`, tồn → Việc P3 | Ngay |
| 2 | Thiếu hàng → báo Sales hẹn lại khách + tạo đề xuất nhập (P7) | Ops | A | → Việc P7, nháp tin hẹn lại (B) | 2 giờ |
| 3 | Chọn người giao (khu vực, khối lượng), hẹn giờ | Ops + code | A | → giao cho nhân viên | 2 giờ |
| 4 | Nhân viên giao, bấm **Xong**: ảnh/biên nhận, đã thu bao nhiêu (tiền mặt/chuyển khoản) | Người | Người | → bằng chứng | Theo hẹn |
| 5 | Thu đủ → đóng; thu thiếu/công nợ → bàn giao Finance P6 | Code | A | → Việc P6 | Ngay |
| 6 | Sau 3 ngày: hỏi thăm (khách đã đồng ý nhận tin) | CSKH | B / A+ | | 3 ngày |

**KPI:** % giao đúng hẹn; thời gian đơn → giao; % đơn thu đủ khi giao.

## P4. Sửa máy (phiếu dịch vụ)
**Kích hoạt:** khách báo lỗi (CSKH, điện thoại, tại cửa hàng). **Kết thúc:** máy bàn giao, đã thu, bảo hành ghi nhận.

| # | Bước | Ai | Mức | Đầu vào → Đầu ra | Hạn |
| --- | --- | --- | --- | --- | --- |
| 1 | Tiếp nhận: khách, model máy, lỗi mô tả, tại chỗ/mang về, lịch khách rảnh | CSKH/Người | A | → phiếu `service_tickets` + Việc P4 | 1 giờ |
| 2 | Kiểm bảo hành (phiếu cũ, ngày mua) | Code | A | → trong/ngoài bảo hành | Ngay |
| 3 | Điều kỹ thuật viên (khu vực, kỹ năng, lịch trống), hẹn khách | Dịch vụ + code | A (tin hẹn gửi khách: B / A+ "xác nhận lịch hẹn") | → KTV, giờ hẹn | 4 giờ |
| 4 | KTV chẩn đoán: lỗi, linh kiện, công | Người | Người | → chẩn đoán | Theo hẹn |
| 5 | Soạn báo giá sửa (linh kiện theo bảng giá + công) | Dịch vụ | A | → nháp báo giá | 2 giờ |
| 6 | Gửi báo giá; khách đồng ý/không | Chủ / Người | B | → quyết định khách | 1 ngày |
| 7 | Cần linh kiện không có sẵn → P7 nhập hàng; hẹn lại | Ops | A | → Việc P7 | — |
| 8 | KTV sửa, bấm **Xong**: ảnh, linh kiện đã thay, test in, chữ ký/ghi chú khách (dữ liệu R, lưu 12 tháng sau khi đóng – ADR-0007 D6) | Người | Người | → bằng chứng | Theo hẹn |
| 9 | Thu tiền tại chỗ hoặc bàn giao Finance (P6); bảo hành ghi ngày hết hạn | Người / Code | A | → Việc P6, bảo hành | Ngay |
| 10 | Sau 3 ngày hỏi thăm; quay lại trong 30 ngày → mở Việc bảo hành gắn phiếu cũ | CSKH / Code | B / A | → hài lòng, "sửa lần đầu" | 3 / 30 ngày |

**KPI:** tiếp nhận → sửa xong (giờ); % sửa xong lần đầu; % báo giá được đồng ý; doanh thu dịch vụ/KTV.

**Bản code (ONE-227, DATA-CONTRACT §151):** bước 1–5, 8, 9 chạy trong phần mềm bán hàng của khách. ONE theo bốn chỗ hay bị quên: báo giá sửa chờ khách (bước 6), máy xong chưa trả, phiếu trễ hẹn, máy sắp hết bảo hành. Người gọi khách; Việc tự đóng theo dữ liệu.

## P5. Mực định kỳ (gói thuê/giao mực theo chu kỳ)

> **Đã bỏ (ONE-094, Founder quyết 10/12/2026 21:54 giờ VN):** mực định kỳ là nghiệp vụ riêng của Thành Đức, không phải tính năng bán hàng chung của ONE. Đã gỡ API `/org/recurring-plans`, trang `/plans`, lượt worker (biến `RECURRING_ENABLED` không còn). Giữ bảng `recurring_plans` và dữ liệu (không migration xóa) và định nghĩa quy trình `ink` để Việc mở trước đó vẫn tự đóng. P1 (mua lại) không còn bỏ qua khách có gói. Thay bằng Tiến độ hợp đồng (5 mẫu, có mẫu dịch vụ định kỳ) và Doanh thu tháng, làm ở ticket sau.

**Kích hoạt:** kỳ giao trong `recurring_plans` còn ≤ 3 ngày. **Kết thúc:** đã giao + đã thu kỳ đó; kỳ sau được lên lịch.

| # | Bước | Ai | Mức | Đầu vào → Đầu ra | Hạn |
| --- | --- | --- | --- | --- | --- |
| 1 | Tạo Việc giao mực cho mọi kỳ đến hạn trong 3 ngày | Code | A | `recurring_plans` → Việc P5 | 07:00 |
| 2 | Kiểm tồn loại mực; thiếu → P7 | Code / Ops | A | → giữ hàng / Việc P7 | Ngay |
| 3 | Xếp tuyến theo khu vực, giao nhân viên/KTV | Dịch vụ + code | A | → lịch giao | 07:30 |
| 4 | Báo khách lịch giao | Chủ | B / A+ "báo lịch giao mực" | → `outbound.*` | Trước 1 ngày |
| 5 | Giao, thay mực, ghi số trang/bộ đếm nếu có, bấm **Xong** | Người | Người | → bằng chứng | Theo lịch |
| 6 | Thu tiền kỳ (tại chỗ hoặc chuyển khoản) → P6 nếu chưa thu | Code | A | → Việc P6 | Ngay |
| 7 | Tính kỳ sau; khách dùng nhanh/chậm hơn chu kỳ 2 kỳ liền → Sales đề xuất đổi gói | Code → Sales | A | → kỳ sau, Việc P2 | — |
| 8 | Hợp đồng sắp hết hạn 30 ngày → Sales gia hạn (ký là C) | Sales | A → C | → Việc P2 | 30 ngày |

**KPI:** % kỳ giao đúng hạn; số hợp đồng mực đang chạy; tỉ lệ gia hạn; doanh thu định kỳ tháng.

**Bản code (ONE-087):** phần mềm bán hàng của khách thử có hợp đồng mực nhưng không có lịch (khách gọi mới giao), nên `recurring_plans` được ONE đoán từ dòng đơn và chủ xác nhận từng gói; Việc giao mực = bước 1, 3 (giao người phòng Dịch vụ), 5. Bước 2, 4, 6, 7, 8 làm sau (DATA-CONTRACT §72).

## P6. Thu tiền và công nợ
**Kích hoạt:** hóa đơn/đơn còn nợ đến hạn (từ `biz_receivables`) hoặc bàn giao từ P3/P4/P5. **Kết thúc:** đã thu đủ (dữ liệu xác nhận) hoặc chủ quyết xử lý nợ khó đòi.

| # | Bước | Ai | Mức | Đầu vào → Đầu ra | Hạn |
| --- | --- | --- | --- | --- | --- |
| 1 | Mở Việc cho mỗi khoản đến hạn hôm nay / quá hạn chưa có Việc | Code (Finance) | A | `biz_receivables` → Việc P6 | 07:00 |
| 2 | Nhắc lần 1 (lịch sự, kèm số tiền, số TK, nội dung chuyển khoản có mã) | Finance soạn | B (A+ "nhắc nợ lần 1", ≤ trần tiền, khách cũ) | → `outbound.*` | Ngày đến hạn |
| 3 | Chờ 3 ngày: tiền về khớp mã / công nợ giảm → bước 8 | Code | A | `bank_transactions`, `biz_receivables` | 3 ngày |
| 4 | Nhắc lần 2 (nêu ngày quá hạn) | Finance soạn | B | → `outbound.*` | +3 ngày |
| 5 | Chờ 4 ngày; chưa trả → bàn giao Sales/CSKH: nhân viên gọi, ghi **lời hứa trả** (ngày, số tiền) | Người | Người | → lời hứa | +7 ngày |
| 6 | Tới ngày hứa chưa trả → nhắc lần 3; quá hạn > 30 ngày → ngoại lệ chờ chủ | Code / CEO | B / ngoại lệ | → quyết định chủ | ngày hứa |
| 7 | Chủ quyết: tiếp tục gọi / ngưng bán chịu khách này / xóa nợ / nhờ pháp lý | Chủ | C | → `outcome` | — |
| 8 | Đóng khi dữ liệu xác nhận đã thu đủ; ghi trí nhớ khách (hay trả trễ X ngày) | Code | A | → `outcome`, trí nhớ | — |

**KPI:** DSO; công nợ quá hạn > 30 ngày; % thu sau nhắc lần 1; % lời hứa được giữ.

## P7. Nhập hàng và tồn kho
**Kích hoạt:** cảnh báo sắp hết (Operations), thiếu hàng cho đơn/phiếu (P3/P4/P5). **Kết thúc:** hàng đã nhập kho, chênh lệch đã ghi.

| # | Bước | Ai | Mức | Đầu vào → Đầu ra | Hạn |
| --- | --- | --- | --- | --- | --- |
| 1 | Tính đề xuất: tốc độ bán 30/90 ngày × thời gian giao của NCC + tồn an toàn − tồn hiện có − hàng đang về | Code | A | `biz_*` → số lượng đề xuất | 07:30 |
| 2 | Gộp theo nhà cung cấp, soạn nháp đơn đặt (`purchase_requests`) kèm tổng tiền | Ops | A | → nháp đơn đặt | 08:00 |
| 3 | Chủ xem, sửa số lượng, **tự đặt hàng và chuyển tiền** | Chủ | **C** | → đã đặt (chủ bấm) | Trong ngày |
| 4 | Theo dõi ngày hàng về; trễ → báo Sales/Dịch vụ các Việc đang chờ hàng | Code | A | → cập nhật Việc liên quan | Theo NCC |
| 5 | Nhân viên kho nhận hàng: đếm, chênh lệch, ảnh phiếu giao; nhập kho **trong phần mềm nguồn** | Người | Người | → xác nhận nhận hàng | Khi hàng về |
| 6 | Đồng bộ thấy tồn tăng → đóng; chênh lệch → Finance/Auditor | Code | A | → `outcome`, cờ | Lần đồng bộ sau |
| 7 | Hằng tuần: tồn chậm > 90 ngày → Sales/Marketing đẩy bán | Ops | A | → Việc P1/P8 | Tuần |

**KPI:** ngày hết hàng top 20; giá trị tồn chậm; độ chính xác đề xuất (đã đặt / đề xuất).

**Bản code (ONE-226, DATA-CONTRACT §150):** bước 1, 2 (code, mỗi giờ), bước 3 (chủ sửa số lượng rồi duyệt, nhân viên đặt), bước 4 (theo đơn mua của phần mềm nguồn), bước 6 (đóng khi đơn mua về đủ). Bước 5 làm trong phần mềm nguồn; bước 7 và báo trễ cho Việc đang chờ hàng làm sau.

## P8. Marketing nội dung
**Kích hoạt:** lịch nội dung tháng (ngày 25), hằng tuần Thứ Hai. **Kết thúc:** bài đăng đúng lịch, có số đo 7/30 ngày.

| # | Bước | Ai | Mức | Đầu vào → Đầu ra | Hạn |
| --- | --- | --- | --- | --- | --- |
| 1 | Lập lịch tháng từ từ khóa GSC, sản phẩm bán chạy/tồn chậm, mùa vụ | Marketing + code | A | → lịch nội dung (ONE-050) | Ngày 25 |
| 2 | Soạn bài tuần (web SEO, Facebook) kèm UTM | Marketing | A | → nháp | Thứ Hai |
| 3 | Chủ sửa, duyệt, đặt giờ | Chủ | B | → approval từng bài | Thứ Ba |
| 4 | Hệ thống đăng/hẹn giờ WordPress, Facebook | Worker | B (đã duyệt) | → bài trên nền tảng | Theo giờ |
| 5 | Lead/bình luận hỏi giá → P1/P2 | Code / CSKH | A | → Việc | 2 giờ |
| 6 | Đo 7/30 ngày: nhấp, tương tác, đơn có mã | Code | A | → bảng kết quả | 7/30 ngày |
| 7 | Tháng: Strategy đọc kết quả → đổi tỉ lệ chủ đề/kênh tháng sau | Strategy | A | → đề xuất | Ngày 2 |

**KPI:** như `OPERATING-MODEL.md` 2.3.

## P9. CSKH và khiếu nại / bảo hành
**Kích hoạt:** tin đến (Messenger, hộp thư, đánh giá Google, điện thoại nhân viên ghi). **Kết thúc:** khách được trả lời; khiếu nại có kết quả và khách xác nhận/hết hạn chờ.

| # | Bước | Ai | Mức | Đầu vào → Đầu ra | Hạn |
| --- | --- | --- | --- | --- | --- |
| 1 | Nhận tin, phân loại (hỏi giá, đặt hàng, kỹ thuật, khiếu nại, khác), ưu tiên | CSKH | A | → phân loại, hạn trả lời | 15 phút (cần C10; hiện đồng bộ 15 phút, agent chạy theo lịch ngày) |
| 2 | Hỏi giá/đặt hàng → P2; lỗi máy → P4 | Code | A | → Việc | Ngay |
| 3 | Câu hỏi lặp lại khớp mẫu → trả lời theo mẫu | CSKH | B (A+ theo mẫu đã duyệt, trong cửa sổ 24 giờ) | → `outbound.*` | 1 giờ |
| 4 | Khác → soạn trả lời; chủ/nhân viên duyệt và gửi | CSKH → Chủ | B | → trả lời | 4 giờ |
| 5 | **Khiếu nại**: mở Việc P9, thu thập: đơn/phiếu liên quan, ảnh, mong muốn của khách | CSKH + Người | A | → hồ sơ khiếu nại | 4 giờ |
| 6 | Đề xuất phương án (sửa lại, đổi, giảm giá, hoàn tiền) kèm chi phí | CSKH | A | → đề xuất | 1 ngày |
| 7 | Chủ chọn phương án (mọi khoản tiền là C) | Chủ | C | → quyết định | 1 ngày |
| 8 | Thực hiện (P4 bảo hành / P3 đổi hàng / Finance hoàn tiền C), báo khách | Các phòng | theo bước | → kết quả | Theo phương án |
| 9 | Hỏi khách đã ổn chưa; ghi trí nhớ khách; bài học cho phòng liên quan | CSKH | B / A | → `outcome`, bài học (chủ duyệt) | 3 ngày |

**KPI:** phản hồi đầu; giải quyết trong 24 giờ; khiếu nại quá hạn; khiếu nại lặp cùng nguyên nhân.

## P10. Tài chính – đóng sổ tháng
**Kích hoạt:** ngày 1 hằng tháng. **Kết thúc:** báo cáo tháng được chủ xem, cờ Auditor xử lý.

| # | Bước | Ai | Mức | Đầu vào → Đầu ra | Hạn |
| --- | --- | --- | --- | --- | --- |
| 1 | Khóa số liệu tháng: doanh thu, giá vốn, lãi gộp theo nhóm hàng/dịch vụ/kênh | Code | A | `biz_*` → bảng tháng | Ngày 1 |
| 2 | Chi phí: AI (cost report), chi phí chủ nhập (thuê, lương, vận chuyển) | Code + Chủ nhập | A / Người | → chi phí tháng | Ngày 1–2 |
| 3 | Công nợ phải thu theo tuổi nợ; dòng tiền vào/ra | Code | A | → báo cáo | Ngày 1 |
| 4 | Finance viết nhận xét: lệch so mục tiêu, 3 nguyên nhân, 3 đề xuất | Finance | A | → báo cáo tháng | Ngày 2 |
| 5 | Auditor kiểm (P11) | Auditor | A | → cờ | Ngày 2 |
| 6 | Nháp hóa đơn điện tử (nếu có); kế toán phát hành | Finance / Kế toán | A / C | → file xuất | Theo luật |
| 7 | Chủ xem, chốt; thu nhập chủ rút (nếu có) là C | Chủ | C | → chốt tháng | Ngày 3 |

## P11. Kiểm soát (Auditor)
| # | Bước | Ai | Mức | Nhịp |
| --- | --- | --- | --- | --- |
| 1 | Chi phí AI, ngân sách, approval, quyền | Auditor | A | Tuần (có) |
| 2 | Số liệu Bảng tuần/đóng sổ khớp nguồn (đếm lại lần 2 bằng code) | Code + Auditor | A | Tuần, tháng |
| 3 | Việc quá hạn, bàn giao rơi, Việc đóng thiếu bằng chứng, Việc đóng "Xử lý tay" nhiều bất thường | Auditor | A | Tuần |
| 4 | Lấy mẫu 10% việc A+: đúng mẫu, đúng người nhận, trong hạn mức; tín hiệu xấu → bật cầu dao | Code + Auditor | A | Ngày (tổng hợp vào báo cáo tuần) |
| 5 | Bất thường tiền: hủy đơn sau thu, chiết khấu lớn, công nợ khách mới tăng nhanh, chênh lệch nhận hàng | Auditor | A | Tuần |
| 6 | Báo chủ cờ mức cao ngay; chủ xử lý | Chủ | C | Ngay |

## P12. Điều hành: mục tiêu → KPI → giao việc → nghiệm thu
| # | Bước | Ai | Mức | Đầu vào → Đầu ra | Nhịp |
| --- | --- | --- | --- | --- | --- |
| 1 | Strategy đề xuất mục tiêu tháng (3 kịch bản) | Strategy | A | Sổ tháng, xu hướng → đề xuất | Ngày 2 |
| 2 | Chủ chốt mục tiêu: doanh thu, lãi gộp, thu nợ, khách mới, (dịch vụ: số phiếu, kỳ mực) | Chủ | C | → `goals` | Ngày 3 |
| 3 | CEO chia KPI theo công thức (tỉ trọng tháng trước, mùa vụ); chủ xem | CEO | A → chủ | → `kpi_targets` | Ngày 3 |
| 4 | Mỗi ngày: KPI lũy kế vs mục tiêu, dự phóng cuối tháng; lệch > 10% → CEO tạo Việc khắc phục cho phòng | Code + CEO | A | → Việc | Hằng ngày |
| 5 | Nghiệm thu Việc: đóng khi có kết quả dữ liệu/bằng chứng; CEO lấy mẫu Việc đóng tay | Code + CEO | A | → `outcome` | Hằng ngày |
| 6 | Họp tuần: chốt 3 ưu tiên | Chủ | C | → Việc | Thứ Hai |
| 7 | Cuối tháng: đánh giá phòng ban (KPI đạt/không, nguyên nhân) → bài học | CEO → Chủ | A → B | → `org_playbook` | Ngày 1 |

## P13. Việc từ app phòng ban (ONE-114, `app_task`)
- App của phòng ban (đã kết nối ở Thiết lập › App kết nối) gửi danh sách việc đang chờ theo nhịp. Mỗi việc mới thành một Việc: cần chủ quyết → giao chủ; còn lại → nhân viên ít việc nhất của phòng. Hạn do app gửi (mặc định 24 giờ), quá hạn nhắc như mọi Việc.
- Một bước "Làm trong app phòng ban" (mức person): người phụ trách bấm "Mở việc này trong app" và làm trong app. Khi app không còn liệt kê việc đó, ONE tự đóng Việc ("Đã xử lý trong app"). Không bấm Xong ở ONE.
- DATA-CONTRACT §87.

## P-ONE. Quy trình của chính ONE (bán Office AI ONE)
| # | Bước | Ai | Mức | Trạng thái |
| --- | --- | --- | --- | --- |
| 1 | Lead từ form web ONE (có thông báo xử lý dữ liệu) | Code | A | Có (ONE-057, ONE-064) |
| 2 | Trả lời lead theo bảng giá, đề nghị lịch demo | Sales (ONE) | B | Có (ONE-057 PR2) |
| 3 | Demo, ký hợp đồng | Chủ | C | — |
| 4 | Mở khách hàng (onboard), nhập hồ sơ, nối nguồn | Chủ + code | A / C | Có (ONE-031) |
| 5 | Hóa đơn tháng theo gói, thu tiền khớp mã | Finance (ONE) | A / C phát hành | Có (ONE-038, ONE-051, ONE-058) |
| 6 | Theo dõi sử dụng: khách ít dùng 14 ngày → CSKH hỏi thăm | CSKH (ONE) | B | Cần C16 |
| 7 | Gia hạn/hủy: 30 ngày trước hạn → Sales; nợ phí → P6 | Sales/Finance (ONE) | B / C | Cần C16 |

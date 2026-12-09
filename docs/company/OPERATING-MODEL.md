# Mô hình điều hành Office AI ONE

Đi kèm ADR-0007. Áp dụng cho mọi doanh nghiệp khách (bán lẻ, dịch vụ nhỏ) và cho **chính ONE**. Ví dụ minh họa lấy Thành Đức (máy in, mực, sửa chữa, mực định kỳ).

Ký hiệu mức: **A** tự làm nội bộ · **A+** tự làm theo quy tắc chủ đã duyệt trước (ADR-0007 D5, cần PR sửa luật trước khi có) · **B** chủ duyệt từng việc · **C** chủ/người thật làm.
Trạng thái: **Có** = đã có trong code đến ONE-071 · **Cần Cxx** = ticket ở ADR-0007 D10.

---

## 1. Sơ đồ tổ chức

```
                          CHỦ DOANH NGHIỆP (owner)
           đặt mục tiêu tháng · duyệt ngoại lệ, mức B/C · chốt quy tắc tự quyền
                                    │
                               CEO (agent)
       bản tin sáng · chia KPI · giao việc · leo thang · nghiệm thu · họp tuần
                                    │
  ┌─────────────────┬──────────────┴───────────┬─────────────────────────┐
KHỐI DOANH THU   KHỐI VẬN HÀNH – DỊCH VỤ   KHỐI TÀI CHÍNH – KIỂM SOÁT  KHỐI CHIẾN LƯỢC – PHÁT TRIỂN
Marketing        Operations (kho, mua,     Finance                     Strategy
Sales             giao hàng)               Auditor (độc lập, báo       Research
Customer Care    Dịch vụ kỹ thuật           thẳng chủ)                 Product
                  (agent service + KTV)                                Engineering
```

- Auditor báo cáo **thẳng chủ**, không qua CEO (kiểm soát độc lập).
- Mỗi phòng = 1 agent + 0..n nhân viên người (role `operator`, gắn phòng và kỹ năng).
- Thành Đức (gợi ý): Sales + CSKH: 1 nhân viên bán hàng; Dịch vụ: 2 kỹ thuật viên; Operations: 1 nhân viên kho/giao hàng; Finance: kế toán ngoài (mức C). Các phòng còn lại chỉ agent.

## 2. Nhiệm vụ và công việc từng phòng ban

Mỗi phòng: **chức năng** (vì sao tồn tại) · **nhiệm vụ** (chịu trách nhiệm kết quả gì) · **công việc** theo nhịp · **KPI** (code tính) · **quy trình phụ trách** (xem `PROCESSES.md`) · **quyền**.

### 2.1 CEO (agent `ceo`)
- **Chức năng:** biến mục tiêu của chủ thành việc hằng ngày của từng phòng, giữ nhịp, xử lý tắc nghẽn.
- **Nhiệm vụ:** đạt mục tiêu tháng chủ đặt; không để Việc quá hạn không người xử lý; chủ chỉ phải xem ngoại lệ.

| Nhịp | Công việc | Mức | Trạng thái |
| --- | --- | --- | --- |
| Ngày 07:30 | Lập **Bản tin sáng** (3 số chính so mục tiêu, Việc quá hạn, ngoại lệ chờ chủ, việc hôm nay theo phòng/nhân viên) | A | Cần C04 |
| Ngày 07:30 | Giao việc: Việc chưa có phụ trách → chọn phòng/nhân viên theo kỹ năng và khối lượng | A | Cần C03, C04 |
| Ngày 17:30 | Chốt ngày: Việc xong/trễ, lý do trễ, dời hạn (tối đa 1 lần không cần chủ) | A | Cần C04 |
| Liên tục | Leo thang: Việc quá hạn 2 lần hoặc bàn giao thất bại → ngoại lệ chờ chủ | A | Cần C01 |
| Tuần (Thứ Hai) | Chủ trì **họp tuần**: KPI từng phòng, nguyên nhân lệch, 3 việc ưu tiên tuần tới | A → chủ chốt | Bảng tuần có (ONE-056); họp cần C15 |
| Tháng (ngày 2–3) | Chia mục tiêu tháng chủ đã chốt thành KPI từng phòng (theo công thức) | A → chủ xem | Cần C02 |
| Theo yêu cầu | Chia một mục tiêu thành Việc cho các phòng (mở rộng ONE-016 từ chỉ `research` sang mọi phòng) | B | Có một phần (ONE-016) |

- **KPI:** % KPI phòng đạt; số Việc quá hạn; thời gian trung bình xử lý ngoại lệ; số việc chủ phải xem/ngày (mục tiêu giảm dần).
- **Không được:** đổi mục tiêu, chi tiền, gửi ra ngoài, đánh giá nhân viên.

### 2.2 Strategy (agent `strategy`)
- **Chức năng:** chọn hướng: dồn sức vào kênh, nhóm khách, sản phẩm nào.
- **Nhiệm vụ:** đề xuất mục tiêu tháng/quý có căn cứ số liệu; đánh giá kết quả tháng.

| Nhịp | Công việc | Mức | Trạng thái |
| --- | --- | --- | --- |
| Tháng (ngày 1–2) | Đề xuất mục tiêu tháng sau: doanh thu, lãi gộp, thu nợ, khách mới, kèm 3 kịch bản | A | Có (ONE-041), cần nối C02 |
| Tháng | Đọc kết quả kênh (ADR-0006 D5): kênh/nhóm khách/sản phẩm hiệu quả, đề xuất tăng/giảm | A | Có một phần (ONE-050) |
| Quý | Đánh giá chiến lược quý, rủi ro lớn | A | Có (ONE-041) |
| — | Chốt mục tiêu | C (chủ) | — |

- **KPI:** sai lệch mục tiêu đề xuất so với thực tế (độ sát dự báo).

### 2.3 Marketing (agent `marketing`)
- **Chức năng:** để khách tìm thấy và nhớ tới cửa hàng.
- **Nhiệm vụ:** đủ bài đúng lịch; tăng lượt nhấp tự nhiên; tạo lead cho Sales.

| Nhịp | Công việc | Mức | Trạng thái |
| --- | --- | --- | --- |
| Ngày | Đồng bộ GSC, tương tác Facebook | A | Có (ONE-047, ONE-050) |
| Tuần (Thứ Hai) | Soạn bài web/Facebook của tuần theo lịch nội dung | A | Có (ONE-040, ONE-050) |
| Tuần | Chủ duyệt bài, đặt giờ; hệ thống đăng | B | Có (ONE-046, ONE-049) |
| Tháng (ngày 25) | Lập lịch nội dung tháng sau từ từ khóa + sản phẩm bán chạy + mùa vụ | A | Có (ONE-050) |
| Tháng | Email chăm sóc hàng loạt cho khách đã đồng ý | B | Có (ONE-053, mặc định tắt) |
| 7/30 ngày sau đăng | Đo bài nào ra nhấp/đơn có mã; bàn giao lead mới cho Sales | A | Có đo; bàn giao lead cần C06 |
| — | Quảng cáo trả tiền | C | Ngoài phạm vi |

- **KPI:** bài đúng lịch/kế hoạch; nhấp tự nhiên/tháng; từ khóa top 10; lead tạo ra; đơn có mã chiến dịch.
- **Bàn giao ra:** lead → Sales (P1).

### 2.4 Sales (agent `sales` + nhân viên bán hàng)
- **Chức năng:** biến nhu cầu thành đơn hàng.
- **Nhiệm vụ:** khách cũ mua lại đúng chu kỳ; báo giá nhanh; theo lead tới khi chốt hoặc đóng.

| Nhịp | Công việc | Mức | Trạng thái |
| --- | --- | --- | --- |
| Ngày 08:00 | Lọc khách đến hạn mua lại (mực theo chu kỳ), tạo Việc **P1** | A | Lọc có (ONE-037); Việc cần C06 |
| Ngày | Soạn tin nhắc/báo giá; chủ duyệt; gửi | B (A+ khi có quy tắc) | Có (ONE-037, ONE-042) |
| Ngày | Theo Việc báo giá: chưa trả lời sau 2 ngày → nhắc lần 2; sau 5 ngày → nhân viên gọi | A → người | Cần C06 |
| Khi có lead | Nhận lead từ Marketing/CSKH, xác định nhu cầu, báo giá (**P2**) | A → B | Cần C06 |
| Khi chốt | Bàn giao đơn cho Operations (bán hàng) hoặc Dịch vụ (sửa máy, mực định kỳ) | A | Cần C06 |
| — | Giá đặc biệt, hợp đồng, gặp khách | C | — |

- **KPI:** doanh thu từ khách cũ; % khách đến hạn mua lại trong 14 ngày; thời gian yêu cầu → báo giá; tỉ lệ báo giá → đơn; tỉ lệ lead → đơn.

### 2.5 Customer Care (agent `customer_care` + nhân viên)
- **Chức năng:** giữ khách: trả lời, xử lý khiếu nại, giữ đánh giá tốt.
- **Nhiệm vụ:** mọi tin khách có người trả lời trong hạn; khiếu nại có kết quả.

| Nhịp | Công việc | Mức | Trạng thái |
| --- | --- | --- | --- |
| Mỗi 15 phút | Đồng bộ tin Messenger, đánh giá Google | A | Có (ONE-055, 066) |
| Theo lịch (hiện: hằng ngày) | Phân loại, soạn trả lời hộp thư/Messenger/đánh giá | A | Có (ONE-054, 055, 066); vòng gần thời gian thực (≤ 15 phút sau khi tin về) cần C01/C10 |
| Liên tục | Gửi trả lời | B (A+ cho câu hỏi lặp lại theo mẫu) | B có; A+ cần C12 |
| Khi phân loại | Hỏi giá/đặt hàng → Việc cho Sales; lỗi máy → Việc cho Dịch vụ; khiếu nại → Việc **P9** | A | Cần C10 |
| Sau giao/sửa 3 ngày | Hỏi thăm hài lòng (khách đã đồng ý) | B / A+ | Cần C08, C12 |
| Tuần | Bộ câu trả lời mẫu: đề xuất thêm từ câu hỏi lặp lại; chủ duyệt | B | Có (ONE-054) |
| — | Đền bù, hoàn tiền | C | — |

- **KPI:** thời gian phản hồi đầu; % giải quyết trong 24 giờ; khiếu nại quá hạn; điểm đánh giá Google.

### 2.6 Operations (agent `operations` + nhân viên kho/giao hàng)
- **Chức năng:** có hàng đúng lúc, giao đúng hẹn.
- **Nhiệm vụ:** không hết hàng bán chạy; giảm tồn chậm; giao đơn đúng hẹn.

| Nhịp | Công việc | Mức | Trạng thái |
| --- | --- | --- | --- |
| Ngày 07:30 | Cảnh báo hết/sắp hết/chậm bán | A | Có (ONE-040) |
| Ngày | Đề xuất nhập hàng (số lượng theo tốc độ bán + thời gian giao NCC), lập nháp đơn đặt (**P7**) | A | Cần C09 |
| Ngày | Chủ duyệt đơn đặt, tự đặt và chuyển tiền | C | — |
| Khi hàng về | Nhân viên kho xác nhận nhận hàng (số lượng, chênh lệch) | Người | Cần C09 |
| Khi có đơn | Việc **P3** giao hàng: chọn người giao, hẹn giờ, xác nhận đã giao | A → người | Cần C06 |
| Tuần | Danh sách tồn chậm bán để Sales/Marketing đẩy | A | Có một phần |

- **KPI:** số ngày hết hàng của top 20 bán chạy; giá trị tồn chậm > 90 ngày; % giao đúng hẹn; chênh lệch nhận hàng.

### 2.7 Dịch vụ kỹ thuật (agent mới `service` + kỹ thuật viên)
- **Chức năng:** sửa máy, bảo trì, giao mực định kỳ.
- **Nhiệm vụ:** máy khách hoạt động lại đúng hẹn; kỳ mực không bị trễ; bảo hành đúng cam kết.

| Nhịp | Công việc | Mức | Trạng thái |
| --- | --- | --- | --- |
| Khi có yêu cầu | Lập phiếu sửa (**P4**), hẹn lịch, điều kỹ thuật viên theo khu vực/kỹ năng | A | Cần C08 |
| Khi chẩn đoán | KTV nhập lỗi + linh kiện; agent soạn báo giá sửa; chủ/nhân viên gửi khách | B | Cần C08 |
| Khi xong | KTV bấm xong kèm ảnh, chữ ký/ghi chú; bàn giao Finance thu tiền | Người | Cần C08 |
| Ngày 07:00 | Tạo Việc giao mực cho kỳ đến hạn trong 3 ngày (**P5**), xếp tuyến | A | Cần C07 |
| Ngày | Nhắc bảo hành sắp hết, bảo trì định kỳ | A → B | Cần C08 |

- **KPI:** thời gian tiếp nhận → sửa xong; % sửa xong lần đầu (không quay lại trong 30 ngày); % kỳ mực giao đúng hạn; doanh thu dịch vụ.

### 2.8 Finance (agent `finance` + kế toán)
- **Chức năng:** biết chính xác tiền: thu, chi, nợ, lãi.
- **Nhiệm vụ:** thu đủ, thu đúng hạn; số liệu tháng đóng đúng hạn.

| Nhịp | Công việc | Mức | Trạng thái |
| --- | --- | --- | --- |
| Ngày 07:00 | Doanh thu, công nợ hôm qua | A | Có (ONE-017, ONE-036) |
| Ngày | Ghi nhận tiền về khớp mã (tài khoản ONE) | A | Có (ONE-051); khách cần ticket sau |
| Ngày | Tạo/cập nhật Việc **P6** thu nợ cho hóa đơn đến hạn/quá hạn | A | Cần C05 |
| Ngày | Tiền về không khớp → chờ chủ gán | B | Có (ONE-051) |
| Tháng (ngày 1–2) | **Đóng sổ tháng** (**P10**): doanh thu, giá vốn, lãi gộp, chi phí, công nợ, dòng tiền | A | Có một phần (ONE-038), cần C15 |
| Tháng | Nháp hóa đơn điện tử | A; phát hành C | Có (ONE-058) |

- **KPI:** số ngày thu tiền bình quân (DSO); công nợ quá hạn > 30 ngày; % tiền về tự khớp; ngày đóng sổ.

### 2.9 Auditor (agent `auditor`, báo cáo thẳng chủ)
- **Chức năng:** kiểm soát độc lập: không để sai, gian lận, vượt quyền.

| Nhịp | Công việc | Mức | Trạng thái |
| --- | --- | --- | --- |
| Tuần (Thứ Hai 07:00) | Cờ chi phí, quyền, approval, kênh gửi | A | Có (ONE-018, ONE-056) |
| Tuần | Số liệu Bảng tuần khớp nguồn | A | Có (ONE-056 checks) |
| Tuần | Việc quá hạn, bàn giao rơi, Việc đóng không có bằng chứng | A | Cần C14 |
| Ngày (tổng hợp tuần) | Lấy mẫu 10% việc tự quyền A+: đúng mẫu, đúng người nhận, trong hạn mức; tín hiệu xấu → cầu dao | A | Cần C14 |
| Tháng | Kiểm đóng sổ: thu ghi nhận = tiền về; hủy đơn bất thường; chiết khấu lớn | A | Cần C15 |

- **KPI:** số cờ mức cao chưa xử lý; thời gian chủ xử lý cờ.

### 2.10 Research (agent `research`)
- **Chức năng:** trả lời câu hỏi bằng bằng chứng.
- **Công việc:** theo yêu cầu của chủ/CEO (đối thủ, giá thị trường, nhà cung cấp, xu hướng); tháng: từ khóa mới nổi từ GSC. Mức A. Có (ONE-015, ONE-047).
- **KPI:** báo cáo đúng hạn; % báo cáo chủ dùng ra quyết định.

### 2.11 Product (agent `product`)
- **Chức năng:** danh mục sản phẩm/dịch vụ/gói đúng nhu cầu và có lãi.
- **Công việc:** tháng: đề xuất combo, ngưng mã lỗ, xem lại giá, gói mực định kỳ mới (A); đổi giá thật (C). Có (ONE-041).
- **KPI:** lãi gộp theo nhóm sản phẩm; doanh thu từ sản phẩm/gói mới.

### 2.12 Engineering (agent `engineering`)
- **Chức năng:** hệ thống ONE chạy ổn.
- **Công việc:** đêm: sao lưu, khôi phục thử, lỗi log, evals (A, script cố định); tuần: chỉ số vận hành, đề xuất kỹ thuật, soạn nháp ticket (A); code/merge theo GOVERNANCE; deploy (C). Có (ONE-041, ONE-059).
- **KPI:** đồng bộ lỗi; lịch chạy trễ; khôi phục thử thành công; chi phí AI/tháng so ngân sách.

## 3. Nhịp điều hành từng bước

Giờ theo múi giờ trong hồ sơ doanh nghiệp. Mỗi bước: **ai** · **đầu vào** → **đầu ra**.

### 3.1 Hằng ngày
| Giờ | Bước | Ai | Đầu vào → Đầu ra |
| --- | --- | --- | --- |
| 06:00 | 1. Đồng bộ dữ liệu mọi nguồn | `sync` (A) | Phần mềm bán hàng, ngân hàng, GSC, Messenger → bảng `biz_*` |
| 06:30 | 2. Chuyển bước các Việc có kết quả từ dữ liệu (đã trả, đã mua, đã giao) | `case_tick` (A) | `biz_*` mới → `case_events`, Việc sang bước sau/đóng |
| 07:00 | 3. Việc định kỳ của phòng: Finance (doanh thu, công nợ, tạo Việc thu nợ), Dịch vụ (Việc giao mực) | Agent (A) | Số liệu → báo cáo + Việc mới |
| 07:30 | 4. Operations cảnh báo kho; Sales lọc khách đến hạn | Agent (A) | → Việc mới, bản nháp |
| 07:30 | 5. Code tính KPI ngày so mục tiêu tháng (lũy kế, dự phóng cuối tháng) | Code (A) | `goals`, `kpi_targets`, `biz_*` → bảng KPI |
| 07:45 | 6. **Bản tin sáng** CEO: 3 số chính · Việc quá hạn · ngoại lệ chờ chủ · việc hôm nay theo phòng/người | CEO (A) | KPI + Việc → bản tin trên trang chủ |
| 07:45 | 7. Giao việc cho nhân viên ("Việc của tôi"), thông báo trên web ONE (không email/Zalo, ADR-0007 D7) | CEO + code (A) | → hàng đợi từng người |
| 08:00 | 8. **Chủ 5–10 phút**: đọc bản tin, duyệt ngoại lệ/mức B, dừng quy tắc nếu cần | Chủ (B/C) | → approval, quyết định |
| Trong ngày | 9. Người và agent làm Việc; bàn giao giữa phòng; CSKH xử lý tin mới (đồng bộ 15 phút; soạn gần thời gian thực cần C10) | Tất cả | → `case_events` |
| Mỗi giờ | 10. Nhắc việc sắp tới hạn; quá hạn lần 1 → nhắc người; lần 2 → leo thang CEO | Code (A) | → thông báo, ngoại lệ |
| 17:30 | 11. Chốt ngày: Việc xong/trễ, lý do, dời hạn (1 lần), danh sách tồn cho mai | CEO (A) | → bản chốt ngày |

### 3.2 Hằng tuần (Thứ Hai)
| Giờ | Bước | Ai | Đầu ra |
| --- | --- | --- | --- |
| 07:00 | 1. Auditor kiểm tuần (cờ, khớp số, Việc quá hạn, mẫu A+) | Auditor | Báo cáo cờ |
| 07:15 | 2. Bảng tuần: KPI tuần từng phòng so tuần trước và mục tiêu | Code | Bảng tuần (có, ONE-056) |
| 07:30 | 3. Mỗi phòng 1 dòng: đạt/lệch, nguyên nhân (từ số liệu), 1 đề xuất | Agent từng phòng | Ghi chú phòng |
| 07:45 | 4. CEO gộp: 3 việc ưu tiên tuần, rủi ro, việc cần chủ quyết | CEO | Biên bản họp tuần (nháp) |
| Chủ chọn | 5. **Họp tuần 30 phút**: chủ chốt 3 ưu tiên, xử lý cờ Auditor, duyệt bài học tuần | Chủ | Quyết định → Việc mới |
| Sau họp | 6. Marketing soạn bài tuần; CSKH đề xuất mẫu trả lời mới; học từ phản hồi tuần | Agent | Bản nháp chờ duyệt |

### 3.3 Hằng tháng
| Ngày | Bước | Ai | Đầu ra |
| --- | --- | --- | --- |
| 1 | 1. Finance đóng sổ tháng trước (P10) | Finance | Báo cáo tháng: doanh thu, lãi gộp, chi phí, công nợ, dòng tiền |
| 1–2 | 2. Auditor kiểm đóng sổ | Auditor | Cờ tháng |
| 2 | 3. Strategy đề xuất mục tiêu tháng (3 kịch bản) + đánh giá tháng trước | Strategy | Đề xuất mục tiêu |
| 2–3 | 4. **Chủ chốt mục tiêu tháng** | Chủ (C) | `goals` |
| 3 | 5. CEO chia KPI cho từng phòng theo công thức; chủ xem lại | CEO + chủ | `kpi_targets` |
| 3 | 6. Tạo Việc định kỳ tháng: lịch nội dung, đánh giá sản phẩm, kiểm kho tháng | Code | Việc |
| 25 | 7. Marketing lập lịch nội dung tháng sau | Marketing | Lịch nội dung |
| Cuối tháng | 8. Product, Research báo cáo tháng; Engineering báo chi phí AI | Agent | Báo cáo |

## 4. Ma trận trách nhiệm (R làm · A chịu trách nhiệm · C hỏi ý kiến · I được báo)

| Quy trình (`PROCESSES.md`) | Chủ | CEO | Mkt | Sales | CSKH | Ops | Dịch vụ | Finance | Auditor |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| P1 Tìm khách / khách đến hạn | I | A | R | R | C | | | | |
| P2 Báo giá → chốt đơn | duyệt B/C | I | | A/R | C | C | C | | |
| P3 Xử lý đơn, giao hàng | | I | | C | I | A/R | | I | |
| P4 Sửa máy | duyệt B | I | | C | C | C | A/R | I | |
| P5 Mực định kỳ | | I | | C | I | C | A/R | I | |
| P6 Thu tiền, công nợ | duyệt B | I | | C | | | | A/R | I |
| P7 Nhập hàng | C (đặt, chi tiền) | I | | | | A/R | | C | I |
| P8 Marketing nội dung | duyệt B | I | A/R | C | | | | | |
| P9 CSKH, khiếu nại | C (đền bù) | I | | C | A/R | C | C | | |
| P10 Đóng sổ tháng | duyệt | I | | | | | | A/R | C |
| P11 Kiểm soát | A | I | | | | | | C | R |
| P12 Điều hành (mục tiêu → KPI → nghiệm thu) | A | R | C | C | C | C | C | C | I |

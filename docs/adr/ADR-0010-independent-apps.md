# ADR-0010 — App tự chạy đủ, ONE chỉ đề xuất, chủ duyệt rồi mới giao

- Trạng thái: **Founder đồng ý nội dung** trên thẻ quyết định trong kênh dự án ngày 29/12/2026 lúc 21:10 (giờ VN): "Duyệt, làm lần lượt đợt 1 → 3". Có hiệu lực khi PR merge sau review độc lập PASS.
- Ngày: 29/12/2026 · Ticket: ONE-239 (đợt 2)
- Thay: ADR-0009 luật D2.2 ("mỗi quyết định chỉ một nơi ra") và các dòng liên quan của D1, D3, D4 (bảng dưới). Giữ: D2.1 (mỗi dữ liệu một nơi gốc), D2.3 (mỗi kênh gửi một app).

## Bối cảnh
ADR-0009 đặt ONE làm nơi quyết cho cả hệ thống, app chỉ thực thi. Hệ quả: ONE tắt thì nhiều việc của app đứng (nhắc nợ, nhắc mực, hỏi thăm sau sửa, ghi khách hỏi), và kế hoạch ONE tự lập vào thẳng app trước khi chủ xem. Founder 29/12/2026: "tôi muốn 2 app chạy độc lập tất cả chức năng, ONE làm nhiệm vụ lấy thông tin và phân tích, đưa ra kế hoạch hành động cho toàn hệ thống, tôi xem và nhấn duyệt sau đó mới triển khai cho 2 app thực hiện, luồng này độc lập với việc tự động trên 2 app"; "app phân rõ việc do ONE giao".

## Quyết định: năm luật
1. **App tự đủ.** Mọi chức năng của app chạy theo cài đặt trong app. App không hỏi ONE để được làm việc của mình. ONE tắt thì app không đổi gì.
2. **ONE đọc, phân tích, đề xuất.** ONE không sửa cài đặt, lịch hay trần của app.
3. **Một cổng duyệt.** Việc ONE tự nghĩ ra không sang app trước khi chủ bấm duyệt trên ONE. Kế hoạch không được trả lời trước hạn thì hết hiệu lực, không tự giao.
4. **Làn riêng.** Việc ONE giao nằm trong app với nhãn "ONE giao", công tắc nhận riêng, trần riêng.
5. **Việc app tự làm được ưu tiên.** Khi hai làn đụng nhau (cùng khách, cùng ngày cùng kênh), app bỏ hoặc dời việc của ONE và báo lý do về ONE.

Việc do **người** làm trên ONE (lập lịch nội dung bằng tay, đổi số bài mỗi tuần, đặt hoặc chia chỉ tiêu, gửi chiến dịch, bấm gửi một tin Zalo, duyệt một câu trả lời đánh giá) đã là quyết định của người đó: đi sang app ngay như trước, không qua cổng lần hai. Việc nội bộ trong ONE (kế hoạch ngày tự tạo Việc, Việc tuần) không sang app nên giữ như chủ chọn 19/12.

## Chốt cũ được thay
| Ngày | Chốt cũ | Sau ADR này |
| --- | --- | --- |
| 11/12 | Khách hỏi chỉ ghi ở ONE | Ghi ở app hay ONE đều được, ghép theo mã nguồn, không đếm đôi |
| 13–14/12 | ONE quyết nhắc nợ, nhắc mực; app chỉ gửi | App tự nhắc theo cài đặt của app. ONE muốn nhắc thêm thì chủ bấm từng tin |
| 14/12 | Bản tin sáng chỉ giữ bản ONE | App gửi bản của app |
| 15/12 | App hỏi công tắc ở ONE trước mỗi tin | Tin của app theo công tắc trong app; công tắc ONE áp cho tin ONE giao |
| 16/12 | ONE chọn khách hỏi thăm sau sửa (ZNS) | App tự chọn. ONE thôi mở lượt mới; lượt đã giao trước đó vẫn nhận kết quả hoặc tự hết hạn |
| 19/12 | Kế hoạch tháng và giao bù tự vào lịch, app tự nhận | Phải duyệt mới sang app |
| 20/12 | ONE chia chỉ tiêu, app khóa ô | Ô không khóa; số trong kế hoạch ONE tự lập chỉ sang app khi chủ duyệt |

## Triển khai
- **Đợt 1** (hai app): gỡ mười chỗ phụ thuộc ONE, chặn trùng trong app, nhãn "ONE giao".
- **Đợt 2** (ONE-239, DATA-CONTRACT §161): cổng duyệt trong ONE.
- **Đợt 3** (ONE-240, DATA-CONTRACT §162): màn "Việc ONE giao" trong hai app, công tắc nhận theo loại, trần riêng, lý do bỏ; ONE đọc nhật ký tin và lịch bài 14 ngày của app; báo cáo so hai nguồn; app nhắn chủ khi có kế hoạch chờ duyệt.

Dữ liệu trước ngày đổi (lịch nội dung, chỉ tiêu ONE đã giao) coi như đã duyệt.

## Hệ quả
- Thêm một loại việc ONE tự giao app thì phải đi qua cổng ở luật 3; đường khác cần ADR mới.
- Hai làn cùng chạy nên có thể trùng; luật chống trùng nằm trong app để vẫn đúng khi ONE tắt.
- Chủ không mở ONE thì phần ONE đề xuất không chạy. Đó là chủ ý: app vẫn tự chạy phần của mình.

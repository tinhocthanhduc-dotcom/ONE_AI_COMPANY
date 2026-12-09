# Quy trình chuẩn từng phòng ban (Office AI ONE)

> Bổ sung 09/12/2026 (ADR-0007): nhiệm vụ, công việc theo nhịp và KPI từng phòng ban ở `docs/company/OPERATING-MODEL.md`; quy trình nghiệp vụ đầu–cuối (thu nợ, sửa máy, mực định kỳ, nhập hàng…) ở `docs/company/PROCESSES.md`. Tài liệu này giữ vai trò danh mục bước tự động hóa và công cụ.

Đi kèm ADR-0006. Mức: **A** tự làm (chỉ ghi nội bộ) · **B** chờ owner duyệt rồi hệ thống làm · **C** chủ/người thật làm ngoài hệ thống. "Có" = đã có trong code đến ONE-044; "Cần" = ticket đề xuất (ADR-0006 D9).

Nhịp chung: lịch chạy (ONE-039) tạo task theo giờ hồ sơ → agent đọc số liệu do code tính → báo cáo/bản nháp → chủ duyệt các việc mức B trên trang Chờ duyệt → worker thực hiện → kết quả đồng bộ về → agent tuần sau đọc kết quả.

Áp dụng cho mọi doanh nghiệp khách (bán lẻ, dịch vụ nhỏ) và cho **chính ONE** (ONE là một tổ chức trong hệ thống, có sổ cái riêng – ADR-0004).

---

## 1. Marketing
**Mục tiêu:** có khách tìm thấy cửa hàng (web, Facebook, Google), đo được bài nào ra khách.

| # | Bước | Mức | Công cụ | Trạng thái |
| --- | --- | --- | --- | --- |
| 1 | Đồng bộ từ khóa thật: truy vấn, trang, hiển thị, nhấp, CTR, vị trí (16 tháng gần nhất, mỗi ngày) | A | Google Search Console API `searchanalytics.query`, scope `webmasters.readonly` | Cần ONE-047 |
| 2 | Chọn từ khóa cơ hội: hiển thị cao + vị trí 5–20 + CTR thấp; truy vấn có ý định mua; từ khóa theo sản phẩm bán chạy | A | Hàm số liệu (code) + agent Marketing giải thích | Cần ONE-047 |
| 3 | Lập **lịch nội dung tháng**: mỗi tuần N bài web + M bài Facebook, gắn từ khóa/sản phẩm/mùa vụ | A | Code lập lịch (từ khóa GSC + sản phẩm bán chạy), admin sửa | Có (ONE-050) |
| 4 | Soạn bài web SEO và bài mạng xã hội theo lịch | A | Agent Marketing (bộ lọc giá/link/SĐT) | Có (ONE-040) |
| 5 | Chủ sửa và **duyệt từng bài** (chọn nhiều, mỗi bài một approval), đặt giờ đăng | B | Trang Chờ duyệt | Cần ONE-046/049 |
| 6 | Đăng/hẹn giờ lên WordPress (`status=future`) | B | WordPress REST API + Application Password, user Author riêng | Cần ONE-046 |
| 7 | Đăng/hẹn giờ lên Facebook Page (`scheduled_publish_time` 10 phút–30 ngày) | B | Graph API `/{page_id}/feed`, `pages_manage_posts` | Cần ONE-049 |
| 8 | Gắn mã chiến dịch (UTM) vào mọi link | A | Code | Có (ONE-050; link Facebook về website) |
| 9 | Đo sau 7/30 ngày: nhấp GSC theo trang, tương tác Facebook, đơn có mã | A | GSC, Facebook insights, `biz_orders` | GSC theo trang + đơn có mã + tương tác Facebook: có (ONE-050) |
| 10 | Chạy quảng cáo trả tiền | C | Chủ tự chi trên Meta/Google Ads; agent chỉ đề xuất | Ngoài phạm vi |

**Thước đo:** số bài đăng đúng lịch; nhấp tự nhiên từ Google/tháng; từ khóa vào top 10; tương tác/bài; đơn có mã chiến dịch.

## 2. Sales (bán hàng)
**Mục tiêu:** khách cũ mua lại đúng chu kỳ, báo giá nhanh, khách mới được theo dõi tới khi chốt.

| # | Bước | Mức | Công cụ | Trạng thái |
| --- | --- | --- | --- | --- |
| 1 | Đồng bộ đơn, khách, công nợ mỗi giờ | A | KiotViet/Sapo API (chỉ đọc) hoặc Excel/Sheets | Excel/Sheets có; KiotViet cần ONE-048 |
| 2 | Lọc khách đến hạn mua lại / sắp đến / lâu không mua | A | Agent Sales (ONE-037) | Có |
| 3 | Soạn tin nhắc + báo giá | A | Agent Sales | Có |
| 4 | Chủ duyệt và gửi email lẻ | B | Kênh email SMTP (ADR-0005) | Có (ONE-042) |
| 5 | Gửi qua Zalo OA (khách đã quan tâm OA, trong 7 ngày tương tác với OpenAPI) | B | Zalo OA API (gói Tăng trưởng trở lên) | Cần ONE-043 |
| 6 | Ghi khách tiềm năng mới (form web, tin nhắn, giới thiệu), trạng thái phễu | A | Bảng lead + form | Cần ONE-057 |
| 7 | Gọi điện, gặp mặt, chốt giá đặc biệt, ký hợp đồng | C | Chủ | — |

**Thước đo:** tỉ lệ khách đến hạn quay lại mua trong 14 ngày; doanh thu từ khách cũ; thời gian từ yêu cầu tới báo giá; tỉ lệ lead → đơn.

## 3. Customer Care (chăm sóc khách hàng – tách khỏi Sales)
**Mục tiêu:** trả lời nhanh, giải quyết khiếu nại, giữ đánh giá tốt.

| # | Bước | Mức | Công cụ | Trạng thái |
| --- | --- | --- | --- | --- |
| 1 | Nhận tin đến từ Zalo OA, Facebook Page, hộp thư hỗ trợ; đánh giá Google | A | Webhook Zalo/Meta, IMAP chỉ đọc, Business Profile API | Cần ONE-054/055 |
| 2 | Phân loại (hỏi giá, đặt hàng, kỹ thuật, khiếu nại, khác), độ ưu tiên, hạn trả lời | A | Agent Customer Care | Cần ONE-054 |
| 3 | Soạn trả lời từ hồ sơ doanh nghiệp + bộ câu trả lời mẫu đã duyệt | A | Agent Customer Care | Cần ONE-054 |
| 4 | Duyệt và gửi trả lời | B | Kênh tương ứng | Cần ONE-043/054 |
| 5 | Câu hỏi lặp lại khớp mẫu đã duyệt sẵn → tự gửi (chủ bật riêng, mặc định tắt) | A* | Như trên, trong khung 24/48 giờ của nền tảng | Cần ONE-054 |
| 6 | Email chăm sóc hàng loạt theo phân khúc (cảm ơn, nhắc bảo trì, khuyến mãi) cho khách **đã đồng ý** | B | Brevo API, hủy nhận một chạm, sổ đồng ý | Cần ONE-052/053 |
| 7 | Bồi thường, đổi trả bằng tiền | C | Chủ | — |

**Thước đo:** thời gian phản hồi đầu; tỉ lệ giải quyết trong 24 giờ; khiếu nại quá hạn; điểm đánh giá Google; tỉ lệ hủy nhận/báo spam (< 0,1%).

## 4. Operations (vận hành, kho)
| # | Bước | Mức | Công cụ | Trạng thái |
| --- | --- | --- | --- | --- |
| 1 | Đồng bộ tồn kho | A | KiotViet/Sapo, Excel/Sheets | Có (Excel/Sheets); cần ONE-048 |
| 2 | Cảnh báo hết hàng, sắp hết, chậm bán | A | Agent Operations | Có (ONE-040) |
| 3 | Đề xuất số lượng nhập theo tốc độ bán + thời gian giao của nhà cung cấp | A | Hàm số liệu + agent | Cần (mở rộng ONE-048) |
| 4 | Soạn đơn đặt hàng nhà cung cấp (bản nháp) | A | Agent Operations | Cần (sau) |
| 5 | Gửi đơn đặt hàng / chuyển tiền nhà cung cấp | C | Chủ | — |

**Thước đo:** số ngày hết hàng của sản phẩm bán chạy; giá trị tồn chậm bán; vòng quay tồn kho.

## 5. Finance (tài chính)
| # | Bước | Mức | Công cụ | Trạng thái |
| --- | --- | --- | --- | --- |
| 1 | Chi phí AI, ngân sách agent | A | cost_report | Có |
| 2 | Doanh thu, công nợ phải thu từ dữ liệu bán hàng | A | biz_metrics | Có (ONE-036) |
| 3 | Sổ cái của ONE: gói, hóa đơn, thu tiền, chi phí, lãi lỗ, vốn | A | ledger (ADR-0004) | Có (ONE-038) |
| 4 | **Tiền vào tài khoản ngân hàng tự ghi nhận**, khớp theo mã trong nội dung chuyển khoản với hóa đơn/công nợ | A | SePay hoặc Casso webhook (chỉ đọc biến động) | Cần ONE-051 |
| 5 | Tiền không khớp mã → danh sách chờ chủ gán tay | B | Trang Đối soát | Cần ONE-051 |
| 6 | Nhắc công nợ quá hạn (bản nháp cho Sales/CSKH gửi) | A→B | Agent Finance + kênh gửi | Có một phần |
| 7 | Bản nháp hóa đơn điện tử, xuất file cho phần mềm hóa đơn | A | Xuất file | Cần ONE-058 |
| 8 | Phát hành hóa đơn, chi tiền, nộp thuế | C | Kế toán/chủ | — |

**Thước đo:** số ngày từ hóa đơn tới thu tiền; công nợ quá hạn; tỉ lệ giao dịch tự khớp; lãi gộp tháng.

## 6. Strategy (chiến lược)
| # | Bước | Mức | Trạng thái |
| --- | --- | --- | --- |
| 1 | Mục tiêu tháng/quý từ số liệu và sổ ONE | A | Có (ONE-041) |
| 2 | Đọc kết quả kênh (ADR-0006 D5) để đề xuất dồn sức vào kênh/nhóm khách/sản phẩm hiệu quả | A | Cần ONE-050 |
| 3 | Chủ chốt mục tiêu | C | — |

## 7. Research (nghiên cứu)
| # | Bước | Mức | Trạng thái |
| --- | --- | --- | --- |
| 1 | Báo cáo bằng chứng theo câu hỏi của chủ (đối thủ, xu hướng, nhà cung cấp) | A | Có (ONE-015) |
| 2 | Từ khóa mới nổi từ GSC (truy vấn mới xuất hiện tăng nhanh) | A | Cần ONE-047 |

## 8. Product (sản phẩm, gói dịch vụ)
| # | Bước | Mức | Trạng thái |
| --- | --- | --- | --- |
| 1 | Đề xuất cải tiến, combo, ngưng sản phẩm, xem lại giá | A | Có (ONE-041) |
| 2 | Đổi giá thật trên phần mềm bán hàng/web | C | Ngoài phạm vi (không ghi ngược nguồn) |

## 9. CEO
| # | Bước | Mức | Trạng thái |
| --- | --- | --- | --- |
| 1 | Chia mục tiêu thành task con chờ duyệt | B | Có (ONE-016) |
| 2 | **Bảng điều hành tuần**: KPI mọi phòng ban, việc chờ duyệt, cờ Auditor, 3 việc nên làm tuần tới | A | Cần ONE-056 |

## 10. Auditor (kiểm soát)
| # | Bước | Mức | Trạng thái |
| --- | --- | --- | --- |
| 1 | Cờ kiểm soát chi phí, quyền, approval | A | Có (ONE-018) |
| 2 | Kiểm thêm kênh ra ngoài: tỉ lệ duyệt/từ chối, thư bị trả về, báo spam, hủy nhận chưa xử lý, token sắp hết hạn | A | Cần (cùng ONE-053/056) |
| 3 | Kiểm số liệu bảng điều hành khớp nguồn | A | Cần ONE-056 |

## 11. Engineering (kỹ thuật)
| # | Bước | Mức | Trạng thái |
| --- | --- | --- | --- |
| 1 | Chỉ số vận hành (task, sync, lịch, chi phí) và đề xuất kỹ thuật | A | Có (ONE-041) |
| 2 | Sao lưu đêm, khôi phục thử, đếm lỗi log, evals model giả — script cố định không model ([OPS-NIGHTLY.md](OPS-NIGHTLY.md)) | A | Có (ONE-059 PR1) |
| 2b | CLI chạy không người (Claude Code / Codex) chỉ đọc kết quả kiểm đêm, tóm tắt cho Engineering | A | Cần ONE-059 PR2 (ADR-0006 D10) |
| 3 | Soạn nháp ticket từ đề xuất | A | Cần ONE-059 |
| 4 | Viết code, review, merge | theo GOVERNANCE | Claude viết + review độc lập |
| 5 | Deploy production | C | Founder |

## 12. Công cụ cần thêm — tóm tắt
| Công cụ | Dùng cho | Chi phí (kiểm 08/12/2026) | Ghi chú |
| --- | --- | --- | --- |
| Google Search Console API | Marketing, Research | Miễn phí | Scope chỉ đọc; tối đa 25.000 dòng/lần |
| WordPress REST API | Marketing | Miễn phí | Application Password cho user Author riêng |
| Facebook Graph API (Pages) | Marketing, CSKH | Miễn phí | Cần app Meta; xem điểm chốt 3 ADR-0006 |
| KiotViet / Sapo API | Sales, Ops, Finance | Theo gói phần mềm của khách | Client ID + mã bảo mật do chủ tạo trong phần mềm |
| SePay / Casso | Finance | Theo gói | Webhook biến động số dư, chỉ đọc |
| Brevo (email hàng loạt) | CSKH, Marketing | Có gói miễn phí giới hạn | Cần tên miền có SPF/DKIM/DMARC |
| Zalo OA API | Sales, CSKH | Gói Tăng trưởng 2,5 triệu/năm trở lên | OpenAPI gửi tin tư vấn trong 7 ngày từ tương tác cuối |
| Google Business Profile API | CSKH | Miễn phí, phải xin quyền | Hồ sơ đã xác minh > 60 ngày |
| Claude Code / Codex CLI | Engineering | Theo lượng dùng API | User riêng, chỉ đọc, có trần chi |
| Máy chủ AI riêng (GPU 24–32 GB) | Tất cả việc đơn giản | Đầu tư phần cứng (mức C) | Sau khi đo đạt ngưỡng (ADR-0006 D10) |

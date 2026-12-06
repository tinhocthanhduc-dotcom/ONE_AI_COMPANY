# ONE AI COMPANY | Bàn giao Sprint 00
Ngày 06/12/2026 · Bổ sung cho ONE_AI_COMPANY_Bootstrap_v0.1.zip, không thay thế quy chế trong bộ gốc.

## Phạm vi triển khai
Xây nền Cấp 2 nhưng chỉ nghiệm thu một luồng kỹ thuật trước: một bản sao sạch của repo có thể chạy API, web hiển thị tình trạng API, và PostgreSQL thử nghiệm. Không dựng thêm ERP/CRM, Agent runtime, tự động gửi tin, thanh toán hay bộ điều phối Codex/Claude ở Sprint 00. Không dùng chung dữ liệu, secrets hoặc hạ tầng production Thành Đức. Dùng dữ liệu giả. Không tự phát sinh phí, cấp quyền, merge hay deploy.

## Bàn giao cho Codex | ONE-000
```text
Lead developer cho ONE_AI_COMPANY, nhiệm vụ ONE-000. Đọc README.md, AGENTS.md, CLAUDE.md, docs/GOVERNANCE.md, docs/ARCHITECTURE.md, tasks/ONE-000.md và tasks/REVIEW.md trong bộ Bootstrap.
Kiểm tra Git, Python, Node và Docker/Compose. Báo phần thiếu, không tự cài phần mềm hệ thống. Khởi tạo FastAPI GET /health, Next.js trang trạng thái và PostgreSQL trên Compose bằng dữ liệu giả. Ghi chính xác /health kiểm tra những gì; trang web không được hiện xanh khi API không phản hồi. Thêm lockfiles, .env.example, .gitignore và CI lint/test/build với quyền tối thiểu. Viết lệnh chạy, dừng và test trong README. Chạy qua một clone sạch nếu đủ môi trường; ghi rõ bước nào chưa chạy.
Làm trên feat/one-000-bootstrap. Mở PR vào main nếu đủ quyền; không merge hoặc deploy. Trả: base/head SHA, link PR, lệnh test và kết quả, rủi ro còn lại, cách quay lui. Không mở rộng sang ONE-001.
```

## Bàn giao cho Claude Code | Đánh giá độc lập
```text
Đọc PR ONE-000 ở đúng base SHA và head SHA do Codex bàn giao. Không sửa code trên nhánh của Codex. Kiểm tra phạm vi, khả năng chạy từ clone sạch, thông báo khi API lỗi, pin dependency, quyền CI, secrets và dữ liệu thử. Chạy lại smoke test và CI tương đương trong môi trường biệt lập nếu có; không chạy PR với credentials production. Báo tiếng Việt: head SHA, PASS / CHANGES_REQUIRED / BLOCKED, bằng chứng file:dòng, kết quả đã chạy/chưa chạy và lý do. Không PASS khi còn lỗi Critical/High hoặc thiếu bằng chứng ở tiêu chí bắt buộc. Không merge/deploy.
```

## Cổng nghiệm thu của Dot và anh Tuấn
- Cấu hình mẫu, lockfiles và README đủ để clone sạch, chạy Compose, dừng môi trường thử an toàn.
- API trả 200; trang trạng thái phản ánh cả lúc API chạy và lúc không kết nối được; PostgreSQL thử nghiệm lên khỏe.
- CI lint/test/build xanh. Kết quả kiểm toán PASS đúng head SHA hiện tại. Commit mới thì xác minh lại.
- Không dữ liệu thật, secrets, chi phí, cấu hình deploy production hay tác vụ ngoài phạm vi.
- Anh Tuấn quyết định merge; Dot nhận hai kết quả, đối chiếu và đề xuất việc kế tiếp.

## Luồng thí điểm kinh doanh để đo trước khi mở rộng
Đề xuất: ONE Marketing, từ brief sản phẩm máy in đến nháp bài SEO có nguồn và checklist duyệt. Dùng thông tin sản phẩm công khai hoặc dữ liệu giả; người duyệt quyết định đăng, không tự cập nhật website. So sánh một lô thử với cách làm hiện tại: phút thao tác của người, chi phí AI theo bài, số lỗi thông số và số bài đạt ngay vòng đầu. Chưa cam kết đầu tư theo con số dự kiến trong cuộc trò chuyện; đo thực tế rồi mới mở thêm nghiệp vụ.

## Trạng thái bàn giao
Đã đọc và kiểm tra tính toàn vẹn ZIP. Chưa thấy repo qua GitHub đã kết nối; chưa có nhánh, PR hoặc báo cáo chạy test. Bước mở khóa: xác nhận repo riêng tư hiện có, hoặc xác nhận chủ repo mới. Không chuyển Bootstrap vào THANHDUC-APP.

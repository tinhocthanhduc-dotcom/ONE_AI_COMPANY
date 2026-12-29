# Roadmap 180 ngày — mục tiêu đề xuất
| Sprint | Ngày | Đầu ra | Gate |
|---|---|---|---|
| 0 | 1–7 | Repo, quy tắc, CI, môi trường dev, health API, khung web | Clean checkout chạy được, CI xanh, review PASS |
| 1 | 8–21 | Org, RBAC, task state, audit, API | Test tenant isolation, deny-by-default, migrations |
| 2 | 22–35 | Worker, lease, retry, approval, budget ledger | Crash/retry không nhân đôi; quá hạn mức bị chặn |
| 3 | 36–49 | Dev dispatcher, Codex/Claude handoff, cost dashboard | 5 ticket thử, không auto merge, cancel/timeout hoạt động |
| 4 | 50–70 | Model gateway, CEO/Research/Finance/Auditor, evidence report | ≥10 case đánh giá, nguồn & chi phí, human approval |
| 5 | 71–90 | Chọn 1 cơ hội, MVP, khách thử | 10 phỏng vấn, ≥2 khách trả tiền là mục tiêu |
| 6 | 91–120 | Sales, delivery, support, báo cáo | Đo biên đóng góp và time/khách, backup restore |
| 7 | 121–150 | Chuẩn hóa, thêm khách, tách đơn vị kinh doanh | Cách ly tenant, SLA thực đo, chi phí có kiểm soát |
| 8 | 151–180 | Load/security audit, Level 3 assessment | 3 tháng dòng tiền dương, MRR 30 triệu, dự phòng 3 tháng là mục tiêu, không tự động mở rộng |

Nghiên cứu thị trường song song từ tuần đầu, không đợi ONE OS. Giải ngân trần đề xuất: 12+10+10+4+4=40 triệu trong 5 tháng, giữ 10 triệu dự phòng; kế hoạch phải được điều chỉnh theo chi phí thực và doanh thu. Không giải ngân nếu chưa duyệt. Gate không đạt thì sửa hoặc thu hẹp, không tự tăng vốn.

## Mục tiêu dự án và lộ trình gần (cập nhật 08/12/2026, ONE-042)
ONE là một công ty tự vận hành với một người chủ và các phòng ban là agent, đủ vòng đời: tìm khách, bán hàng, phục vụ khách, ghi doanh thu, chi phí, lãi/vốn của chính ONE. Chủ duyệt mọi việc gửi ra ngoài, chi tiền, ký hợp đồng. ONE là nền tảng phục vụ nhiều doanh nghiệp; Thành Đức là khách hàng thử đầu tiên, nên code và prompt không viết cứng cho một ngành.

1. ONE-036 số liệu bán hàng/kho/công nợ cho agent — xong.
2. ONE-037 agent Sales/Chăm sóc khách hàng: lọc khách đến hạn mua lại, soạn tin nhắc và báo giá, chủ duyệt và tự gửi — xong.
3. ONE-038 sổ cái của chính ONE: gói dịch vụ, hóa đơn, thu tiền, chi phí, lãi lỗ, vốn (ADR-0004); Finance/Auditor theo dõi ONE — xong.
4. ONE-039 lịch chạy agent tự động theo múi giờ hồ sơ, trong ngân sách, chỉ tạo việc nội bộ — xong.
5. ONE-040 agent Marketing (bản nháp bài website SEO, bài mạng xã hội; chủ duyệt rồi tự đăng) và Operations (hết hàng, sắp hết, chậm bán; chỉ cảnh báo nội bộ) — xong.
6. ONE-041 agent Strategy (mục tiêu tháng/quý từ số liệu và sổ ONE), Product (cải tiến sản phẩm, gói dịch vụ), Engineering (đề xuất kỹ thuật, không sửa code hay deploy): đủ 11 phòng ban — xong.
7. ONE-042 gửi email có chủ duyệt (ADR-0005): bản nháp Sales/CSKH, Marketing → chủ nhập người nhận, sửa, duyệt → worker gửi qua SMTP (mặc định tắt), 30 thư/ngày, lỗi mơ hồ không gửi lại — ticket này.
8. ONE-043 Zalo OA (khi chủ có OA đã xác thực).
9. ONE-045 ADR-0006 tự động hóa toàn bộ phòng ban: mức tự động A/B/C, khung kênh ra ngoài chung, bí mật kênh theo khách, nguồn đọc mới (Search Console, KiotViet/Sapo, ngân hàng), đo kết quả, sổ đồng ý nhận tin, tách Customer Care, CLI nội bộ và lộ trình model chạy tại chỗ. Quy trình từng phòng ban: `docs/automation/DEPARTMENTS.md`. Thứ tự ticket ONE-046…060 ở ADR-0006 D9; Founder đồng ý 08/12/2026 22:58.
10. ONE-072 ADR-0007 từ bộ công cụ thành công ty tự vận hành: mô hình điều hành (chủ → CEO → 4 khối → phòng ban + nhân viên người), đơn vị "Việc" theo quy trình có bước/hạn/kết quả đo bằng dữ liệu, bàn giao giữa phòng ban, nhịp ngày/tuần/tháng, tự quyền A/A+/B/C (A+ cần PR sửa luật trước), trí nhớ khách và học từ phản hồi có chủ duyệt, phiếu sửa máy/mực định kỳ/nhập hàng. Nhiệm vụ từng phòng: `docs/company/OPERATING-MODEL.md`; quy trình từng bước: `docs/company/PROCESSES.md`. Ticket C01–C17 theo 5 đợt (ADR-0007 D10) — Founder đồng ý 09/12/2026.
11. ONE-201 ADR-0009 phân vai ONE và app phòng ban: ONE là bộ não (mục tiêu, quyết định, Việc, KPI, báo cáo), app QL là sổ gốc + kênh Zalo, app MKT là xưởng nội dung + kênh công khai; ba luật (một nơi gốc, một nơi quyết, một app mỗi kênh); 7 chỗ còn chồng dọn lần lượt — Founder đồng ý 20/12/2026.
12. ONE-239 ADR-0010 app tự chạy đủ, ONE chỉ đề xuất: hai app không phụ thuộc ONE; kế hoạch ONE tự lập phải được chủ duyệt mới sang app, đi làn riêng "ONE giao"; việc app tự làm được ưu tiên. Ba đợt — Founder đồng ý 29/12/2026.

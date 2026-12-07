# Review template — Claude Code
Input: ticket ID, base SHA, head SHA, diff, CI results. Kiểm tra đúng snapshot PR, mặc định read-only. Đối chiếu phạm vi và acceptance từng mục. Kiểm tra auth, tenant isolation, secret, lỗi concurrency/idempotency nếu liên quan, migration/rollback, test coverage theo rủi ro. Không chạy code không tin cậy có quyền secret; nếu không có sandbox, ghi chưa chạy.

Output:
- Verdict: PASS / CHANGES_REQUIRED / BLOCKED
- Ticket + head SHA
- Findings: severity (critical/high/medium/low), file:line, bằng chứng, cách tái hiện, đề xuất sửa
- Acceptance matrix: pass/fail/not verified
- Tests run / not run, lý do
- Residual risks

Critical/high chưa xử lý => không PASS. PASS không thay thế CI. Kết quả phải ghi full head SHA; kết quả mới nhất của reviewer cho cùng SHA thay kết quả cũ. Hiệu lực, reviewer độc lập, ngoại lệ (mục E: E1 sửa luật cần Founder duyệt, E2 tự merge) và lệnh dừng theo mục "Ủy quyền merge" của docs/GOVERNANCE.md. Review hết hiệu lực khi head SHA đổi.

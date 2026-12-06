# Governance v0.2
- Founder quyết định ngân sách, policy và production; AI không được tự nâng quyền. Merge thường được ủy quyền theo mục "Ủy quyền merge" bên dưới.
- Một ticket, một writer, một branch; reviewer độc lập kiểm tra đúng head SHA. Commit mới làm review cũ hết hiệu lực. CI xanh và review PASS đúng head SHA là điều kiện để merge; PR thuộc diện ngoại lệ của mục "Ủy quyền merge" vẫn cần Founder duyệt.
- GitHub Issues là backlog; PR gắn ticket; nhãn executor:codex / executor:claude; state:ready / running / review / changes / blocked / done. Một lần claim phải nguyên tử; không lấy issue bất kỳ chưa duyệt.
- MVP chạy thủ công trước. Khi xây dispatcher: allowlist ticket và tools, timeout 30 phút/run, tối đa 2 lần sửa lại, concurrency 1, idempotency, khóa claim có lease, heartbeat, cancel, log đã che secret. Ngân sách thử nghiệm dự kiến 100.000đ/ngày cho AI dev, chưa duyệt; phải reserve chi phí trước call, stop khi không đo được; gói thuê bao theo dõi quota riêng. Giới hạn ngoài model, không dựa vào prompt.
- Worker biệt lập; không production credentials, không Docker socket đặc quyền, không dữ liệu thật. Tách runner review không có secret; không thực thi mã PR không tin cậy trong môi trường có token đặc quyền. Secrets ở kho bí mật ngoài repo, quyền tối thiểu.
- Không auto-merge bởi công cụ/bot, không gửi email thật, không chi tiền, không thay đổi quyền, không deploy production nếu chưa được Founder duyệt (merge theo mục "Ủy quyền merge" không tính là auto-merge). Mọi action ngoài hệ thống cần policy check và audit.
- Báo cáo: ticket, branch, head SHA, phạm vi, test/lệnh/kết quả, chi phí/quota nếu đo được, rủi ro, rollback, trạng thái. Không ghi token, PII vào log.

## Ủy quyền merge (Founder duyệt ngày 06/12/2026)
- Claude Code được merge PR vào `main` khi đủ cả ba điều kiện tại **cùng một head SHA**: (1) review độc lập PASS theo `tasks/REVIEW.md`, (2) toàn bộ CI bắt buộc xanh, (3) không có merge conflict. Commit mới sau PASS làm mất điều kiện, phải review lại.
- Không tự duyệt: PR do Claude viết cần Codex PASS; PR do Codex viết cần Claude PASS. Không ai merge PR mà chính mình là reviewer duy nhất của code mình viết.
- Merge do Claude thực hiện trong phiên làm việc có người theo dõi, không qua runner Dev Control hay bot tự động; reviewer trong runner không giữ token có quyền merge.
- Sau khi merge, Claude báo Founder: PR, head SHA, merge SHA, kết quả CI trên `main`. CI `main` đỏ sau merge thì báo ngay và đề xuất revert.
- Ngoại lệ, vẫn cần Founder duyệt trước khi merge: thay đổi `docs/GOVERNANCE.md`, `AGENTS.md`, `CLAUDE.md`, `tasks/REVIEW.md`; workflow CI/quyền GitHub; secret, quyền truy cập, ngân sách/chi phí; deploy hoặc cấu hình production; migration xóa hay làm mất dữ liệu.
- Founder có thể thu hồi ủy quyền bất kỳ lúc nào bằng một câu trong kênh dự án; khi đó quay lại quy tắc Founder duyệt merge.

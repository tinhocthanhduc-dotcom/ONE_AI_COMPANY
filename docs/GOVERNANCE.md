# Governance v0.1
- Founder quyết định ngân sách, policy, merge và production; AI không được tự nâng quyền.
- Một ticket, một writer, một branch; reviewer độc lập kiểm tra đúng head SHA. Commit mới làm review cũ hết hiệu lực. CI xanh và review PASS là điều kiện cần, Founder duyệt là điều kiện cuối.
- GitHub Issues là backlog; PR gắn ticket; nhãn executor:codex / executor:claude; state:ready / running / review / changes / blocked / done. Một lần claim phải nguyên tử; không lấy issue bất kỳ chưa duyệt.
- MVP chạy thủ công trước. Khi xây dispatcher: allowlist ticket và tools, timeout 30 phút/run, tối đa 2 lần sửa lại, concurrency 1, idempotency, khóa claim có lease, heartbeat, cancel, log đã che secret. Ngân sách thử nghiệm dự kiến 100.000đ/ngày cho AI dev, chưa duyệt; phải reserve chi phí trước call, stop khi không đo được; gói thuê bao theo dõi quota riêng. Giới hạn ngoài model, không dựa vào prompt.
- Worker biệt lập; không production credentials, không Docker socket đặc quyền, không dữ liệu thật. Tách runner review không có secret; không thực thi mã PR không tin cậy trong môi trường có token đặc quyền. Secrets ở kho bí mật ngoài repo, quyền tối thiểu.
- Không auto-merge, không gửi email thật, không chi tiền, không thay đổi quyền, không deploy production nếu chưa được Founder duyệt. Mọi action ngoài hệ thống cần policy check và audit.
- Báo cáo: ticket, branch, head SHA, phạm vi, test/lệnh/kết quả, chi phí/quota nếu đo được, rủi ro, rollback, trạng thái. Không ghi token, PII vào log.

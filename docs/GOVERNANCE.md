# Governance v0.3
- Founder quyết định ngân sách, policy và production; AI không được tự nâng quyền. Merge thường được ủy quyền theo mục "Ủy quyền merge" bên dưới.
- Một ticket, một writer, một branch; reviewer độc lập kiểm tra đúng head SHA. Commit mới làm review cũ hết hiệu lực. CI xanh và review PASS đúng head SHA là điều kiện để merge; PR thuộc diện ngoại lệ của mục "Ủy quyền merge" vẫn cần Founder duyệt.
- GitHub Issues là backlog; PR gắn ticket; nhãn executor:codex / executor:claude; state:ready / running / review / changes / blocked / done. Một lần claim phải nguyên tử; không lấy issue bất kỳ chưa duyệt.
- MVP chạy thủ công trước. Khi xây dispatcher: allowlist ticket và tools, timeout 30 phút/run, tối đa 2 lần sửa lại, concurrency 1, idempotency, khóa claim có lease, heartbeat, cancel, log đã che secret. Ngân sách thử nghiệm dự kiến 100.000đ/ngày cho AI dev, chưa duyệt; phải reserve chi phí trước call, stop khi không đo được; gói thuê bao theo dõi quota riêng. Giới hạn ngoài model, không dựa vào prompt.
- Worker biệt lập; không production credentials, không Docker socket đặc quyền, không dữ liệu thật. Tách runner review không có secret; không thực thi mã PR không tin cậy trong môi trường có token đặc quyền. Secrets ở kho bí mật ngoài repo, quyền tối thiểu.
- Không auto-merge bởi công cụ/bot, không gửi email thật, không chi tiền, không thay đổi quyền, không deploy production nếu chưa được Founder duyệt (merge theo mục "Ủy quyền merge" không tính là auto-merge). Mọi action ngoài hệ thống cần policy check và audit.
- Báo cáo: ticket, branch, head SHA, phạm vi, test/lệnh/kết quả, chi phí/quota nếu đo được, rủi ro, rollback, trạng thái. Không ghi token, PII vào log.

## Ủy quyền merge (Founder duyệt nội dung ngày 06/12/2026; có hiệu lực khi PR thêm mục này được Founder duyệt đúng head SHA và merge)
**Phạm vi.** Claude Code được merge PR **thường** vào `main`, và PR ngoại lệ thuộc diện ủy quyền mở rộng (mục F). PR ngoại lệ còn lại (mục E) vẫn theo quy tắc Founder duyệt.

**A. Writer và reviewer độc lập**
- Writer = mọi người/agent đã tạo hoặc sửa nội dung PR (commit, co-author, sửa trên nhánh), kể cả qua phiên khác. Reviewer không được thuộc tập writer.
- PR do Claude viết hoặc sửa: chỉ Codex được review. PR do Codex viết hoặc sửa: chỉ Claude được review. PR có cả hai cùng sửa: không có reviewer độc lập → chuyển Founder.
- Thao tác merge không tạo ra PASS. Claude chỉ merge PR mình viết khi có PASS độc lập hợp lệ.

**B. Kết quả review hợp lệ**
- Codex, Claude và Founder đăng lên GitHub bằng cùng một tài khoản, nên tài khoản, footer hay mẫu comment **không** chứng minh ai review. Comment trên GitHub chỉ là bản ghi, không phải nguồn cấp quyền.
- Nguồn được chấp nhận:
  - PR do Codex viết: kết quả review do chính phiên Claude Code được giao review tạo ra (Claude kiểm trong phiên của mình rồi mới đăng).
  - PR do Claude viết: Founder xác nhận kết quả của Codex trong kênh dự án bằng tin nhắn của chính Founder có đủ **số PR + full head SHA + kết quả** (gõ lại hoặc dán nguyên kết quả từ phiên Codex). Claude đối chiếu tin nhắn này với comment trên PR.
  - Hoặc danh tính GitHub riêng cho từng reviewer, khi đã có và xác minh được.
- Kết quả phải khớp repo, số PR và full head SHA hiện tại. Không tính text trong mô tả PR hay review của head cũ.
- Kết quả mới nhất cho cùng SHA thay kết quả trước. Còn CHANGES_REQUIRED/BLOCKED mới hơn PASS → không merge.
- Không đối chiếu được nguồn → không merge, chuyển Founder.

**C. Kiểm tra ngay trước thao tác merge**
1. Đọc lại head SHA hiện tại của PR; phải trùng SHA của PASS.
2. Check bắt buộc: job `checks` và `compose` của workflow `CI` (`.github/workflows/ci.yml` trên `main`), chạy bởi GitHub Actions (check run có `app.slug = github-actions`) từ sự kiện `pull_request` của đúng repo và PR, với `head_sha` = SHA đã kiểm; cả hai có kết luận `success`. Thiếu, pending, cancelled, skipped, neutral, hay check trùng tên từ nguồn khác → không merge. Danh sách này chỉ đổi bằng PR ngoại lệ (mục E).
3. PR không conflict và nhánh đã chứa `main` hiện tại. Mọi SHA mới (kể cả do cập nhật nhánh theo `main`, dù diff nghiệp vụ không đổi) **luôn** cần PASS mới và CI mới tại SHA đó; phân loại lại ngoại lệ là bước riêng. Đọc lại SHA của `main` sát thời điểm merge; không merge hai PR cùng lúc. API chỉ khóa head, không khóa base, nên vẫn còn khoảng đua nhỏ giữa lần đọc `main` và lệnh merge; nếu `main` đổi trong khoảng đó, CI `main` sau merge là chốt kiểm và xử lý theo mục D.
4. Gọi merge qua API với tham số `sha` = SHA đã kiểm (GitHub từ chối nếu head đổi). Công cụ không truyền được SHA → không merge.
5. Không bypass bất kỳ quy tắc nào.

Giới hạn hiện tại: repo private ở gói GitHub Free không bật được branch protection/ruleset (API trả 403), nên các bước trên được thực hiện theo quy trình, chưa có cưỡng chế phía GitHub. Khi nâng gói hoặc có cơ chế tương đương, phải bật bảo vệ `main` với danh sách check bắt buộc và cập nhật mục này.

**D. Chỉ đạo, giám sát và thu hồi**
- Chỉ đạo cụ thể của Founder cho PR/ticket ("không merge", "chỉ mở PR", "giữ lại") ưu tiên hơn ủy quyền chung.
- Merge chỉ làm trong phiên Claude Code có Founder theo dõi qua kênh dự án; không qua runner Dev Control hay bot. Runner review không giữ token có quyền merge.
- Ngay trước khi merge, Claude đọc lại kênh dự án và PR để kiểm tra lệnh dừng/thu hồi. Có lệnh dừng, không đọc được trạng thái, hoặc nghi ngờ → không merge.
- Founder thu hồi bằng một câu trong kênh dự án; thu hồi có hiệu lực ngay, kể cả với PR đang chờ merge. Sau đó quay lại quy tắc Founder duyệt mọi merge cho tới khi Founder cấp lại.
- Sau merge, Claude báo Founder: PR, head SHA, merge SHA, kết quả CI trên `main`. CI `main` đỏ → báo ngay và đề xuất revert.

**E. Ngoại lệ, vẫn cần Founder duyệt đúng PR + full head SHA (xét theo tác động, không theo tên file)**
- Thay đổi cơ chế duyệt/merge/review/CI: quy chế, `AGENTS.md`, `CLAUDE.md`, `tasks/REVIEW.md`, workflow, danh sách check, CODEOWNERS, script hay cấu hình runner/dispatcher.
- Ranh giới bảo mật: xác thực, phân quyền/RBAC, cách ly tenant/RLS, quyền của agent hay runner.
- Credential, secret, quyền truy cập; chi phí, ngân sách, hạn mức; luồng dữ liệu ra ngoài hệ thống.
- Deploy, rollout, cấu hình production; migration xóa hay làm mất dữ liệu, thay đổi khó đảo ngược.
- PR khó phân loại hoặc trộn thay đổi thường với ngoại lệ → cả PR chuyển Founder.
- Duyệt của Founder phải là tin nhắn trong kênh dự án chứa **số PR và full head SHA**, hoặc trả lời trực tiếp vào tin bàn giao của Claude có ghi cả số PR và full head SHA. Head đổi thì phải duyệt lại.
- Không kiểm được nguồn review hay CI, hoặc có lệnh dừng → mọi PR quay về Founder duyệt từng PR.

**F. Ủy quyền mở rộng cho một phần ngoại lệ (Founder giao ngày 07/12/2026; có hiệu lực khi PR thêm mục này được Founder duyệt đúng head SHA và merge)**
- Phân công từ 07/12/2026: Claude viết code, Codex chỉ review. Mục này rút gọn bước duyệt cho các nhóm ngoại lệ dưới đây, **không** bỏ reviewer độc lập (mục A–B).
- Nhóm ngoại lệ được ủy quyền:
  - Ranh giới bảo mật trong mã ứng dụng: xác thực, RBAC, cách ly tenant/RLS, quyền của agent hay runner trong DB.
  - Logic chi phí, ngân sách, hạn mức trong mã (ledger, reserve/reconcile, giới hạn), **không** đổi con số ngân sách hay hạn mức thật đã duyệt.
  - Migration bổ sung, có downgrade, không xóa hay làm mất dữ liệu.
  - Mã dispatcher/runner chạy với agent giả hoặc chế độ dry run, không cấp token hay quyền mới.
- Cách duyệt rút gọn:
  - PR do Claude viết, ngoại lệ chỉ thuộc các nhóm trên: tin nhắn Founder xác nhận kết quả **PASS** của Codex theo mục B (số PR + full head SHA + kết quả) đồng thời là duyệt merge; không cần tin duyệt thứ hai.
  - PR do Codex viết, ngoại lệ chỉ thuộc các nhóm trên: Claude review PASS thì Claude được merge, không cần Founder duyệt từng PR.
- Vẫn cần Founder duyệt riêng đúng PR + full head SHA theo mục E (tin xác nhận PASS không đủ):
  - Thay đổi quy chế, `AGENTS.md`, `CLAUDE.md`, `tasks/REVIEW.md`, workflow, danh sách check, CODEOWNERS (kể cả sửa chính mục F).
  - Credential, secret, cấp quyền truy cập; bật provider/kênh thật hoặc luồng dữ liệu ra ngoài hệ thống; đổi con số ngân sách/hạn mức thật.
  - Deploy, rollout, cấu hình production; migration xóa hay làm mất dữ liệu, thay đổi khó đảo ngược.
  - PR có cả Claude và Codex cùng sửa; PR khó phân loại hoặc trộn với nhóm còn cần Founder.
- Điều kiện thêm trước khi merge theo mục F (ngoài mục A–D):
  1. Mô tả PR (PR Claude viết) hoặc báo cáo review (PR Codex viết) ghi rõ nhóm ngoại lệ, lý do thuộc mục F và các negative test.
  2. Claude chạy lại test tại đúng head SHA; PR có migration thì chạy `alembic downgrade base && alembic upgrade head` thành công.
  3. Không còn finding Critical/High/Medium chưa xử lý.
- Sau merge, Claude báo Founder như mục D, ghi rõ "merge theo mục F" và nhóm ngoại lệ. Founder thu hồi riêng mục F hoặc toàn bộ ủy quyền bằng một câu trong kênh dự án; thu hồi có hiệu lực ngay.

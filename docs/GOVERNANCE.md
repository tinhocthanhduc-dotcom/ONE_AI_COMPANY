# Governance v0.5
- Founder quyết định ngân sách, policy và production; AI không được tự nâng quyền. Merge thường được ủy quyền theo mục "Ủy quyền merge" bên dưới.
- Một ticket, một writer, một branch; reviewer độc lập kiểm tra đúng head SHA. Commit mới làm review cũ hết hiệu lực. CI xanh và review PASS đúng head SHA là điều kiện để merge; PR sửa luật (mục E1) vẫn cần Founder duyệt, PR ngoại lệ khác được kiểm thêm theo mục E–F.
- GitHub Issues là backlog; PR gắn ticket; nhãn executor:claude (executor:codex nếu Codex tham gia lại); state:ready / running / review / changes / blocked / done. Một lần claim phải nguyên tử; không lấy issue bất kỳ chưa duyệt.
- MVP chạy thủ công trước. Khi xây dispatcher: allowlist ticket và tools, timeout 30 phút/run, tối đa 2 lần sửa lại, concurrency 1, idempotency, khóa claim có lease, heartbeat, cancel, log đã che secret. Ngân sách thử nghiệm dự kiến 100.000đ/ngày cho AI dev, chưa duyệt; phải reserve chi phí trước call, stop khi không đo được; gói thuê bao theo dõi quota riêng. Giới hạn ngoài model, không dựa vào prompt.
- Worker biệt lập; không production credentials, không Docker socket đặc quyền, không dữ liệu thật. Tách runner review không có secret; không thực thi mã PR không tin cậy trong môi trường có token đặc quyền. Secrets ở kho bí mật ngoài repo, quyền tối thiểu.
- Không auto-merge bởi công cụ/bot, không gửi email thật, không chi tiền, không thay đổi quyền, không deploy production nếu chưa được Founder duyệt (merge theo mục "Ủy quyền merge" không tính là auto-merge). Mọi action ngoài hệ thống cần policy check và audit. Gửi ra ngoài được Founder duyệt **từng việc**, trừ ngoại lệ duy nhất ở mục "Gửi theo quy tắc tự quyền (A+)" bên dưới, nơi Founder duyệt **quy tắc trước**.
- Báo cáo: ticket, branch, head SHA, phạm vi, test/lệnh/kết quả, chi phí/quota nếu đo được, rủi ro, rollback, trạng thái. Không ghi token, PII vào log.

## Gửi theo quy tắc tự quyền (A+) (ONE-147, sửa luật E1; có hiệu lực khi PR này được Founder duyệt đúng head SHA và merge)
Căn cứ: ADR-0007 D5 (Founder đồng ý làm C11 ngày 09/12/2026), Founder chọn thẻ "Làm theo đề xuất" ngày 12/12/2026 17:15 (giờ VN) cho hướng "AI làm thay nhân viên". Chi tiết kỹ thuật ở ADR-0005 D9.

**Được phép:** hệ thống tự gửi một tin ra ngoài **không cần Founder duyệt tin đó** khi và chỉ khi tin thuộc một **quy tắc tự quyền** Founder (vai trò owner) đã duyệt, và đủ mọi điều kiện:
1. **Nội dung là mẫu** Founder đã duyệt (hash mẫu nằm trong quy tắc), chỉ điền bằng code từ dữ liệu trong DB (tên khách, số tiền, ngày, mã). Không câu chữ nào do model viết; không có ô cho người hay model sửa chữ khi gửi tự động.
2. **Người nhận** là khách **đã từng giao dịch** (có đơn hoặc công nợ trong dữ liệu nguồn); kênh gửi hợp lệ với người đó (đã đồng ý nhận, hoặc đang trong cửa sổ trả lời của kênh, hoặc là tin giao dịch/CSKH như ZNS nhắc nợ); tin tiếp thị chỉ cho người đã đồng ý (ADR-0006 D6).
3. **Trong giới hạn của quy tắc:** loại việc (ví dụ nhắc nợ, mời mua lại), phân khúc khách, kênh, số tin tối đa mỗi ngày, trần số tiền mỗi tin (mặc định nhắc nợ ≤ 5.000.000 đ), khung giờ gửi (mặc định 08:00–20:00 giờ VN), cách nhau tối thiểu 48 giờ với cùng một Việc.
4. **Hiệu lực tối đa 30 ngày**; hết hạn hoặc đổi bất kỳ điều gì trong quy tắc (kể cả mẫu) là một lần duyệt mới. Duyệt quy tắc là một approval của owner có hash toàn bộ quy tắc.
5. **Mỗi lần gửi** vẫn có approval kỹ thuật do quy tắc cấp (ghi id quy tắc), hash nội dung, audit, chống trùng, và luật lỗi mơ hồ không gửi lại (ADR-0005 D6).
6. **Cầu dao:** quy tắc tự tạm dừng khi khách phản hồi tiêu cực/khiếu nại/xin ngừng nhận, tin bị trả về hoặc báo spam vượt ngưỡng, Auditor gắn cờ, chạm hạn mức, hoặc Founder bấm "Dừng tất cả tự quyền". Tạm dừng → mọi việc quay về Founder duyệt từng tin. Bật lại là một lần duyệt mới.

**Ngoại lệ duy nhất cho khách chưa từng giao dịch: câu xác nhận khách hỏi mới** (Founder chọn thẻ "Cho, chỉ 1 câu cố định" ngày 12/12/2026 19:17 giờ VN). Một quy tắc tự quyền loại "xác nhận khách hỏi" được gửi cho người chưa từng giao dịch khi đủ điều kiện 1, 3, 4, 5, 6 ở trên **và**: nội dung là một câu xác nhận cố định, không có giá ("Đã nhận yêu cầu, bên em báo giá trong X phút"; X nằm trong quy tắc và trong hash); gửi đúng kênh khách vừa nhắn, trong cửa sổ trả lời của kênh đó (kênh không cho trả lời, ví dụ form web không có kênh nhắn lại, thì không gửi); tối đa một lần cho mỗi lượt khách hỏi. Mọi tin khác cho khách chưa từng giao dịch vẫn Founder duyệt từng tin.

**Không bao giờ tự gửi (luôn Founder duyệt hoặc tự làm):** chi tiền, hợp đồng, hóa đơn, hoàn tiền/đền bù, giá đặc biệt hoặc báo giá có giá, khiếu nại, mọi tin cho khách chưa từng giao dịch (ngoài câu xác nhận khách hỏi mới ở trên), tiếp thị cho người chưa đồng ý, nội dung tự do của model.

**Mặc định tắt.** Luật này chỉ cho phép; không tự bật gì. Muốn có tin tự gửi phải có: code A+ (ADR-0007 C12) đã merge theo quy chế, kênh gửi thật Founder tự bật (ví dụ Zalo ZNS với mẫu đã được Zalo duyệt), và từng quy tắc được Founder duyệt trên web. Trang "Đã tự làm hôm nay" cho Founder xem lại mọi tin đã tự gửi, kèm nút dừng quy tắc.

**Thu hồi:** Founder thu hồi bằng nút "Dừng tất cả tự quyền" hoặc một câu trong kênh dự án. Khi Founder thu hồi bằng câu, Claude phải ngay lập tức bấm (hoặc gọi API) "Dừng tất cả tự quyền" và báo lại đã dừng; không tin nào được tự gửi từ lúc nhận câu đó.

## Ủy quyền merge (Founder duyệt nội dung ngày 06/12/2026; bản v0.4 có hiệu lực khi PR #47 được Founder duyệt đúng head SHA và merge)
**Phạm vi.** Claude Code được merge PR vào `main` theo mục A–D và F, kể cả PR ngoại lệ nhóm E2 (mục E), không cần tin "Duyệt merge PR #<số> tại <SHA>"; review độc lập PASS đúng head SHA và CI xanh vẫn bắt buộc. Căn cứ: Founder nhắn trong kênh dự án ngày 07/12/2026 lúc 19:28 (giờ VN) "sau này tự duyệt và merge", và cùng ngày chọn trên thẻ quyết định "Không, sửa luật cần anh duyệt". **PR nhóm E1 (sửa luật) vẫn cần Founder duyệt đúng PR + full head SHA.**

**A. Writer và reviewer độc lập**
- Writer = mọi người/agent đã tạo hoặc sửa nội dung PR (commit, co-author, sửa trên nhánh), kể cả qua phiên khác. Reviewer không được thuộc tập writer.
- Phân công (Founder quyết định ngày 07/12/2026, Codex ngừng tham gia; quy tắc có hiệu lực khi PR thêm nội dung này được merge): Claude viết; reviewer là **một phiên Claude độc lập**, chỉ đọc, chưa từng tạo hay sửa PR đó, không merge. Phiên viết không được tự review PR của mình.
- Reviewer độc lập do **Founder hoặc điều phối viên dự án** giao, trong phiên/thread riêng. **Không** được là subagent, fork hay phiên do writer tạo hoặc yêu cầu trực tiếp. Writer chỉ cung cấp số PR, head SHA và nội dung công khai trên PR (mô tả, phản hồi); không chỉ đạo phạm vi review hay kết luận.
- Founder xác nhận (07/12/2026) các review của phiên Claude độc lập đã dùng cho PR #33 và #34 trước khi mục này có hiệu lực.
- Nếu sau này Codex tham gia lại: PR Claude viết thì Codex hoặc phiên Claude độc lập review; PR Codex viết thì Claude review.
- Thao tác merge không tạo ra PASS. Claude chỉ merge PR mình viết khi có PASS độc lập hợp lệ.

**B. Kết quả review hợp lệ**
- Các phiên Claude và Founder (và Codex trước đây) đăng lên GitHub bằng cùng một tài khoản, nên tài khoản, footer hay mẫu comment **không** chứng minh ai review. Comment trên GitHub chỉ là bản ghi, không phải nguồn cấp quyền.
- Nguồn được chấp nhận:
  - PR do Claude viết, reviewer là phiên Claude độc lập: báo cáo của reviewer (verdict + full head SHA) đăng trên PR **và** một tin của điều phối viên hoặc Founder gửi phiên writer, trích từ phiên reviewer, có verdict + số PR + full head SHA. Tin do writer tự gửi hay tự tóm tắt không được tính. Phiên writer đối chiếu hai bản này trước khi merge.
  - PR do Claude viết, reviewer là Codex (nếu có lại): Founder xác nhận kết quả của Codex trong kênh dự án bằng tin nhắn của chính Founder có đủ số PR + full head SHA + kết quả.
  - PR do Codex viết (nếu có lại): kết quả review do chính phiên Claude Code được giao review tạo ra.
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

**E. Ngoại lệ — PR rủi ro cao (xét theo tác động, không theo tên file)**

*E1. Sửa luật — vẫn cần Founder duyệt đúng PR + full head SHA:*
- Thay đổi cơ chế duyệt/merge/review/CI: quy chế (file này), `AGENTS.md`, `CLAUDE.md`, `tasks/REVIEW.md`, workflow CI, danh sách check bắt buộc, CODEOWNERS, script hay cấu hình runner/dispatcher, quyền merge hay cách giao reviewer.
- PR trộn thay đổi E1 với thay đổi khác, hoặc không chắc có thuộc E1 không → xử lý cả PR như E1.
- Duyệt của Founder phải là tin trong kênh dự án chứa **số PR và full head SHA**, hoặc trả lời trực tiếp vào tin bàn giao của Claude có ghi cả hai. Head đổi thì duyệt lại.

*E2. Rủi ro cao khác — Claude tự merge theo mục F (ủy quyền 07/12/2026), kiểm thêm:*
- Ranh giới bảo mật: xác thực, phân quyền/RBAC, cách ly tenant/RLS, quyền của agent hay runner.
- Credential, secret, quyền truy cập; chi phí, ngân sách, hạn mức; luồng dữ liệu ra ngoài hệ thống.
- Deploy, rollout, cấu hình production; migration xóa hay làm mất dữ liệu, thay đổi khó đảo ngược.
- PR khó phân loại hoặc trộn thay đổi thường với E2 → xử lý cả PR như E2.
- Founder vẫn có thể yêu cầu duyệt riêng một PR/ticket bất kỳ (mục D); khi đó duyệt theo cách của E1.

*Chung:*
- Ủy quyền này chỉ về merge: các hành động khi chạy hệ thống (gửi ra ngoài thật, chi tiền, đổi quyền, deploy production) vẫn cần Founder duyệt theo phần đầu quy chế.
- Không kiểm được nguồn review hay CI, hoặc có lệnh dừng → không merge, mọi PR quay về Founder duyệt từng PR.

**F. Cách duyệt theo phân công Claude viết + Claude độc lập review (Founder giao ngày 07/12/2026; có hiệu lực khi PR thêm mục này được Founder duyệt đúng head SHA và merge)**
- PR thường (không thuộc ngoại lệ mục E): phiên Claude độc lập PASS đúng head SHA + CI xanh (mục C) → phiên writer được merge, rồi báo Founder.
- PR ngoại lệ nhóm E2: phiên Claude độc lập PASS đúng head SHA + CI xanh (mục C) + điều kiện thêm bên dưới → phiên writer được merge (ủy quyền 07/12/2026), rồi báo Founder và ghi rõ PR thuộc E2.
- PR ngoại lệ nhóm E1 (sửa luật): sau khi phiên Claude độc lập PASS đúng head SHA, Founder nhắn **một tin** "Duyệt merge PR #<số> tại <full head SHA>" trong kênh dự án; tin này vừa xác nhận đã xem kết quả review vừa là duyệt merge.
- Vì writer và reviewer cùng loại model, mức độc lập thấp hơn hai công cụ khác nhau. Bù lại: reviewer phải chạy lại test/probe thật, báo cáo ghi rõ lệnh và bằng chứng; thay đổi bảo mật, migration, ngân sách (E2) phải có negative control và reviewer chạy lại probe, báo cáo sau merge nêu rõ để Founder theo dõi; thay đổi luật (E1) luôn qua Founder duyệt.
- Điều kiện thêm trước khi merge (ngoài mục A–D):
  1. Mô tả PR ghi rõ có thuộc ngoại lệ mục E không, nhóm E1 hay E2, và vì sao.
  2. Phiên writer chạy lại test tại đúng head SHA; PR có migration thì chạy `alembic downgrade base && alembic upgrade head` thành công.
  3. Không còn finding Critical/High/Medium chưa xử lý.
- Sau merge, Claude báo Founder như mục D. Founder thu hồi mục F hoặc toàn bộ ủy quyền bằng một câu trong kênh dự án; thu hồi có hiệu lực ngay.

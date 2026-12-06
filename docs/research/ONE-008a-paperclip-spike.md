# ONE-008a — Spike: Paperclip làm Dev Control

- Ticket: #7 · Người viết: Claude Code · Reviewer: Codex · Ngày: 06/12/2026 · Bản sửa sau review CHANGES_REQUIRED tại `183f574`
- Câu hỏi: Paperclip có đạt các gate Dev Control trong `docs/GOVERNANCE.md` để thay việc tự viết Dev Dispatcher (ONE-008) không?
- **Kết luận: ĐỀ XUẤT PILOT TRÊN REPO GIẢ, CHƯA DÙNG CHO REPO THẬT.** Nhiều gate đạt trong thử nghiệm với agent giả. Bốn gate bắt buộc **chưa đạt hoặc chưa xác minh**: giới hạn sửa lại, phân quyền writer/reviewer, reserve trước từng call, telemetry. ONE-008 giữ ở trạng thái đánh giá cho tới khi pilot (mục 5) qua hết các gate đó.
- Fixture, lệnh tái lập và bằng chứng: [`one-008a/README.md`](one-008a/README.md), [`one-008a/EVIDENCE.md`](one-008a/EVIDENCE.md).

## 1. Phiên bản và môi trường
| Mục | Giá trị |
|---|---|
| Gói đã chạy | npm `paperclipai@2026.1202.0`; `/api/health` báo commit `1ffe1fecb0d2dab06987d89069fe502842f75d9b` |
| Mã đã đọc | `paperclipai/paperclip@c31026565e2cc106a09356e08bf571f02898f1fd` (master 06/12/2026, mới hơn gói chạy). Các dòng "đọc code" bên dưới có thể lệch với gói; pilot phải đọc lại đúng `1ffe1fe` |
| Giấy phép | MIT |
| Runtime | Node.js 24.23.0 (yêu cầu ≥ 24.11), PostgreSQL 16 ngoài (`DATABASE_URL`; Postgres nhúng không chạy khi tiến trình là root), `local_trusted`, bind loopback |
| Agent | 2 agent adapter `process` (script bash) thay cho Codex/Claude. Không model thật, không repo/token GitHub thật, không adapter `codex_local`/`claude_local` |

## 2. Bảng gate
Cột "Cách biết": **Chạy** = đã chạy và có bằng chứng trong EVIDENCE.md; **Đọc** = chỉ đọc tài liệu/mã; **Chưa** = chưa thử.

| Gate (GOVERNANCE.md) | Kết quả | Cách biết | Ghi chú |
|---|---|---|---|
| Chỉ nhận ticket đã duyệt (allowlist ticket) | **Chưa xác minh** | Đọc | Paperclip chạy mọi ticket được gán cho agent. Không có khái niệm "ticket do người có quyền duyệt". Cần quy trình: chỉ Founder/Claude được gán ticket cho Codex |
| Claim nguyên tử | Đạt | Đọc | `POST /api/issues/:id/checkout` trả `409` nếu agent khác giữ. Chưa thử tranh chấp thật |
| Allowlist tool | **Chưa xác minh** | Chưa | Adapter `process`/local chạy lệnh tùy ý trong quyền tiến trình |
| Concurrency 1 | Đạt khi cấu hình | Chạy | Mặc định `maxConcurrentRuns: 20` → đặt 1; 2 ticket gán cùng lúc chạy tuần tự |
| Timeout 30 phút/run | Đạt | Chạy | `timeoutSec`/`graceSec`; run quá giờ → `timed_out`, tiến trình bị kill |
| Tối đa 2 lần sửa lại | **Không đạt** | Chạy + Đọc | Sau timeout tự chạy lại 6 lần mỗi ticket (7 run) rồi mới chuyển board. Không thấy cấu hình. Vòng "changes requested" có đếm nhưng không thấy trần |
| Cancel | Đạt | Chạy | Run `cancelled`, tiến trình bị kill, ticket `blocked`, không tự chạy lại |
| Pause / terminate | Một phần | Chạy (pause) / Chưa (terminate) | Pause agent được ghi nhận; chưa kiểm tra run đang chạy khi pause/terminate |
| Lease + heartbeat, phục hồi khi crash | **Chưa xác minh** | Đọc | Chưa kill server giữa run |
| Idempotency / sự kiện trùng | **Chưa xác minh** | Đọc | Có `idempotencyKey` cho comment; chưa thử gửi trùng |
| Review độc lập, agent không tự duyệt | Đạt | Chạy | Agent đẩy stage của người bị chặn; agent không có run id bị chặn ghi chéo |
| Reviewer bỏ dở | Đạt | Chạy | Ticket `blocked`, hỏi board, không lặp vô hạn |
| Reserve chi phí | Theo run: Đạt. **Trước từng call: chưa xác minh** | Chạy | `reservationCents` giữ trước mỗi run và settle sau. Chưa chứng minh reserve trước từng call model trong một run, và chỉ thử với usage không có giá |
| Dừng khi không đo được usage | Đạt | Chạy | `unpricedUsagePolicy: block` → hard stop, company paused, approval `budget_override_required` cho Founder |
| Policy check + audit cho action ngoài hệ thống | **Chưa xác minh** | Đọc | Có activity log và approval cho connection action; chưa thử |
| Log che secret | Đạt cho stdout | Chạy | `ghp_...` và API key → `***REDACTED***`. Chưa thử stderr, comment, artifact |
| Worker biệt lập, quyền tối thiểu, review không có secret | **Không tự đạt** | Chạy (đọc env) | Adapter chạy bằng user của máy chủ; env có `PAPERCLIP_GITHUB_AUTH_MODE=host`, `PAPERCLIP_GITHUB_HOST_HOME`, API key, private key của agent; `claude_local` mặc định `dangerouslySkipPermissions: true` |
| Không auto-merge | Đạt (Paperclip không tự merge) | Đọc | Merge chỉ xảy ra nếu agent có token đủ quyền |
| Telemetry tắt | **Đã cấu hình, chưa xác minh** | Chạy (cấu hình) | Env đã đặt; config sinh ra vẫn `telemetry.enabled: true`. Chưa có bằng chứng không có kết nối đi ra |
| Cách ly dữ liệu | Không áp dụng | Chạy | 342 bảng, 0 bảng RLS. Chấp nhận cho Dev Control (không dữ liệu khách, ADR-0001 D3); không dùng cho Business Control |

## 3. Rủi ro
1. **Quyền máy chủ:** agent thấy mọi thứ user chạy Paperclip thấy. Không chạy trên máy Founder hay môi trường có đường tới production/Business Control.
2. **Sửa lại không có trần đúng quy chế:** phải chặn bằng lớp ngoài model trước khi dùng repo thật.
3. **Chuỗi cung ứng:** gần như phát hành hằng ngày, monorepo ~17k file. Khóa phiên bản, nâng cấp có review.
4. **Chưa thử:** adapter Codex/Claude thật, GitHub thật, sandbox runner, crash/restart.

## 4. Quy tắc merge
Báo cáo này **không đổi quy chế merge**. Pilot theo `docs/GOVERNANCE.md` hiện hành: reviewer chỉ trả PASS / HOLD (CHANGES_REQUIRED/BLOCKED), merge làm ngoài Paperclip theo quy chế đang có hiệu lực. Reviewer trong Paperclip **không** được giữ token có quyền merge. Founder đã nói muốn ủy quyền cho Claude tự merge khi PASS + CI xanh; việc đó phải làm bằng PR sửa GOVERNANCE riêng do Founder duyệt, có hiệu lực rõ và áp dụng kỹ thuật (branch protection, đúng SHA đã duyệt), không làm trong ticket này.

## 5. Điều kiện bắt buộc cho pilot (repo giả, trước mọi repo thật)
1. **Cô lập:** mỗi worker trong môi trường riêng, non-root, không kế thừa home/credential/SSH agent của host, không Docker socket, không quyền quản trị mạng, không đường tới production/Business Control. Runner review tách riêng và **không có secret**; kết quả review đi về qua API Paperclip.
2. **Danh tính GitHub tách riêng:** writer dùng token scope hẹp chỉ push nhánh được phép; reviewer chỉ đọc. Branch protection trên `main` (CI + review, không cho tài khoản tự động bypass). Bằng chứng: trên repo giả, writer không push/merge được `main`, reviewer không ghi/merge được; cấu hình đã che bí mật.
3. **Trần sửa lại:** script bọc adapter đếm số run của ticket (gồm timeout, restart, changes requested) qua API; tối đa 2 lần sau lần đầu; hết trần → `blocked` cho người. Nghiệm thu: timeout, restart/lease, changes requested, cancel không reset bộ đếm và không khởi chạy thêm.
4. **Chi phí:** chỉ dùng gói thuê bao đã duyệt, ghi quota riêng; không dùng API trả phí khi chưa có lớp reserve trước từng call. Budget: `hardStopEnabled`, `unpricedUsagePolicy: block`, `reservationCents > 0`, phạm vi agent/project và chu kỳ theo ngân sách Founder duyệt (không tự đổi ngân sách theo ngày thành trần tháng).
5. **Telemetry:** tắt bằng env và `telemetry.enabled: false` trong config; kiểm tra cấu hình hiệu lực; chặn kết nối đi ra trừ đích cần (GitHub, nhà cung cấp model), ghi log egress khi khởi động và khi chạy adapter để chứng minh.
6. **Cấu hình agent:** `maxConcurrentRuns: 1`, `timeoutSec: 1800`, `graceSec: 30`, tắt timer heartbeat. Chỉ Founder/Claude được gán ticket cho Codex.
7. **Bằng chứng tái lập:** khóa phiên bản npm và commit; lưu fixture, cấu hình, log đã che cho từng gate.
8. **Nghiệm thu pilot:** 5 ticket trên repo giả với adapter Codex/Claude thật, không dữ liệu/token ghi repo thật; đủ các mục 1–7.

## 6. Công sức (ước đoán, chưa đo)
| Cách | Ước lượng |
|---|---|
| Pilot Paperclip theo mục 5 | 4–6 ngày (tăng so với bản trước vì thêm cô lập, danh tính riêng, egress) |
| Tự viết ONE-008 | 2–3 tuần |

## 7. Đề xuất cho backlog
- ONE-008 giữ trạng thái đánh giá. Tạo ticket pilot riêng (repo giả) với acceptance = mục 5. Chỉ khi pilot PASS mới quyết định thay ONE-008 bằng Paperclip.
- Nếu Founder muốn Claude tự merge: PR riêng sửa `docs/GOVERNANCE.md`.

# ONE-008a — Spike: Paperclip làm Dev Control

- Ticket: #7 · Người viết: Claude Code · Reviewer: Codex · Ngày: 06/12/2026
- Câu hỏi: Paperclip có đạt các gate Dev Control trong `docs/GOVERNANCE.md` để thay việc tự viết Dev Dispatcher (ONE-008) không?
- **Kết luận: DÙNG CÓ ĐIỀU KIỆN.** Đạt phần lớn gate khi cấu hình đúng. Có 1 gate không đạt (số lần tự thử lại) và 1 rủi ro lớn phải xử lý bằng hạ tầng (agent chạy với quyền của máy chủ, không tự cô lập).

## 1. Phiên bản và môi trường đã thử
| Mục | Giá trị |
|---|---|
| Paperclip | npm `paperclipai@2026.1202.0` (server commit `1ffe1fe`), đọc mã nguồn repo `paperclipai/paperclip` tại `c310265` |
| Giấy phép | MIT |
| Runtime | Node.js 24.23.0 (bắt buộc ≥ 24.11), PostgreSQL 16 riêng (`DATABASE_URL`), chế độ `local_trusted`, bind loopback |
| Telemetry | Tắt bằng `PAPERCLIP_TELEMETRY_DISABLED=1` và `DO_NOT_TRACK=1`. Lưu ý: file config mặc định vẫn ghi `telemetry.enabled: true` → phải sửa cả file |
| Agent | 2 agent adapter `process` giả lập (script bash) thay cho Codex/Claude. Không gọi model thật, không có repo/token GitHub thật |

Cách dựng lại (môi trường nháp, không dùng repo ONE):
```bash
export PAPERCLIP_TELEMETRY_DISABLED=1 DO_NOT_TRACK=1 DATABASE_URL=postgres://pc@localhost:55432/paperclip
npm i paperclipai@2026.1202.0      # npm 11 chặn install script mặc định
npx paperclipai onboard --yes --no-install-service -d ./data
npx paperclipai run -d ./data       # UI/API: http://127.0.0.1:3100
```
Ghi chú: Postgres nhúng không chạy được khi tiến trình là root → dùng Postgres ngoài.

## 2. Bảng gate (GOVERNANCE.md)
| Gate | Kết quả | Bằng chứng |
|---|---|---|
| Chỉ nhận ticket đã giao, claim nguyên tử | **Đạt** | `POST /api/issues/:id/checkout` claim nguyên tử, trả `409` nếu agent khác giữ (docs/api/issues.md). Agent chỉ chạy việc được gán; giao việc chéo phải có run id (`cross_issue_influence_run_context_required`) |
| Concurrency 1 | **Đạt khi cấu hình** | Mặc định `maxConcurrentRuns: 20` → đặt `1`. Đã thử: gán 2 ticket cùng lúc, run thứ 2 ở trạng thái `queued` tới khi run 1 xong |
| Timeout 30 phút/run | **Đạt** | `adapterConfig.timeoutSec` + `graceSec`. Đã thử timeoutSec=20 với việc 45 giây → run `timed_out`, "Timed out after 20s", tiến trình bị kill |
| Tối đa 2 lần sửa lại | **Không đạt** | Sau timeout, hệ thống tự chạy lại **6 lần** mỗi ticket (tổng 7 run), rồi mới dừng và chuyển cho board (`active_run_watchdog`). Không tìm thấy cấu hình giảm số lần này. Vòng review "changes requested" có đếm (`changesRequestedCount`) nhưng chưa thấy trần |
| Cancel / pause | **Đạt** | `POST /api/heartbeat-runs/:id/cancel` → run `cancelled`, tiến trình bị kill, ticket chuyển `blocked` chờ người, không tự chạy lại. Pause agent/company có sẵn |
| Lease + heartbeat, phục hồi khi crash | **Đạt (theo tài liệu)** | Re-claim lock cũ khi run trước không còn sống; watchdog + recovery action. Chưa thử kill server giữa chừng |
| Không auto-merge | **Đạt** | Paperclip không tự merge PR. Workflow PR review chỉ là gợi ý MERGE/HOLD. Merge chỉ xảy ra nếu agent có token đủ quyền và được dặn làm |
| Review độc lập + duyệt cuối | **Đạt** | `executionPolicy` với stage `review` (agent Claude) rồi `approval` (người). Đã thử: writer xong → tự chuyển reviewer → PASS → chuyển Founder. Agent thử tự duyệt stage của Founder bị chặn: "Only the active reviewer or approver can advance the current execution stage". Reviewer bỏ dở → ticket `blocked`, hỏi board, không lặp vô hạn |
| Reserve chi phí trước call, dừng khi không đo được | **Đạt** | Budget policy có `reservationCents` (giữ trước mỗi run) và `unpricedUsagePolicy: block`. Đã thử: budget 100¢, reserve 40¢ → run đầu giữ 40¢ rồi settle; usage không có giá (`provider: unknown`) → **hard stop** ngay, company `paused`, tạo approval `budget_override_required` cho Founder |
| Log che secret | **Đạt** | Agent cố in `ghp_...` và API key ra stdout → run log ghi `***REDACTED***`. Không thấy JWT/private key trong thư mục log |
| Worker biệt lập, không Docker socket, quyền tối thiểu | **Không tự đạt — phải làm bằng hạ tầng** | Adapter `process`/`claude_local`/`codex_local` chạy bằng user của máy chủ. Env của agent có `PAPERCLIP_GITHUB_AUTH_MODE=host`, `PAPERCLIP_GITHUB_HOST_HOME=/root` → dùng đăng nhập `gh` của máy. `claude_local` mặc định `dangerouslySkipPermissions: true`. Agent đọc được secret của chính nó qua `/api/agents/me/secrets/...` |
| Telemetry | **Đạt khi cấu hình** | Mặc định bật; tắt bằng env + config |
| Cách ly dữ liệu | Không áp dụng | 342 bảng, 0 bảng bật RLS, cách ly company ở tầng app. Chấp nhận được vì Dev Control không chứa dữ liệu khách (ADR-0001 D3). Không dùng Paperclip cho Business Control |

## 3. Rủi ro
1. **Quyền máy chủ:** agent thấy mọi thứ user chạy Paperclip thấy. Chạy trên máy cá nhân của Founder là không chấp nhận được.
2. **Tự thử lại 6 lần:** với gói thuê bao thì chỉ tốn quota; với API trả tiền thì reserve + hard stop vẫn chặn được tổng chi.
3. **Chuỗi cung ứng:** phát hành gần như hằng ngày, monorepo rất lớn (~17k file), nhiều tính năng cloud/plugin. Phải khóa phiên bản, nâng cấp có review.
4. **Chưa thử:** adapter Codex/Claude thật (cần đăng nhập thuê bao), repo GitHub thật, sandbox runner, kill server giữa run.

## 4. Điều kiện để dùng (đề xuất acceptance mới cho ONE-008)
1. Chạy Paperclip trong VM/container riêng, không mount home của Founder, không Docker socket. Chỉ có `gh` đăng nhập bằng **fine-grained token** giới hạn repo ONE_AI_COMPANY (contents + pull requests), không quyền admin.
2. Branch protection trên `main`: bắt buộc CI xanh và 1 review; writer (Codex) không có quyền merge.
3. Cấu hình agent: `maxConcurrentRuns: 1`, `timeoutSec: 1800`, `graceSec: 30`; tắt timer heartbeat (chỉ chạy khi được giao).
4. Mỗi ticket có `executionPolicy`: executor Codex → review Claude. Theo ủy quyền của Founder ngày 06/12/2026, Claude tự merge khi review PASS đúng head SHA và CI xanh; không bật approval stage của Founder cho merge thường. Việc ngoài code (chi tiền, gửi email, quyền, production) vẫn cần Founder.
5. Budget company: `hardStopEnabled: true`, `unpricedUsagePolicy: block`, `reservationCents > 0`; trần tháng theo ngân sách AI dev đã duyệt.
6. `PAPERCLIP_TELEMETRY_DISABLED=1` và `telemetry.enabled: false` trong config. Chế độ `local_trusted` chỉ bind loopback; truy cập từ xa thì dùng `authenticated` + Tailscale.
7. Khóa phiên bản npm; nâng cấp qua ticket riêng có review.
8. Theo dõi số lần tự thử lại; nếu upstream có cấu hình trần thì đặt 2.

## 5. Công sức
| Cách | Ước lượng (đoán, chưa đo) |
|---|---|
| Cấu hình Paperclip theo mục 4 + test với Codex/Claude thật | 2–3 ngày |
| Tự viết ONE-008 (claim, lease, timeout, retry, cancel, budget, review flow, UI theo dõi) | 2–3 tuần |

## 6. Thay đổi đề xuất cho ONE-008
Đổi ONE-008 từ "Dev dispatcher dry run (tự viết)" thành "Triển khai Paperclip cho Dev Control" với acceptance = mục 4, thêm: chạy 5 ticket thật không merge sai, cancel/timeout hoạt động, không token nào ngoài fine-grained token xuất hiện trong môi trường agent.

Việc ngoài phạm vi nhưng phát sinh: `docs/GOVERNANCE.md` vẫn ghi "Founder duyệt là điều kiện cuối" cho merge, cần cập nhật theo ủy quyền ngày 06/12/2026.

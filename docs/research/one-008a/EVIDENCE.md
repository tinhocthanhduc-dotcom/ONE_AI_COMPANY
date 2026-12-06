# ONE-008a — bằng chứng (đã che thông tin)

Lấy từ PostgreSQL của bản chạy thử ngày 06/12/2026 (giờ UTC). ID rút gọn 8 ký tự.

## 1. Danh sách run (heartbeat_runs)
| Bắt đầu | Kết thúc | Agent | Trạng thái | Mã lỗi | Lý do đánh thức | Ticket |
|---|---|---|---|---|---|---|
| 13:15:09 | 13:15:14 | writer | succeeded | | issue_assigned | ONE-1 |
| 13:16:51 | 13:16:54 | writer | cancelled | issue_reassigned | issue_continuation_needed | ONE-1 |
| 13:16:55 | 13:16:57 | reviewer | succeeded | | execution_review_requested | ONE-1 |
| 13:16:58 | 13:17:01 | reviewer | succeeded | | missing_issue_comment | ONE-1 |
| 13:17:02 | 13:17:05 | reviewer | succeeded | | execution_review_participant_recovery | ONE-1 |
| 13:17:50 | 13:17:53 | reviewer | succeeded | | execution_review_participant_recovery (sau khi người bấm thử lại) | ONE-1 |
| 13:18:35 | 13:18:36 | reviewer | succeeded | | selfapprove test | ONE-1 |
| 13:19:03 → 13:24:40 | | writer | 7 × timed_out | timeout | 1 × issue_assigned + 6 × issue_recovery_action_restored | ONE-2 |
| 13:19:25 → 13:24:04 | | writer | 7 × timed_out | timeout | 1 × issue_assigned + 6 × issue_recovery_action_restored | ONE-3 |
| 13:24:55 | 13:25:01 | writer | cancelled | cancelled | issue_assigned | ONE-4 |
| 13:25:51 | 13:25:51 | reviewer | succeeded | | leak test | — |

Ghi chú: các run ONE-1..4 dùng phiên bản fixture đầu (ghi phản hồi API thô vào file log cục bộ, không commit). Fixture trong thư mục này đã sửa để chỉ ghi trường đã lọc; S2 và S7 chạy lại bằng fixture mới.

2 ticket ONE-2/ONE-3 gán cùng lúc cho writer có `maxConcurrentRuns: 1` → các run xen kẽ, không chồng thời gian. Sau 7 run mỗi ticket, hệ thống tạo recovery action `active_run_watchdog` (owner = board) và dừng. Reviewer lần đầu không tìm thấy việc do fixture dùng `inbox-lite`; đã sửa fixture sang lọc theo `assigneeAgentId`.

## 2. Ngân sách
- Policy: company, 100¢/tháng, `reservationCents` 40, `hardStopEnabled` true, `unpricedUsagePolicy` block.
- Run đầu: reservation 40¢ → `settled`; cost_event `provider=unknown, model=unknown, cost=0`.
- Ngay sau đó: `budget_incidents` = company / billed_cents / hard / limit 100 / observed 0 / open; company `paused` (pauseReason budget); approval `budget_override_required` = pending.
- Để thử tiếp, đổi `unpricedUsagePolicy` → allow và resolve incident `raise_budget_and_resume` (200¢). Tổng 24 reservation, tất cả settled.

## 3. Duyệt
- Writer `PATCH status=done` → executionState chuyển stage `review`, giao reviewer.
- Reviewer `PATCH status=done` → `lastDecisionOutcome: approved`, stage `approval`, `assigneeUserId: local-board`.
- Agent reviewer gọi `PATCH status=done` khi stage thuộc người: `{"error":"Only the active reviewer or approver can advance the current execution stage"}`; ticket giữ `in_review`.
- Gọi bằng API key agent không kèm run id: `code: cross_issue_influence_run_context_required`.
- Người duyệt → `executionState.status: completed`.

## 4. Timeout / cancel
- `error: "Timed out after 20s", errorCode: timeout` cho mỗi run quá giờ.
- Cancel: `{"status":"cancelled","error":"Cancelled by a board operator"}`; không còn tiến trình `sleep 60`; ticket chuyển `blocked`, không có run mới trong 20 giây sau.

## 5. Che log
- Lần 1 (fixture cũ): stdout `token ***REDACTED*** and key=***REDACTED***`.
- Lần 2 (fixture mới, chuỗi mồi tổng hợp, 13:36:55):
  - stdout: `token ***REDACTED*** jwt ***REDACTED***`
  - stderr: `stderr token ***REDACTED***`
- Quét logs/run-logs: không có chuỗi JWT hay `PRIVATE KEY`. Chưa thử comment ticket, artifact; không bao gồm file log do chính fixture ghi.

## 6. Môi trường agent (tên biến, giá trị đã cắt)
`PAPERCLIP_API_KEY`, `PAPERCLIP_AGENT_PRIVATE_KEY`, `PAPERCLIP_RUNTIME_TOOLS_TOKEN`, `PAPERCLIP_GITHUB_AUTH_MODE=host…`, `PAPERCLIP_GITHUB_HOST_HOME=/root…`, `PAPERCLIP_RUNNER_NETWORK_ACCESS=enable…` (cùng các biến URL/ID khác).

## 7. Ticket trên repo nháp (S2, S4) — 13:36 UTC
Repo nháp: git bare cục bộ, `main` = `759aabb`, hook `pre-receive` từ chối mọi push vào `main` (giả lập branch protection).

Log fixture (đã lọc):
```
13:36:19 writer ONE-5 push one-fake/ONE-5 ok 5b58d52
13:36:19 writer ONE-5 push main rejected (đúng)
13:36:22 reviewer ONE-5 review one-fake/ONE-5@5b58d52 files=[README.md ] -> PASS
13:36:22 reviewer ONE-5 patch status=in_review stage=approval error=None
```
Dòng `patch` của writer không được ghi (bước lọc trả rỗng); xác nhận qua comment ticket: `Writer: nhánh one-fake/ONE-5, commit 5b58d52.` và `Reviewer: PASS tại 5b58d52.`

Sau khi người duyệt: `status=done`, `executionState=completed`. Ref của repo nháp sau cùng: `main 759aabb`, `one-fake/ONE-5 5b58d52` → không có merge.

Giới hạn: writer và reviewer dùng cùng user hệ điều hành và cùng quyền trên repo nháp; việc reviewer "không ghi được" **chưa** được thử. Đây là repo cục bộ, không phải GitHub.

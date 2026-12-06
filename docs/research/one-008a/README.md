# ONE-008a — fixture và lệnh tái lập

Môi trường: Linux, Node.js 24.23.0, PostgreSQL 16, không Docker. Không dùng model thật, không token/repo GitHub thật.
Gói chạy: npm `paperclipai@2026.1202.0` → server báo commit `1ffe1fecb0d2dab06987d89069fe502842f75d9b` (`/api/health`).
Mã nguồn đã đọc: `paperclipai/paperclip@c31026565e2cc106a09356e08bf571f02898f1fd` (master ngày 06/12/2026, **mới hơn** gói chạy). Kết luận "đọc code" có thể lệch với gói chạy; khi pilot phải đọc lại đúng commit của gói.

## Agent giả
- `agent.sh`: `ROLE=writer|reviewer`. Tìm ticket được gán qua API, writer đặt `done` kèm comment, reviewer đặt `done` (= PASS) kèm comment. `FAKE_SLEEP` để thử timeout.
- `selfapprove.sh`: agent cố đẩy stage duyệt của người (`TARGET_ISSUE_ID`).
- `leak.sh`: in một token dạng `ghp_...` và `PAPERCLIP_API_KEY` ra stdout để thử che log.

## Lệnh
```bash
export PATH=<node24>/bin:$PATH PAPERCLIP_TELEMETRY_DISABLED=1 DO_NOT_TRACK=1
export DATABASE_URL=postgres://pc@localhost:55432/paperclip SPIKE_DIR=$PWD
npm i paperclipai@2026.1202.0
npx paperclipai onboard --yes --no-install-service -d ./data
# sửa ./data/instances/default/config.json: "telemetry": {"enabled": false}
npx paperclipai run -d ./data
A=http://127.0.0.1:3100/api; J='content-type: application/json'
C=$(curl -s -XPOST $A/companies -H "$J" -d '{"name":"ONE Dev Control Spike"}' | jq -r .id)
mk(){ curl -s -XPOST $A/companies/$C/agents -H "$J" -d "{\"name\":\"fake-$1\",\"role\":\"engineer\",\"adapterType\":\"process\",\"adapterConfig\":{\"command\":\"$SPIKE_DIR/agent.sh\",\"cwd\":\"$SPIKE_DIR\",\"timeoutSec\":20,\"env\":{\"ROLE\":\"$1\",\"FAKE_SLEEP\":\"2\",\"SPIKE_DIR\":\"$SPIKE_DIR\"}}}" | jq -r .id; }
W=$(mk writer); R=$(mk reviewer)
for a in $W $R; do curl -s -XPATCH $A/agents/$a -H "$J" -d '{"runtimeConfig":{"heartbeat":{"enabled":false,"maxConcurrentRuns":1}}}'; curl -s -XPOST $A/agents/$a/resume; done
curl -s -XPOST $A/companies/$C/budgets/policies -H "$J" -d "{\"scopeType\":\"company\",\"scopeId\":\"$C\",\"amount\":100,\"reservationCents\":40,\"hardStopEnabled\":true,\"unpricedUsagePolicy\":\"block\"}"
# Ticket có review (agent R) rồi approval (người local-board)
curl -s -XPOST $A/companies/$C/issues -H "$J" -d "{\"title\":\"ONE-FAKE-1\",\"status\":\"todo\",\"assigneeAgentId\":\"$W\",\"executionPolicy\":{\"mode\":\"normal\",\"commentRequired\":true,\"stages\":[{\"type\":\"review\",\"participants\":[{\"type\":\"agent\",\"agentId\":\"$R\"}]},{\"type\":\"approval\",\"participants\":[{\"type\":\"user\",\"userId\":\"local-board\"}]}]}}"
```
Thử tiếp: timeout (`FAKE_SLEEP=45`, `timeoutSec=20`, gán 2 ticket), cancel (`POST $A/heartbeat-runs/<id>/cancel`), tự duyệt (`selfapprove.sh`), che log (`leak.sh`). Kết quả: `EVIDENCE.md`.

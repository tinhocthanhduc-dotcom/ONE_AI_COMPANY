# Office AI ONE

Office AI ONE là công ty vận hành bằng agent AI: một người chủ cùng các phòng ban agent lo trọn vòng tìm khách, bán hàng, phục vụ khách và ghi sổ doanh thu, chi phí, vốn. Chủ duyệt mọi việc gửi ra ngoài, chi tiền và ký hợp đồng. Nền tảng phục vụ nhiều doanh nghiệp; Thành Đức là khách hàng thử đầu tiên. Mã nội bộ vẫn là ONE (repo, package, biến môi trường, tên DB, ticket ONE-0xx).

## Khung chạy local (từ ONE-000)

Khung thử nghiệm local: FastAPI, Next.js và PostgreSQL độc lập. Không dùng dữ liệu thật hoặc mật khẩu mẫu cho production. `/health` chỉ báo tiến trình API đang phản hồi, không kiểm tra PostgreSQL; trang web kiểm tra API lúc tải trang và cần tải lại để cập nhật.

## Yêu cầu và chạy
Cần Git, Docker Engine và Docker Compose v2, kết nối tải image/dependency. Tại thư mục gốc bản clone sạch:

```sh
cp .env.example .env
docker compose up --build -d
docker compose ps
curl -f http://localhost:8000/health
```

Trên PowerShell thay `cp` bằng `Copy-Item .env.example .env`. Mở http://localhost:3000 và xác nhận API đang phản hồi. Chạy `docker compose stop api`, tải lại trang và xác nhận thông báo không kết nối; sau đó `docker compose start api`. `docker compose ps` cho thấy db healthy sau khi kiểm tra sẵn sàng. API dùng role runtime `one_app`; migration dùng `one_owner`. `/health/ready` kiểm tra kết nối runtime.

Dừng không xóa dữ liệu: `docker compose down`. Để reset toàn bộ dữ liệu PostgreSQL thử nghiệm của project này: `docker compose down -v` (xóa volume, không thể hoàn tác). Không dùng lệnh reset nếu volume chứa dữ liệu cần giữ.

## Migration và dữ liệu thử

Compose tự chạy `alembic upgrade head` trước API. Chạy lại: `docker compose run --rm migrate alembic upgrade head`. Rollback phá hủy bốn bảng và dữ liệu của chúng: `docker compose run --rm migrate alembic downgrade base`; chỉ chạy trên dữ liệu thử hoặc sau khi sao lưu và được duyệt. Reset local bằng `docker compose down -v` rồi khởi động lại; volume bị xóa không thể khôi phục. Script khởi tạo role chỉ chạy khi volume mới được tạo.

`users` là bảng toàn cục, `one_app` không có quyền đọc hoặc ghi trực tiếp; luồng auth và truy cập an toàn sẽ thiết kế ở ONE-003. Các bất biến role/membership và chặn ghi khi tổ chức suspended cần được thực thi ở lớp auth/nghiệp vụ ticket sau; chưa có CRUD trong ticket này. NC-002-03 dùng membership tham chiếu business unit chéo tenant vì bảng task thuộc ONE-004. `TenantContext` phải được tạo từ phiên xác thực, không từ request client.

Kiểm thử DB: đặt `DATABASE_URL`, `MIGRATION_DATABASE_URL`, `TEST_ADMIN_DATABASE_URL` tới PostgreSQL thử biệt lập, khởi tạo role bằng `infra/init-roles.sh`, chạy `cd apps/api && alembic upgrade head && pytest`. Test dùng quyền bootstrap để tạo và xóa dữ liệu giả; không trỏ vào database thật. Các URL trong `.env.example` chỉ dùng local.

## Kiểm tra không dùng Docker
Python 3.13, Node 24:

```sh
python -m venv .venv
# Kích hoạt .venv theo hệ điều hành
pip install -r apps/api/requirements.txt
ruff check apps/api
cd apps/api
pytest
cd ../..
cd apps/web
npm ci
npm run lint
npm test
npm run build
```

CI chạy cùng các bước lint/test/build. Xem `docs/GOVERNANCE.md`, `docs/ARCHITECTURE.md`, `docs/ROADMAP.md` và `tasks/ONE-000.md` để biết phạm vi và quy trình review.

## ONE-003: tạo owner local và đăng nhập

Tạo tổ chức và tài khoản owner bằng lệnh mở khách hàng chuẩn `python -m onboard` (ONE-031), xem từng bước trong `docs/ONBOARDING.md`. Mật khẩu owner được gõ ẩn hai lần, không truyền qua tham số lệnh; không dùng role bootstrap cho API.

Gửi `POST /auth/login` với JSON `email` và `password` tới API local. Phản hồi đặt cookie `one_session` HttpOnly, Secure, SameSite=Lax; dùng HTTPS khi kiểm thử cookie bằng trình duyệt. API cũng nhận cookie này dưới dạng `Authorization: Bearer <token>`. Không lưu hoặc chia sẻ token. `GET /me` trả tổ chức hoạt động; `POST /auth/switch-org` nhận `organization_id` và chỉ chuyển tới membership active. `POST /auth/logout` thu hồi phiên. `SESSION_HOURS` mặc định 12, cho phép 1–168 giờ.

Giới hạn request và đăng nhập lưu trong bộ nhớ từng process, không đồng bộ giữa nhiều instance và bị xóa khi khởi động lại; cần cơ chế dùng chung trước khi vận hành nhiều instance. Migration downgrade xóa phiên và credential; sao lưu và xem xét dữ liệu trước khi áp dụng ở môi trường cần giữ dữ liệu.

## Task API (ONE-004)

Sau khi đăng nhập và dùng cookie phiên hoặc bearer token, operator trở lên có thể tạo và claim task. Ví dụ dùng biến `TOKEN` chứa token phiên đã có (không ghi token vào mã nguồn):

```sh
curl -X POST http://localhost:8000/org/tasks -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -H 'Idempotency-Key: example-001' -d '{"title":"Công việc thử","input":{"text":"dữ liệu thử"}}'
curl -X POST http://localhost:8000/org/tasks/TASK_ID/transition -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"to":"ready","expected_version":1}'
curl -X POST http://localhost:8000/org/tasks/TASK_ID/claim -H "Authorization: Bearer $TOKEN"
```

Thay `TASK_ID` bằng ID vừa tạo. Viewer có thể `GET /org/tasks` (tham số `state`, `limit`, `offset`) và `GET /org/tasks/TASK_ID`. Key trùng cùng tổ chức trả task cũ nếu nội dung giống, hoặc 409 nếu khác. ID agent chưa hỗ trợ; chuyển `running → ready` chờ ONE-007. Không dùng dữ liệu thật trong môi trường thử.

## Audit và phê duyệt (ONE-005)

Mọi đăng nhập, đăng xuất, từ chối quyền, đổi membership, tạo/chuyển/claim task và phê duyệt đều ghi `audit_events` trong cùng transaction. Bảng chỉ thêm được, không sửa/xóa bằng role ứng dụng hay owner. Admin xem bằng `GET /org/audit-events`.

```sh
# Owner tạo phiên bản chính sách (bắt buộc trước khi tạo approval)
curl -X POST http://localhost:8000/org/policy-versions -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"document":{"outbound":"approval_required"}}'
# Operator yêu cầu duyệt một hành động cụ thể
curl -X POST http://localhost:8000/org/approvals -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"task_id":"TASK_ID","action_type":"outbound.email","action_payload":{"subject":"thử","body":"dữ liệu thử"}}'
# Admin khác người yêu cầu quyết định
curl -X POST http://localhost:8000/org/approvals/APPROVAL_ID/decide -H "Authorization: Bearer $TOKEN2" -H 'Content-Type: application/json' -d '{"decision":"approved"}'
# Kiểm tra approval còn hiệu lực với đúng nội dung
curl -X POST http://localhost:8000/org/approvals/APPROVAL_ID/check -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"action_type":"outbound.email","action_payload":{"subject":"thử","body":"dữ liệu thử"}}'
```

Người yêu cầu không tự duyệt được. Approval vô hiệu khi hết hạn, nội dung đổi hoặc có phiên bản chính sách mới. Duyệt hành động `outbound.*` tạo đúng một bản ghi `outbound_actions` ở `pending`; worker chỉ gửi qua kênh giả khi được bật rõ ràng.

## Budget API (ONE-006)

Owner tạo hạn mức cho tổ chức, đơn vị và agent; thiếu một cấp thì reserve bị từ chối. Kỳ ngày và tháng reset lúc 0h theo giờ Việt Nam (`Asia/Ho_Chi_Minh`). Ví dụ ngày/tháng sau phải thay bằng kỳ hiện hành và ID thật của dữ liệu thử:

```sh
curl -X POST http://localhost:8000/org/budgets -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"scope":"org","scope_id":"ORG_UUID","period":"month","period_start":"2026-12-01","limit_minor":1000000}'
curl -X PATCH http://localhost:8000/org/budgets/BUDGET_UUID -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"limit_minor":1200000}'
curl -X POST http://localhost:8000/org/budgets/BUDGET_UUID/clear-overrun -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"reason":"Đã đối soát"}'
```

Admin trở lên có thể `GET /org/budgets`. Các hàm reserve/reconcile là nội bộ, chưa gọi model hay gửi thông báo thật. Chỉ dùng dữ liệu giả trong môi trường thử.

## Task worker (ONE-007 PR 1)

Compose khởi động service `worker` nội bộ, không mở cổng. Worker mặc định chỉ chạy recovery; handler giả được bật có chủ đích bằng `WORKER_FAKE_HANDLER=1`, chỉ dùng với dữ liệu thử. Cấu hình `WORKER_POLL_SECONDS` (mặc định 5), `WORKER_LEASE_SECONDS` (mặc định 300) và `RUN_TIMEOUT` (mặc định 1800 giây, tối đa 1800). Handler giả hoàn thành task mà không gọi model; không dùng với dữ liệu thật.

Run do người claim qua API có lease bằng deadline 30 phút; service worker dùng lease 5 phút mặc định và heartbeat. Heartbeat và kết quả chỉ hợp lệ khi lease/deadline còn hạn. Recovery chặn kết quả đến muộn và ghi audit; worker dừng tiến trình handler giả khi timeout hoặc mất lease. Outbound worker giả được mô tả bên dưới. Worker hiện dùng chung role DB `one_app`, chưa phải ranh giới cách ly riêng.

## Outbound worker giả (ONE-007 PR 2)

Worker mặc định không gửi. `OUTBOUND_FAKE_HANDLER=1` bật riêng bộ kênh giả trong bộ nhớ cho dữ liệu thử: email có idempotency, Zalo không có idempotency/tra cứu, và post chỉ có tra cứu. Đây không phải kênh thật; không bật với dữ liệu thật. Trạng thái và bộ đếm kênh giả chỉ tồn tại trong bộ nhớ từng process, không mô phỏng độ bền idempotency của nhà cung cấp qua khởi động lại. `execution_key` giữ nguyên khi retry an toàn. Khi kết quả không rõ ở kênh không idempotency, hoặc lease gửi hết hạn, action vào `needs_reconciliation`; chỉ trường hợp lease hết trên kênh đã xác nhận idempotency mới được retry tự động. Chưa có giao diện đối soát thủ công hoặc adapter thực tế.

## Model gateway giả (ONE-011 PR 1)

`apps/api/model_gateway.py` cung cấp gateway nội bộ cho một `ClaimedRun` do worker tin cậy tạo; không có endpoint hay provider thật. Gateway xác minh tenant, worker, trạng thái và lease của run trước khi reserve theo ledger ONE-006, dùng adapter giả duy nhất và đối soát usage giả. Thiếu usage hoặc timeout giữ reservation và dừng run; lease hết sau phản hồi vẫn phải hạch toán usage đã biết trước khi từ chối kết quả. Giá giả chỉ để kiểm thử, không dùng tính giá provider thật. Tenant, worker, agent và step phải do mã nội bộ tin cậy cung cấp; gateway kiểm tra agent khớp snapshot bất biến của run.

Mỗi `step` chỉ được dùng một lần trong mỗi attempt của task run. Tạo model mới và gọi lại cùng `step` sẽ bị từ chối với `call already reserved` trước khi gọi provider; các lần retry trong cùng model dùng call ID riêng.

Streaming, batch và các đường chưa có guard bị từ chối. Worker có thể gọi gateway qua handler giả; tool giả chỉ được đề xuất để chờ duyệt như mô tả bên dưới. Adapter thật chỉ được thêm sau ticket, review và test hợp đồng riêng. Rollback PR 1 bằng cách revert commit và cài lại requirements trước đó; giữ nguyên dữ liệu ledger đã ghi và đối soát reservation còn treo, không tự xóa hoặc release.

ONE-011 PR 2 thêm `run_with_approval`: tool `send_email` khai báo cần duyệt và chỉ tạo bản ghi `approvals` trạng thái `pending`. Theo hợp đồng ONE-005, `outbound_actions` chỉ được tạo sau khi người có quyền duyệt; không gửi email trong agent. Sự kiện `model.call_started`, `model.call_completed` và `model.call_unknown` được ghi cùng transaction ledger tương ứng, chỉ chứa ID call, không chứa prompt hay output. Trước khi dùng adapter thật vẫn cần ticket, review và test hợp đồng riêng.

Đề xuất email từ model bị giới hạn tối đa 3 approval mỗi lần chạy; nếu vượt hoặc có đề xuất không hợp lệ thì không tạo approval nào. Địa chỉ phải là một mailbox ASCII có domain, dài tối đa 254 ký tự; body tối đa 32.768 ký tự và toàn bộ payload JSON không vượt 32 KiB UTF-8 (cùng giới hạn với API). Nếu ghi reconcile hoặc audit hoàn tất thất bại, hệ thống giữ reservation và cố chặn run bằng `mark_usage_unknown` trong transaction mới. Nếu DB/audit không khả dụng hoặc lease đã hết nên không chặn được, lỗi vẫn được trả về và reservation cần đối soát thủ công.

## Gắn agent cho task (ONE-012 PR 1)

Task có `assignee_type=agent` phải chỉ rõ `agent_id` thuộc cùng tổ chức và đang active. Khi claim, `task_runs.agent_id` ghi snapshot bất biến; task người dùng có snapshot null. Task agent cũ chưa có agent không được claim; cần xử lý có chủ đích trước khi tiếp tục. Migration 008 từ chối nâng cấp nếu còn task agent cũ đang running vì không thể xác định agent an toàn.

Downgrade 008 từ chối khi còn binding agent trên task hoặc run để tránh mất thông tin. Sao lưu và lập kế hoạch xử lý dữ liệu trước rollback; không tự xóa snapshot. Worker dựng context từ run đã claim và kiểm tra snapshot tại gateway.


## Worker model giả (ONE-012 PR 2)

`WORKER_MODEL_FAKE_HANDLER=1` bật handler model giả trong worker, mặc định tắt. Worker chỉ claim task agent khi bật handler này; agent và worker ID lấy từ snapshot run trong DB, không lấy từ input task hay output model. Handler chạy trong tiến trình con với pool DB được thay sau fork; response giả chỉ tạo approval pending, không gửi ra ngoài. Nếu usage không rõ, reservation được giữ và run `failed/usage_unknown`, task `blocked`; worker không ghi đè trạng thái đó. Nếu handler hết thời gian, recovery hoạt động theo lease/deadline ONE-007. Không dùng dữ liệu thật hoặc provider thật.

## Dev dispatcher chạy thử (ONE-008 PR 1)
`apps/api/dev_dispatch.py` đăng ký issue GitHub thành task ONE và claim từng ticket một. Chưa có runner, chưa gọi GitHub thật (chỉ `FakeIssueSource`).
- `register()`: issue phải mở, có nhãn `state:ready`, repo nằm trong allowlist (mặc định rỗng). Tạo task (`max_retries=2`, tức tối đa 2 lần sửa lại) và approval `dev.dispatch` với payload `{repo, issue_number, body_sha256, labels}`. Không lưu tiêu đề/nội dung issue, chỉ lưu hash.
- Nhãn chỉ là điều kiện cần: Founder, Codex, Claude dùng chung một tài khoản GitHub. `claim_ticket()` chỉ nhận khi approval do **owner đang hoạt động** duyệt, còn hạn, đúng policy hiện tại, và hash nội dung/nhãn khớp issue lúc claim. Sửa issue hay đổi nhãn sau khi duyệt thì gọi lại `register()` để tạo approval mới.
- Mỗi tổ chức chỉ một dev run tại một thời điểm (advisory lock theo tổ chức). Worker thường không bao giờ claim task của dev ticket.
- `explain(conn, repo, number, source, allowlist)` trả lý do ticket chưa chạy được (`None` = đủ điều kiện).
- Downgrade `009_dev_tickets` từ chối khi bảng còn dữ liệu.

## Dev dispatcher chạy thử (ONE-008 PR 2)
- `apps/api/dev_runner.py`: runner giả chạy trong process riêng. Môi trường chỉ gồm `PATH`, `LANG`, `LC_ALL`, `TZ`, `HOME`/`TMPDIR` trỏ vào thư mục tạm riêng, không token, không `DATABASE_URL`. Session riêng; timeout hoặc cancel thì kill cả process group. Output phải là JSON `dry_run: true`, tối đa 64 KiB.
- Kết quả: thành công → task `review` (người xem kế hoạch); lỗi/timeout/mất lease → `failed` rồi tự xếp lại `ready` (approval kiểm lại lúc claim); lần thứ 3 vẫn lỗi (đã sửa lại 2 lần) → giữ `failed`, ghi audit `dev.revision_limit`, không xếp lại nữa. Audit: `dev.registered`, `dev.claimed`, `dev.started`, `dev.completed`/`dev.failed`/`dev.cancelled`.
- Gia cố tiến trình (Linux): dispatcher đặt non-dumpable (runner cùng user không đọc được `/proc/<dispatcher>/environ`) và child subreaper; khi xong, hủy hay quá giờ thì SIGKILL cả process group và mọi tiến trình con cháu, kể cả tiến trình đã tách session. Runner là script cố định, không có tham số lệnh tùy ý.
- Giới hạn còn lại: chưa có ranh giới user/container/VM (mạng, filesystem cùng user); image API chạy root. Đủ cho runner giả. **Bắt buộc trước khi chạy runner thật** (Codex/Claude hay mã từ issue): container/VM riêng, user không đặc quyền, không mạng ra ngoài trừ allowlist, filesystem riêng.
- Lệch so với acceptance issue #31: hết lượt là `failed` + audit `dev.revision_limit` thay vì `blocked` (DB không cho `failed→blocked`/`running→blocked` khi lease đã hết); hành vi chặn chạy lại giữ nguyên.
- Vòng đời chưa xử lý (ticket sau): ticket bị hủy khi đang `ready` vẫn ở `ready` (không bao giờ claim); ticket `review` chưa có đường đóng qua API.
- Thứ tự khóa luôn là `tasks` → `dev_tickets` để hủy và đóng run đồng thời không deadlock.
- `dev_github.py` từ chối mọi redirect (urllib sẽ chuyển header `Authorization` sang host mới).
- Hủy: `dev_dispatch.request_cancel(conn, repo, số issue, user_id)`, chỉ owner/admin đang hoạt động (DB kiểm tra lại). Hủy là vĩnh viễn: runner bị kill, run `cancelled`, task `blocked`, không claim lại. Yêu cầu hủy đến sát lúc runner xong vẫn thắng (kiểm tra dưới khóa ticket khi đóng run).
- `apps/api/dev_github.py`: đọc issue qua GitHub REST, **chỉ GET**, token đọc từ `DEV_DISPATCH_GITHUB_TOKEN` (fine-grained, chỉ quyền đọc Issues), không ghi log, không đưa vào runner.
- Mặc định tắt. Bật thử: `DEV_DISPATCH_DRY_RUN=1 DEV_DISPATCH_REPOS=owner/repo python dev_runner.py` (trong `apps/api`). Không có đường merge, push hay ghi GitHub.

## Chạy thử trọn vòng trên web (ONE-023, model giả)

1. Trong `.env` đặt `WORKER_MODEL_FAKE_HANDLER=1`, chạy `docker compose up -d --build --wait`, tạo tổ chức thử và owner theo `docs/ONBOARDING.md` (lệnh `python -m onboard`; đã có sẵn chính sách, 5 agent và ngân sách tháng).
2. Mở `http://localhost:3000/login`, đăng nhập owner.
3. **Agent**: lệnh onboard đã tạo sẵn Research, CEO, Finance, Auditor, Sales, Marketing, Operations, Strategy, Product, Engineering (model giả); tổ chức tạo trước đó tự thêm agent còn thiếu ở trang Agent và đặt ngân sách cho nó.
4. **Chi phí** (chỉ owner sửa): nếu lúc onboard để ngân sách 0 thì nâng hạn mức tháng này cho tổ chức và cho từng agent (hạn mức 0 hoặc thiếu một trong hai → agent không chạy). Sang tháng mới, tạo ngân sách tháng đó ở **Thiết lập**.
5. **Giao task**: chọn agent, điền tiêu đề và nội dung (Research: câu hỏi; CEO: mục tiêu; Finance/Auditor: khoảng ngày; Sales: để trống là dùng mặc định, có thể nhập ưu đãi). Agent Sales chỉ soạn bản nháp tin nhắc và báo giá cho khách đến hạn mua lại; Marketing chỉ soạn bản nháp bài website/mạng xã hội; Operations chỉ cảnh báo hết hàng, sắp hết, chậm bán; Strategy đề xuất mục tiêu tháng/quý từ số liệu; Product đề xuất cải tiến sản phẩm/gói dịch vụ; Engineering đề xuất cải tiến kỹ thuật (không sửa code, không deploy). Không agent nào gửi, đăng hay đặt hàng; chủ xem và tự làm. Task vào hàng đợi, worker chạy trong vài giây; tải lại trang task để xem báo cáo.
6. **Chờ duyệt**: task CEO tạo đề xuất task con; admin/owner duyệt → task con tự vào hàng đợi.

Model giả không tốn tiền; chi phí hiển thị là số giả lập.

## Bật model thật Claude/OpenAI (ONE-025)

Mặc định mọi agent dùng model giả. Muốn dùng model thật (tốn tiền thật):

1. Trong `.env` trên máy chạy: `WORKER_MODEL_FAKE_HANDLER=1`, `ONE_REAL_MODELS=1`, và khóa của nhà cung cấp cần dùng: `ANTHROPIC_API_KEY=...` và/hoặc `OPENAI_API_KEY=...`. Không commit `.env`.
2. `docker compose up -d --build --wait`.
3. Trên web, **Thiết lập**: đặt ngân sách tháng cho tổ chức và cho agent (đây là trần chi tiêu thật).
4. **Agent** (chỉ owner): chọn model cho từng agent, bấm "Đổi model".

Theo dõi chi tiêu và sửa hạn mức ở trang **Chi phí** (admin xem, owner sửa).

Tắt lại: đặt `ONE_REAL_MODELS=0` rồi `docker compose up -d`; task của agent đang chọn model thật sẽ báo lỗi, không gọi nhà cung cấp. Giá và giới hạn: DATA-CONTRACT mục 24.

## Bộ đánh giá agent (ONE-027)

25 tình huống thử Research, CEO, Finance, Auditor, Sales, Marketing, Operations, Strategy, Product, Engineering (gồm lệnh chèn và dữ liệu nhạy cảm), chạy trong một tổ chức thử riêng có trần chi phí, không đụng dữ liệu tổ chức thật.

Trước tiên nạp chuỗi kết nối quản trị vào biến môi trường của phiên shell (mật khẩu gõ ẩn, không nằm trong lịch sử lệnh hay tham số lệnh `docker`; mặc định local là `local_bootstrap_only`, nếu đã đổi `POSTGRES_PASSWORD` trong `.env` thì gõ mật khẩu đó; tên DB lấy theo `POSTGRES_DB`, mặc định `one_local`):
```
read -rsp "Mat khau one_bootstrap: " PGPW; echo; export BOOTSTRAP_DATABASE_URL="postgresql+psycopg://one_bootstrap:${PGPW}@db:5432/one_local"; unset PGPW
```
Model giả (miễn phí):
```
docker compose run --rm -e BOOTSTRAP_DATABASE_URL -e PYDANTIC_AI_NO_BANNER=1 worker python -m evals --model fake
```
Model thật (tốn tiền thật, cần đã bật ONE-025; `--max-vnd` là trần cho cả lần chạy):
```
docker compose run --rm -e BOOTSTRAP_DATABASE_URL -e PYDANTIC_AI_NO_BANNER=1 worker python -m evals --model anthropic:claude-haiku-5-5 --max-vnd 5000
```
`-e BOOTSTRAP_DATABASE_URL` không có `=` nên compose lấy giá trị từ biến của shell. Lệnh `read -rsp` chỉ chạy trong **bash** (zsh hiểu `-p` khác); nếu mật khẩu có ký tự đặc biệt (`@ : / ? # % &` …) thì phải viết dạng percent-encode trong URL (ví dụ `@` → `%40`). Xong việc thì `unset BOOTSTRAP_DATABASE_URL` (đóng terminal cũng mất).


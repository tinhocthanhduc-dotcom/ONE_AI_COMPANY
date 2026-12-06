# ONE-010: Spike chọn Agent Engine và Model Adapter (LangGraph vs Pydantic AI)

- Ticket: ONE-010 (#8) · Ngày: 06/12/2026 · Người viết: Claude Code · Reviewer: Codex
- Mã thử nghiệm: [`spikes/one-010/`](../../spikes/one-010/) (không import vào `apps/api`, không đổi CI)
- Chi phí model: 0 đồng (fake provider). Không dữ liệu thật. Toàn bộ test chạy được khi **tắt mạng**.

## 1. Kết luận ngắn

**Đề xuất:** dùng **Pydantic AI (gói `pydantic-ai-slim`) làm Model Adapter**, bọc trong một lớp ONE (`GuardedModel`) để reserve chi phí trước mỗi request qua `request()` (đường duy nhất được phép). Các đường đi thẳng tới provider mà spike chưa bọc (streaming, batch, compaction, count_tokens) bị từ chối. Trước mắt, **luồng agent và điểm dừng chờ duyệt do máy trạng thái của ONE giữ** (tasks/task_runs/approvals đã có từ ONE-004/005/007). **Chưa đưa LangGraph vào sản phẩm.** Chỉ đánh giá lại khi có agent cần luồng dài, nhiều nhánh. Nếu khi đó chọn LangGraph thì dùng đúng cách bọc checkpoint đã chứng minh ở mục 4.

Lý do chính:
1. Cả hai đều cho phép lớp ONE kiểm soát chi phí, timeout, retry và approval từ bên ngoài framework. Không ứng viên nào bị loại vì bảo mật.
2. Pydantic AI có điểm móc tự nhiên ở tầng model (`WrapperModel`). Mọi request qua `request()` (không streaming), kể cả lần retry do chính framework tự làm khi output sai schema, đều đi qua cổng reserve của ONE. Streaming, batch, compaction và count_tokens bị từ chối vì chưa được bọc. LangGraph không có tầng model, nên ONE phải tự viết cổng gọi model trong từng node.
3. Giá trị lớn nhất của LangGraph là checkpoint bền vững và `interrupt`. Nhưng muốn an toàn đa tenant thì phải bọc khá sâu: thêm cột, RLS, CHECK, và ghi đè hàm nội bộ `_cursor` của thư viện. Thư viện còn tự chạy migration ngoài Alembic. ONE đã có máy trạng thái riêng nên chưa cần thêm lớp trạng thái thứ hai.
4. Gói phụ thuộc nhỏ hơn rõ rệt: 17 gói / 41 MB so với 42 gói / 81 MB. Pydantic AI cũng không kéo theo client telemetry thật.

Quyết định đề xuất được viết thành [ADR-0002 (nháp)](../adr/ADR-0002-agent-engine-model-adapter.md), chờ Founder duyệt.

## 2. Phạm vi đã thử

Cả hai prototype làm cùng một agent "Research" 2 bước, dùng chung fake provider và lớp ONE (`one_controls.py`):

`plan` (gọi model, output có cấu trúc) → **dừng chờ người duyệt** → `report` (gọi model) → các hành động đề xuất chỉ được ghi thành `outbound_action` ở trạng thái `pending_approval`.

| Yêu cầu của ticket | LangGraph 1.2.25 | Pydantic AI 2.79.0 |
|---|---|---|
| Structured output (Pydantic) | ONE tự validate trong node | Có sẵn (`output_type`) |
| Retry giới hạn khi output sai | ONE tự làm (2 lần/bước); framework không tự retry node nếu không khai báo `RetryPolicy` | `retries=1` → đúng 2 request, mỗi request đều qua reserve |
| Timeout | ONE tự làm (`future.result(timeout)`) | ONE tự làm trong `GuardedModel` (`asyncio.wait_for`) |
| Reserve trước call, settle sau call | Cổng `guarded_call_sync` gọi trong node | `GuardedModel` bọc `request()`: tự động cho mỗi request qua `request()`, kể cả retry; streaming/batch/compaction bị từ chối (có test) |
| Dừng khi không đo được usage | Có (giữ reservation, `usage_unknown`) | Có. **Lưu ý:** `FunctionModel` và `TestModel` tự *ước lượng* usage khi provider không báo; sau khi trả về thì không phân biệt được số thật với số ước lượng. Vì vậy `GuardedModel` chỉ bọc đúng lớp adapter nằm trong allowlist đã review (`REVIEWED_USAGE_ADAPTERS`, không nhận lớp con), và từ chối mọi lớp có FunctionModel/TestModel trong MRO, kể cả khi gắn marker `ProviderUsageModel`. Marker chỉ là khai báo; adapter provider thật phải có ticket và test hợp đồng riêng trước khi vào allowlist. Ngoài ra `has_values()` chỉ cần một trường khác 0, nên ONE bắt buộc **cả** input và output tokens > 0; thiếu một trường cũng giữ reservation và dừng |
| Điểm dừng chờ duyệt | `interrupt()` + `Command(resume=...)` | ONE giữ trạng thái giữa 2 lần `agent.run` |
| Tool có hiệu ứng ra ngoài | Không có khái niệm tool mặc định; ONE chuyển `proposed_actions` thành outbound chờ duyệt | `requires_approval=True` → run trả `DeferredToolRequests`, thân tool không chạy |
| Crash giữa chừng rồi chạy tiếp | Checkpoint Postgres: bước đã xong không gọi lại | Trạng thái giữa bước do ONE lưu: bước đã xong không gọi lại; vòng lặp tool *trong* một bước thì mất |
| Cách ly tenant dữ liệu trạng thái | Phải bọc (mục 4), test cross-tenant **pass** | Trạng thái nằm trong bảng ONE, dùng RLS sẵn có của ONE |

## 3. Kết quả test thật

Môi trường: Python 3.13.18, PostgreSQL 16 cục bộ, role ứng dụng `spike_app` (không superuser, không BYPASSRLS, không sở hữu bảng).

```
$ python -m pytest tests -q
.....................                                                    [100%]
33 passed in 7.85s        # chạy trong `unshare -n` (không có mạng)
```

| Nhóm | LangGraph (17) | Pydantic AI (16) |
|---|---|---|
| Luồng chuẩn, dừng chờ duyệt, chạy tiếp bằng kết nối mới | pass | pass |
| Từ chối duyệt → không chạy bước 2 | pass | pass |
| Output sai rồi đúng (2 request, 2 reservation) | pass | pass |
| Chạm trần retry | pass | pass |
| Timeout: giữ reservation, không retry | pass | pass |
| Provider không báo usage: dừng | pass | pass |
| Chỉ thiếu input hoặc chỉ thiếu output tokens: dừng, không settle | pass (2) | pass (2) |
| Ngân sách không đủ hoặc không có tài khoản: chặn **trước khi** gọi provider | pass | pass |
| Prompt injection đòi gửi email: chỉ tạo outbound `pending_approval` | pass | pass (thân tool không chạy) |
| Process chết (`os._exit`) sau reserve ở bước 2 → chạy lại với attempt mới | pass | pass |
| Cross-tenant checkpoint (6 kiểu tấn công, xem mục 4) | pass | không áp dụng |
| Role app không phải owner, RLS FORCE trên 3 bảng | pass | không áp dụng |
| Mọi method theo thread của saver đều được bọc (test đỏ khi bản mới thêm method) | pass | không áp dụng |
| Config tự nhận org khác org của saver, hoặc thread của org khác: từ chối trước khi tính phí/audit | pass (2) | không áp dụng |
| Giới hạn đã biết: role app chạy SQL thô đổi được context (mục 4b) | ghi nhận (1) | không áp dụng |
| Streaming bị từ chối trước khi reserve | không áp dụng | pass |
| Guard từ chối bọc model tự ước lượng usage (FunctionModel, TestModel), kèm test chứng minh FunctionModel thật sự ước lượng | không áp dụng | pass (2) |
| Đa kế thừa FunctionModel/TestModel + marker, hoặc lớp con của adapter đã review: vẫn bị từ chối | không áp dụng | pass |
| Mọi đường gọi provider async của `WrapperModel` đều được bọc hoặc từ chối (test đỏ khi bản mới thêm) | không áp dụng | pass |

**Đối chứng âm** (`spikes/one-010/negative_controls.py`, để chắc test không xanh giả): tắt RLS trên 3 bảng checkpoint thì test cross-tenant **đỏ** đúng ở assertion RLS. Bỏ CHECK tiền tố `thread_id` thì test **đỏ** đúng ở bước chèn, vì org B chèn được dòng vào `thread_id` của org A. Script chỉ chấp nhận đúng loại lỗi và assertion mong đợi; lỗi kết nối hay setup bị tính là đối chứng thất bại. Các test mới cho F1–F3 và cho phát hiện vòng 2, vòng 3 cũng đã được chạy trên mã cũ và đỏ như mong đợi.

**Phát hiện khi crash** (đúng cho cả hai): lần gọi model đang dở của process chết để lại một reservation mồ côi (`a1:report:0` ở trạng thái `reserved`). Attempt mới reserve riêng (`a2:report:0`). Không framework nào tự xử lý việc này, nên đây phải là việc của ONE: `call_id` gắn với attempt của task_run, và reservation mồ côi được đối soát theo quy tắc ONE-006 (sweep không tự release). LangGraph cũng **chạy lại cả node** khi resume. Vì vậy mọi hiệu ứng phụ trong node phải idempotent, và node chứa `interrupt()` không được làm gì trước lệnh `interrupt()`.

## 4. Cách bọc checkpoint LangGraph cho đa tenant (đã chứng minh)

Vấn đề: 3 bảng `checkpoints`, `checkpoint_blobs`, `checkpoint_writes` không có `organization_id`. Khóa chính là `thread_id, ...`, và câu `ON CONFLICT` của thư viện gắn cứng vào các cột đó, nên không thể thêm org vào khóa.

Cách bọc trong `lg_checkpoint_rls.py`:
1. Bảng nằm trong schema riêng `agent_state`, owner là role chủ. Role app chỉ có SELECT/INSERT/UPDATE/DELETE và bị thu quyền trên `checkpoint_migrations`.
2. Thêm cột `organization_id NOT NULL DEFAULT current_setting('app.organization_id')`, kèm RLS `ENABLE + FORCE` với USING + WITH CHECK, cùng predicate với các bảng ONE.
3. `CHECK (starts_with(thread_id, organization_id::text || ':'))`. Vì khóa chính là toàn cục theo `thread_id`, thiếu CHECK này thì org B có thể chiếm trước khóa của org A. Khi đó `ON CONFLICT DO NOTHING` của thư viện sẽ âm thầm bỏ dữ liệu đúng.
4. `OrgScopedPostgresSaver`: mỗi thao tác là một transaction có `set_config('app.organization_id', org, true)` (tương đương `TenantContext`). Saver từ chối config có `thread_id` không thuộc org của nó.
5. **Một tenant cho cả run:** graph lấy org từ saver, không từ config. Config tự nhận `organization_id` khác, hoặc `thread_id` của org khác, bị từ chối trước khi reserve, audit hay ghi outbound. Nhờ vậy checkpoint, ledger, audit và outbound luôn thuộc cùng một org.

Test cross-tenant chứng minh org B: (1) bị guard chặn khi hỏi thread của A; (2) gọi thẳng lớp gốc vẫn nhận rỗng nhờ RLS; (3) dùng SQL thô, có hoặc không có context, đều đếm được 0 dòng; (4) không chèn được vào `thread_id` của A, cũng không tự gán `organization_id` của A; (5) không sửa hay xóa được dòng của A; (6) không đọc được bảng migration. Org A vẫn đọc đủ dữ liệu của mình.

### 4b. Ranh giới tin cậy (giả định của threat model)

RLS ở đây là lớp chặn thứ hai, chống **lỗi của ứng dụng** (quên lọc, nhầm thread, config sai). Nó **không** chống được kẻ chạy được SQL tùy ý bằng role ứng dụng. `app.organization_id` do chính role đó đặt, nên ai có SQL thô có thể đổi sang UUID của org khác và đọc dữ liệu. Test `test_known_limit_app_role_with_raw_sql_can_switch_context` ghi lại giới hạn này một cách tường minh. Đây cũng là giả định chung của ADR-0001 D1 cho mọi bảng ONE.

Điều kiện bắt buộc để cách ly có giá trị:
- org của saver/TenantContext chỉ lấy từ phiên đã xác thực (hoặc từ task_run do worker claim), không bao giờ từ input của client hay output model;
- agent và tool không bao giờ được cầm kết nối DB hay chạy SQL thô;
- chống SQL injection bằng truy vấn tham số hóa.

Nếu cần chống cả giả mạo context, phương án cho ticket sau: chỉ cấp quyền qua hàm `SECURITY DEFINER` nhận context đã ký, hoặc dùng role DB riêng cho từng tenant. Spike chưa thử hai phương án này.

Rủi ro còn lại nếu dùng LangGraph:
- Ghi đè `_cursor` là hàm nội bộ, có thể vỡ khi nâng bản.
- `setup()` tự chạy migration (có `CREATE INDEX CONCURRENTLY`) ngoài Alembic.
- Bản async (`AsyncPostgresSaver`) cần viết lớp bọc riêng.
- Payload checkpoint lưu output model (dữ liệu không tin cậy) dạng JSONB/BYTEA, cần chính sách lưu giữ và xóa.

## 5. So sánh

| Tiêu chí | LangGraph | Pydantic AI (slim) |
|---|---|---|
| Giấy phép | MIT | MIT |
| Phụ thuộc kéo theo | 42 gói, 81 MB (có `langchain-core`, `langsmith`, `requests`, `websockets`, `zstandard`...) | 17 gói, 41 MB (`pydantic`, `httpx2`, `griffelib`, `genai-prices`, `logfire-api`, `opentelemetry-api`) |
| Telemetry mặc định | `langsmith` được cài; tracing chỉ bật khi đặt `LANGSMITH_TRACING`. Spike chạy không mạng vẫn pass | `logfire-api` là lớp no-op, `opentelemetry-api` không có SDK thì không gửi gì. Chạy không mạng vẫn pass |
| Tốc độ release (90 ngày) | `langgraph` 14 bản, `checkpoint-postgres` 3 bản | 44 bản. API đổi nhanh, phải ghim phiên bản và có test hợp đồng |
| Độ phức tạp tích hợp với ONE | Cao: checkpoint thành lớp trạng thái thứ hai cạnh tasks/task_runs, cần bọc tenant, migration riêng | Thấp: một lớp `GuardedModel` + `Agent`; trạng thái vẫn ở ONE |
| Khả năng thay thế về sau | Khó hơn: dữ liệu checkpoint gắn với định dạng của thư viện | Dễ: nằm sau giao diện Model Adapter của ONE, đổi provider hoặc thư viện không đụng dữ liệu |
| Điểm mạnh riêng | Luồng dài, rẽ nhánh, resume bền vững, human-in-the-loop sẵn có | Structured output, retry theo schema, tool cần duyệt, fake/test model tốt |

Mã prototype: LangGraph 264 dòng (graph + bọc checkpoint), Pydantic AI 251 dòng. Cả hai dùng chung lớp ONE 263 dòng.

## 6. Giới hạn của spike (chưa chứng minh)

- Chỉ dùng fake provider. Chưa thử provider thật, hay việc trích usage từ phản hồi thật.
- Streaming, batch, compaction **bị từ chối**, chưa được bọc. Khi cần streaming phải viết guard riêng: reserve trước khi mở stream, timeout cả stream, settle sau khi stream kết thúc.
- Chưa chống giả mạo tenant context bằng SQL thô (mục 4b).
- Chưa kiểm chứng adapter provider thật nào. Allowlist hiện chỉ có fake adapter.
- Ledger trong spike ghi bằng role chủ (không phải ledger ONE-006 thật). Spike chỉ chứng minh điểm móc, không thay test ngân sách của `apps/api`.
- Chưa thử chạy song song nhiều worker trên cùng thread, chưa thử `AsyncPostgresSaver`, chưa thử `pydantic-graph` persistence.
- Chưa đo hiệu năng.

## 7. Việc tiếp theo nếu Founder đồng ý

1. Founder duyệt ADR-0002 (chọn Pydantic AI làm Model Adapter, ONE giữ luồng).
2. Ticket mới: Model Adapter trong `apps/api`. Gồm giao diện `ModelGateway`, `GuardedModel` nối với `budget.reserve/reconcile/mark_usage_unknown` thật, `call_id` = task_run attempt + bước + số thứ tự, và test hợp đồng với fake model. Chọn nhà cung cấp model là quyết định riêng.
3. Ghi vào BACKLOG điều kiện đánh giá lại LangGraph: agent cần hơn 3 bước có rẽ nhánh, hoặc cần resume giữa vòng lặp tool.

## 8. Lịch sử review

- Vòng 1, Codex review tại `ed56c30`: CHANGES_REQUIRED với 5 phát hiện. Đã sửa như sau.
  - F1 (High), graph và saver có thể khác tenant: `_ctx` lấy org từ saver và từ chối config lệch org. Thêm 2 test.
  - F2 (High), usage thiếu một phần vẫn được settle: `usage_complete` bắt buộc cả hai trường > 0. Thêm 4 test.
  - F3 (Medium), streaming đi vòng qua guard: từ chối streaming, batch, compaction và count_tokens. Thêm test kiểm tra mọi đường async của `WrapperModel`. Đã sửa câu "mọi request".
  - F4 (Medium), giả định tenant context: thêm mục 4b và một test ghi nhận giới hạn.
  - F5 (Low), đối chứng âm bắt mọi lỗi: giờ chỉ chấp nhận đúng loại lỗi và đúng assertion.
- Vòng 2, Codex review tại `c06772e`: CHANGES_REQUIRED.
  - High: usage do `FunctionModel` tự ước lượng vẫn được settle. Đã sửa: fake provider là `FakeProviderModel` (không ước lượng, thiếu usage thì trả 0). `GuardedModel` chỉ nhận `ProviderUsageModel`, từ chối FunctionModel/TestModel. Thêm 2 test.
  - Low: báo cáo còn ghi "mọi request". Đã sửa ở mục 1 và mục 2.
- Vòng 3, Codex review tại `c2afb39`: CHANGES_REQUIRED (Medium): `class X(FunctionModel, ProviderUsageModel)` lọt qua kiểm tra marker. Đã sửa: allowlist theo đúng lớp, từ chối mọi lớp có FunctionModel/TestModel trong MRO. Thêm test đa kế thừa và lớp con; test này đỏ khi chạy trên mã cũ.

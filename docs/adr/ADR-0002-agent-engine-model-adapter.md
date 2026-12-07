# ADR-0002: Agent Engine và Model Adapter

- Trạng thái: **Đã duyệt**. Founder duyệt trong kênh dự án ngày 07/12/2026, sau khi PR #23 merge (squash 906b896, Codex PASS tại 7fbbc8d).
- Ngày: 06/12/2026 (đề xuất) · 07/12/2026 (duyệt) · Ticket: ONE-010 (#8) · Triển khai: ONE-011 (#24)
- Bằng chứng: `docs/research/ONE-010-agent-engine-spike.md`, `spikes/one-010/`
- Liên quan: ADR-0001 (D1 cách ly tenant, D5 output model là dữ liệu không tin cậy), ONE-004/005/006/007

## Bối cảnh
ONE cần một lớp gọi model và chạy agent cho 11 vai trò, nhưng phải giữ nguyên các kiểm soát đã có: tenant/RLS, reserve ngân sách trước mỗi lần gọi, audit, approval trước mọi hành động ra ngoài. Spike ONE-010 so sánh LangGraph và Pydantic AI bằng fake provider. Cả hai đều cho phép gắn kiểm soát từ bên ngoài. Khác biệt nằm ở độ phức tạp, phụ thuộc và nơi giữ trạng thái.

## Quyết định đề xuất
1. **Model Adapter dùng `pydantic-ai-slim`** (ghim phiên bản chính xác), luôn bọc trong `GuardedModel` của ONE:
   - chỉ bọc đúng lớp adapter trong allowlist đã review (không nhận lớp con). Mỗi adapter provider thật phải có ticket và test hợp đồng chứng minh usage do provider báo, không bao giờ ước lượng. Từ chối mọi lớp có FunctionModel/TestModel trong MRO; marker `ProviderUsageModel` chỉ là khai báo, không phải bằng chứng;
   - reserve trước mỗi request qua `request()`, kể cả retry do framework tự làm;
   - từ chối mọi đường đi thẳng tới provider chưa có guard (streaming, batch, compaction, count_tokens). Có test đỏ khi bản thư viện mới thêm đường như vậy. Muốn bật streaming phải có ticket riêng với guard riêng;
   - timeout do ONE đặt;
   - settle bằng usage provider báo. Cả input và output tokens phải có và > 0; thiếu một trường, hoặc usage chỉ là ước lượng, thì đánh dấu `usage_unknown`, giữ reservation và dừng run;
   - `call_id` gồm task_run attempt, tên bước và số thứ tự.
2. **Luồng agent và điểm dừng chờ duyệt do máy trạng thái của ONE giữ** (tasks/task_runs/approvals). Framework không giữ trạng thái bền vững riêng.
3. Tool có hiệu ứng ra ngoài hệ thống phải khai báo `requires_approval=True`. Kết quả được ghi thành `outbound_actions` chờ duyệt, không bao giờ chạy trực tiếp trong agent run.
4. **Chưa dùng LangGraph.** Đánh giá lại khi có agent cần hơn 3 bước có rẽ nhánh, hoặc cần resume giữa vòng lặp tool. Nếu dùng thì bắt buộc áp dụng cách bọc checkpoint ở mục 4 của báo cáo spike:
   - schema riêng;
   - `organization_id` + RLS FORCE;
   - CHECK tiền tố `thread_id`;
   - saver gắn một org, graph lấy org từ saver và từ chối config lệch org;
   - migration đưa vào Alembic.
5. Tenant context (org) chỉ lấy từ phiên đã xác thực hoặc từ task_run do worker claim. Agent và tool không bao giờ cầm kết nối DB hay chạy SQL thô. RLS là lớp chặn thứ hai, chống lỗi ứng dụng, không chống người chạy được SQL tùy ý bằng role ứng dụng (giống ADR-0001 D1).
6. Không bật telemetry gửi ra ngoài (Logfire/LangSmith/OTel exporter) khi chưa có quyết định riêng về dữ liệu.

## Hệ quả
- Ít phụ thuộc hơn (17 gói thay vì 42), một nơi giữ trạng thái, dễ thay thư viện sau này.
- Pydantic AI ra bản rất nhanh (44 bản trong 90 ngày): phải ghim phiên bản, nâng cấp qua PR có test hợp đồng.
- Agent luồng dài sẽ phải tự chia bước trong máy trạng thái ONE cho tới khi đánh giá lại LangGraph.
- Reservation mồ côi khi worker chết là việc của ONE (đối soát theo ONE-006), không phải của framework.

## Phương án đã cân nhắc
- **LangGraph cho cả luồng và checkpoint:** mạnh về resume và human-in-the-loop, nhưng thêm lớp trạng thái thứ hai, phải ghi đè hàm nội bộ để cách ly tenant, migration chạy ngoài Alembic, và kéo theo nhiều phụ thuộc.
- **Kết hợp ngay (Pydantic AI gọi model + LangGraph điều phối):** khả thi về kỹ thuật, nhưng chưa có nhu cầu luồng dài để bù cho độ phức tạp.
- **Tự viết toàn bộ:** mất structured output, retry theo schema và fake model đã có sẵn.

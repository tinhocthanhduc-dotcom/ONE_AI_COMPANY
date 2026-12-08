# Sprint 0–2 backlog (proposed)
| ID | Task | Writer | Reviewer | Dependency | Acceptance |
|---|---|---|---|---|---|
| ONE-000 | Repo skeleton & CI | Codex | Claude | — | see ticket |
| ONE-001 | Threat model + data contract | Claude | Codex | 000 | ADR, trust boundaries, data map, negative cases |
| ONE-002 | DB schema, migrations, org isolation | Codex | Claude | 001 | two tenants, no cross-read/write, rollback test |
| ONE-003 | Auth & RBAC | Codex | Claude | 002 | deny-by-default, roles, negative tests |
| ONE-004 | Task API/state machine | Codex | Claude | 003 | valid transitions, claim race tests, idempotency |
| ONE-005 | Audit & approvals | Claude | Codex | 004 | append-only app permissions, stale approval invalid |
| ONE-006 | Budget ledger | Codex | Claude | 005 | atomic reservation and reconciliation, stop on unknown usage |
| ONE-007 | Worker & recovery | Codex | Claude | 006 | timeout, retry cap, lease, no duplicate effects |
| ONE-008 | Dev dispatcher dry run (#31) | Claude | Claude độc lập | 007 | done: PR #33, #34 (hết lượt = failed + dev.revision_limit) |
| ONE-009 | Independent integration/security tests (#35) | Claude | Claude độc lập | 008 | done: PR #36 (NC-009-01..04) |
| ONE-008a | Spike Paperclip làm Dev Control (#7) | Claude | Codex | 007 | done: chỉ pilot trên repo giả (docs/research/ONE-008a-paperclip-spike.md) |
| ONE-010 | Spike Agent Engine/Model Adapter (#8) | Claude | Codex | 004 | done: ADR-0002 đã duyệt (Pydantic AI + GuardedModel, ONE giữ luồng) |
| ONE-011 | Model Adapter trong apps/api (#24) | Codex | Claude | 006, 010 | reserve trước mọi request(), stop on unknown/estimated usage, refuse unguarded paths; ngoại lệ GOVERNANCE E |
| ONE-013 | Báo cáo chi phí AI, API chỉ đọc (#37) | Claude | Claude độc lập | 006, 011 | done: PR #38 (NC-013-01..07) |
| ONE-014 | Trả nợ Low không migration (#39) | Claude | Claude độc lập | 008, 009, 013 | done: PR #40 |
| ONE-015 | Agent Research đầu tiên, báo cáo bằng chứng, model giả (#41) | Claude | Claude độc lập | 011, 012, 014 | done: PR #42 |
| ONE-016 | Agent CEO chia mục tiêu thành task con chờ duyệt, model giả (#43) | Claude | Claude độc lập | 015 | NC-016-01..11; migration 012; ngoại lệ GOVERNANCE E |
| ONE-017 | Agent Finance phân tích chi phí AI, model giả (#45) | Claude | Claude độc lập | 013, 015 | NC-017-01..12; migration 013; ngoại lệ GOVERNANCE E |
| ONE-018 | Agent Auditor kiểm soát nội bộ, model giả (#48) | Claude | Claude độc lập | 017 | NC-018-01..13; migration 014; ngoại lệ GOVERNANCE E2 |
| ONE-019 | Trả nợ sau Sprint 4: idempotency task con CEO, cờ Auditor khi bị cắt, read-only, ẩn chi phí với viewer (#50) | Claude | Claude độc lập | 016–018 | NC-016-15, NC-018-08/14, NC-015-11; không migration; ngoại lệ GOVERNANCE E2 |
| ONE-020 | Giao diện web tối thiểu xem báo cáo agent, escape HTML (#52) | Claude | Claude độc lập | 015–019 | NC-020-01..08; không migration; ngoại lệ GOVERNANCE E2 |
| ONE-021 | Trả nợ sau ONE-020: chống giả IP khi chạy sai lệnh, proxy CIDR, CSP nonce, chỉ admin giao task Finance/Auditor (#54) | Claude | Claude độc lập | 020 | NC-021-01..04; không migration; ngoại lệ GOVERNANCE E2 |
| ONE-022 | Sửa GET /org/tasks không lọc state trả 500 (PR #56) | Claude | Claude độc lập | 020 | NC-022-01; done |
| ONE-023 | Thao tác tối thiểu trên web: agent, chính sách, ngân sách, giao task, duyệt (#57) | Claude | Claude độc lập | 020–022 | NC-023-01..09; migration 015; ngoại lệ GOVERNANCE E2 |
| ONE-024 | Trả nợ sau ONE-023: web chỉ duyệt đề xuất CEO, phân trang agent, giới hạn 50 agent (#59) | Claude | Claude độc lập | 023 | NC-024-01..04; không migration; ngoại lệ GOVERNANCE E2 |
| ONE-025 | Nối model thật Claude và OpenAI qua ModelGateway, chọn model theo agent, mặc định tắt (#61) | Claude | Claude độc lập | 024 | NC-025-01..12; migration 016; ngoại lệ GOVERNANCE E2; bật thật cần Founder |
| ONE-026 | Trang Chi phí trên web: ngân sách, chi tiêu theo model/agent/ngày, owner sửa hạn mức; test tạo agent đồng thời (#63) | Claude | Claude độc lập | 025 | NC-026-01..03; không migration; ngoại lệ GOVERNANCE E2 |
| ONE-027 | Bộ đánh giá agent 12 tình huống, tổ chức thử riêng có trần chi phí, chạy được với model thật (#65) | Claude | Claude độc lập | 025, 026 | NC-027-01..05; không migration; ngoại lệ GOVERNANCE E2; gate Sprint 4 (≥10 case) |
| ONE-028 | Sau lần chạy Haiku thật: agent sửa báo cáo sai tối đa 1 lần (giữ ngân sách), audit mã lý do từ chối, đóng kết nối model đúng event loop (#67) | Claude | Claude độc lập | 027 | NC-028-01..08; không migration; ngoại lệ GOVERNANCE E2 |
| ONE-029 | Giữ phần đầu request ổn định giữa lần gọi và lần sửa (cảnh báo thinking block trên Z2) (#69) | Claude | Claude độc lập | 028 | NC-029-01..02; không migration; ngoại lệ GOVERNANCE E2 |
| ONE-030 | Trả nợ: API giới hạn hạn mức ngân sách như web, README không để mật khẩu DB trên dòng lệnh (#71) | Claude | Claude độc lập | 026, 027 | NC-030-01; không migration; ngoại lệ GOVERNANCE E2 |
| ONE-031 | Quy trình chuẩn mở khách hàng mới: một lệnh tạo tổ chức, owner, chính sách, 4 agent, ngân sách; docs/ONBOARDING.md (#73) | Claude | Claude độc lập | 027, 030 | NC-031-01..08; không migration; ngoại lệ GOVERNANCE E2 |
| ONE-032 | ADR-0003: hồ sơ doanh nghiệp, mô hình dữ liệu chung, bộ kết nối chỉ đọc cho mọi khách (#75) | Claude | Claude độc lập | 031 | Tài liệu thiết kế; cần Founder duyệt ADR trước khi code ONE-033+ |
| ONE-033 | Hồ sơ doanh nghiệp theo tổ chức (ADR-0003 D1): bảng phiên bản, API, trang web, agent đọc hồ sơ; hide_parameters cho mọi engine (#77) | Claude | Claude độc lập | 031, 032 | NC-033-01..08; migration 017 (thêm bảng, không mất dữ liệu); ngoại lệ GOVERNANCE E2 |
| ONE-034 | Dữ liệu kinh doanh chung + bộ đồng bộ (ADR-0003 D2–D6), 2 PR: PR1 bảng biz_*, data_sources, sync_runs, sealed box; PR2 role one_sync, service sync, chặn SSRF, nguồn giả (#79) | Claude | Claude độc lập | 033 | NC-034-01..08 (PR1), NC-034-09..18 (PR2); migration 018 chỉ thêm bảng, 019 chỉ thêm hàm/quyền; ngoại lệ GOVERNANCE E2 |
| ONE-035 | Kết nối Excel/CSV + Google Sheets (ADR-0003 lộ trình 3), 2 PR: PR1 tải lên Excel/CSV, trang web Nguồn dữ liệu; PR2 Google Sheets (#82) | Claude | Claude độc lập | 034 | NC-035-01..13 (PR1), NC-035-14..21 (PR2); migration 020 chỉ thêm bảng/hàm; ngoại lệ GOVERNANCE E2 |
| ONE-036 | Số liệu bán hàng, tồn kho, công nợ (ADR-0003 lộ trình 4), 2 PR: PR1 hàm số liệu chỉ đọc + API + web Số liệu kinh doanh; PR2 Finance/Auditor dùng số liệu (#85) | Claude | Claude độc lập | 035 | NC-036-01..06, 10 (PR1), NC-036-07..09 (PR2); không migration; ngoại lệ GOVERNANCE E2 |
| ONE-039 | Lịch chạy agent tự động + nợ nhỏ ONE-038, 2 PR: PR1 nợ (test thu song song, DB kiểm chi phí AI nhập, lọc link chữ hoa); PR2 lịch chạy theo múi giờ hồ sơ, trong ngân sách, web Lịch chạy (#94) | Claude | Claude độc lập | 038 | NC-039-01..02 (PR1), NC-039-03.. (PR2); migration 023 (PR1), 024 (PR2); ngoại lệ GOVERNANCE E2 |

Từ 07/12/2026 (Founder quyết định): ticket mới có Writer = Claude, Reviewer = phiên Claude độc lập do Founder/điều phối viên giao (docs/GOVERNANCE.md mục A–B, F). Các dòng cũ giữ phân công lịch sử.

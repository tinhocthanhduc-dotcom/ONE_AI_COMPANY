# Threat model v0.1 — ONE AI COMPANY

- Ticket: ONE-001 (#4) · Ngày: 06/12/2026 · Phương pháp: STRIDE theo ranh giới tin cậy
- Phạm vi: Sprint 0–4 (ONE OS lõi, worker, budget, dev dispatcher, model gateway). Xem lại ở mỗi Sprint có thêm tích hợp ngoài và bắt buộc trước Level 3.
- Quyết định nền: `docs/adr/ADR-0001-tenant-isolation-trust-boundaries.md`

## 1. Tài sản cần bảo vệ
| ID | Tài sản | Vì sao quan trọng |
|---|---|---|
| A1 | Dữ liệu nghiệp vụ theo tenant (khách hàng, đơn hàng, báo giá, tài liệu) | Lộ chéo tenant = mất uy tín, vi phạm hợp đồng/pháp luật |
| A2 | PII (tên, SĐT, email, địa chỉ khách hàng) | Nghĩa vụ bảo vệ dữ liệu cá nhân (Nghị định 13/2023/NĐ-CP) |
| A3 | Secrets: API key model, DB password, GitHub token, token tích hợp | Bị lộ = bị đốt tiền hoặc chiếm hệ thống |
| A4 | Ngân sách và sổ chi phí (budget_accounts, usage_ledger) | Agent vượt chi; sổ sai không phát hiện được |
| A5 | Quyết định phê duyệt và policy | Giả mạo approval = hành động trái phép có vẻ hợp lệ |
| A6 | Audit log | Mất/sửa log = không truy vết được sự cố |
| A7 | Mã nguồn và pipeline CI/CD | Chèn mã độc vào production |
| A8 | Uy tín thương hiệu (tin nhắn/email gửi ra ngoài) | Agent gửi nội dung sai cho khách hàng |

## 2. Chủ thể (actors)
Founder · Thành viên tổ chức (owner/admin/operator/viewer) · Agent kinh doanh (thay mặt tổ chức) · Codex/Claude Code (dev) · Dev dispatcher · Nhà cung cấp model (OpenAI/Anthropic) · Bên ngoài không xác thực · Người dùng tenant khác (có tài khoản hợp lệ nhưng khác tổ chức).

## 3. Ranh giới tin cậy
```
[Internet / người dùng]──TB1──▶[Web Next.js]──TB2──▶[API FastAPI]──TB3──▶[PostgreSQL]
                                                    │
                                                    ├──TB4──▶[Worker / Agent runtime]──TB5──▶[Model provider]
                                                    │                     └──TB6──▶[Tích hợp ngoài: email, Zalo, web]
[GitHub Issues/PR]──TB7──▶[Dev dispatcher]──TB8──▶[Runner Codex/Claude (sandbox)]
```
| ID | Ranh giới | Điều phải đúng |
|---|---|---|
| TB1 | Người dùng → Web | HTTPS, phiên an toàn, không tin dữ liệu form |
| TB2 | Web → API | API tự xác thực/ủy quyền mọi request; không tin tenant do client gửi |
| TB3 | API → DB | Role không sở hữu bảng, RLS bật, tham số hóa truy vấn |
| TB4 | API → Worker | Worker chỉ nhận task đã duyệt kèm capability; không nhận lệnh tự do |
| TB5 | Worker → Model | Output model là dữ liệu không tin cậy; reserve chi phí trước call; timeout |
| TB6 | Worker → Bên ngoài | Mọi hiệu ứng ngoài hệ thống qua policy check + approval + audit |
| TB7 | GitHub → Dispatcher | Chỉ issue đã duyệt (nhãn + người duyệt hợp lệ), claim nguyên tử |
| TB8 | Dispatcher → Runner | Runner biệt lập, không production credentials, không Docker socket đặc quyền, không auto-merge |

## 4. Mối đe dọa và biện pháp (STRIDE)
| ID | STRIDE | Ranh giới | Mối đe dọa | Biện pháp | Ticket | Negative case |
|---|---|---|---|---|---|---|
| T01 | I | TB2/TB3 | Người dùng tenant B đọc dữ liệu tenant A bằng cách đổi id trong URL (IDOR) | TenantContext từ phiên; RLS; khóa ghép; trả 404 thay vì 403 để không lộ sự tồn tại | 002, 003 | NC-002-01..05, NC-003-04, NC-003-09 |
| T02 | T | TB3 | Ghi bản ghi trỏ tới đối tượng của tenant khác (FK chéo) | FK `(organization_id, id)`; RLS `WITH CHECK` | 002 | NC-002-03 |
| T03 | E | TB2 | Thành viên tự nâng role, hoặc viewer gọi API ghi | RBAC deny-by-default; đổi role cần owner + audit; không tự sửa membership của mình | 003 | NC-003-01..03, 05 |
| T04 | S | TB1/TB2 | Giả mạo phiên, token bị đánh cắp hoặc dùng lại | Token hạn ngắn, thu hồi được, cookie HttpOnly/Secure/SameSite; membership bị khóa thì phiên mất hiệu lực | 003 | NC-003-06, 07 |
| T05 | T/R | TB4 | Task bị chuyển trạng thái sai (done → running) hoặc chạy hai lần do retry, kể cả gửi trùng tin nhắn ra ngoài | State machine chỉ cho phép chuyển hợp lệ; idempotency key unique theo tổ chức; lease + claim nguyên tử; mỗi hành động ra ngoài đã duyệt có một execution_key, kết quả không rõ thì dừng đối soát (DATA-CONTRACT §5.3) | 004, 007 | NC-004-01..05, NC-007-01..09 |
| T06 | E | TB4 | Agent tự duyệt approval của chính nó hoặc dùng approval cũ cho hành động đã thay đổi | Approval gắn với hash nội dung hành động + policy_version; người tạo ≠ người duyệt; hết hạn; Founder duy nhất chỉ duyệt đề xuất của Agent, yêu cầu do chính mình tạo thì giữ nháp (DATA-CONTRACT §5.1) | 005 | NC-005-01..04, 07, 08 |
| T07 | R | TB3 | Xóa/sửa audit để che dấu | REVOKE UPDATE/DELETE trên audit_events cho role ứng dụng; hash chain là tùy chọn sau | 005 | NC-005-05, 06 |
| T08 | D/E | TB5 | Agent lặp vô hạn, đốt tiền API | Reserve chi phí trước call, trần chỉ chặn cấp chỗ mới; phí thực tế luôn ghi đủ, vượt trần thì khóa reserve mới và báo Founder (DATA-CONTRACT §5.2); không đo được chi phí thì dừng; timeout, giới hạn retry | 006, 007 | NC-006-01..08 |
| T09 | E/T | TB5/TB6 | Prompt injection trong email/web khiến Agent gửi dữ liệu ra ngoài hoặc thực hiện hành động | Output model không được thực thi trực tiếp; tool allowlist theo capability; hành động ngoài hệ thống cần approval; không đặt secret vào prompt | 004, 005, 009 | NC-009-01, 02 |
| T10 | I | TB5 | Gửi PII/dữ liệu nhạy cảm sang model không cần thiết | Phân loại dữ liệu (DATA-CONTRACT); chỉ gửi trường cần thiết; redact log; fake provider trong test | 006+, Sprint 4 | NC-009-03 |
| T11 | I | mọi | Secret lọt vào log, lỗi API, repo hoặc prompt | Secret ở kho ngoài repo; log redact; lỗi trả loại lỗi, không trả DSN/stack; CI không in env | 000 (đã có), 003, 009 | NC-009-04 |
| T12 | E/T | TB7/TB8 | Issue/PR chưa duyệt hoặc do người lạ tạo khiến dispatcher chạy code | Chỉ nhận issue có nhãn state:ready do Founder gắn; kiểm tra người gắn nhãn; runner không có token ghi main | 008 | NC-008-01..03 |
| T13 | T | TB8 | Mã PR độc hại chạy trên runner có secret | Runner review không secret; CI `contents: read`, `persist-credentials: false`; không auto-merge | 000 (một phần), 008 | NC-008-04 |
| T14 | D | TB1/TB2 | Spam request làm sập API hoặc tốn tiền model | Rate limit theo tổ chức/người dùng; giới hạn kích thước body; hàng đợi có giới hạn | 003, 007 | NC-003-08 |
| T15 | I | TB3 | Backup bị lộ hoặc không khôi phục được | Backup mã hóa, kiểm thử restore trước production | Sprint 6 | — |

## 5. Rủi ro chấp nhận tạm thời (cần Founder biết)
- Chưa có WAF, chưa có SIEM; dựa vào audit trong DB và log có cấu trúc đến Sprint 6.
- Chưa có hash chain cho audit; REVOKE quyền đủ cho giai đoạn một người vận hành.
- Môi trường local dùng mật khẩu mẫu trong `.env.example`; không được dùng lại cho staging/production.

## 6. Việc cần Founder quyết định (không chặn ONE-002)
- Nhà cung cấp đăng nhập (tự quản lý mật khẩu hay OAuth Google/Zalo) cho ONE-003.
- Nơi lưu secret khi có staging (GitHub Environments secrets, Doppler, hay secret của nhà cung cấp VPS).
- Vị trí lưu trữ dữ liệu (VPS Việt Nam hay nước ngoài) — ảnh hưởng nghĩa vụ theo Nghị định 13/2023.

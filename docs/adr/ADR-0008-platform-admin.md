# ADR-0008 — Trang quản trị nền tảng: quản lý tổ chức khách hàng của ONE

- Trạng thái: **Founder đồng ý nội dung** trên thẻ quyết định trong kênh dự án ngày 17/12/2026 lúc 21:09 (giờ VN): "Đồng ý cả 8 theo đề xuất". Tài liệu thiết kế, chưa có code. Có hiệu lực khi PR merge sau review độc lập PASS.
- Ngày: 17/12/2026 · Ticket: ONE-165 (issue #347, tài liệu) · Triển khai: các PR ở mục D10
- Liên quan: ADR-0001 (cách ly tenant D1–D6, audit append-only D6), ADR-0003 D5 (khóa công khai sealed box), ONE-031 (`python -m onboard`), ONE-106 (hàm SECURITY DEFINER cho nhân viên), issue #237 ONE-108 (phiên đăng nhập do `one_app` ghi trực tiếp), `docs/GOVERNANCE.md` mục E2

## Bối cảnh
ONE là nền tảng nhiều doanh nghiệp: mỗi khách là một tổ chức, dữ liệu cách ly bằng RLS. Mở khách hiện nay phải SSH vào máy chủ, nạp chuỗi kết nối `one_bootstrap` (role vượt RLS) rồi chạy `python -m onboard`. Không có cách nào để xem danh sách khách, sửa tên, tạm ngưng, đặt lại mật khẩu chủ, sao lưu, làm sạch hay xóa một tổ chức ngoài SQL tay bằng role quản trị DB. Khi mở khách thứ hai, Founder thấy cách này rườm rà và rủi ro (gõ mật khẩu DB, dễ nhầm).

Các thao tác này **vượt ranh giới tenant** theo định nghĩa: người làm là nhà cung cấp ONE, không phải chủ một tổ chức. Nếu làm sai cách, một lỗ hổng ở web/API tenant sẽ thành quyền đọc/xóa dữ liệu của mọi khách. Vì vậy cần thiết kế riêng trước khi code.

Hiện trạng liên quan (code `main` @ db6b081):

| Điểm | Hiện trạng |
| --- | --- |
| Vai trò DB | `one_app` (API, NOBYPASSRLS), `one_owner` (chạy migration, chủ các hàm SECURITY DEFINER, chịu FORCE RLS, NOCREATEROLE), `one_sync`, `one_bootstrap` (= `POSTGRES_USER`, SUPERUSER, chỉ dùng qua CLI). Role mới chỉ tạo được bằng `infra/init-roles.sh` (DB mới) hoặc script chạy bằng `one_bootstrap` (như `provision_sync`). |
| Trạng thái tổ chức | `organizations.status` ∈ `active`/`suspended`, `deleted_at`. `suspended`: API chỉ cho đọc (main.py dòng 210); mọi hàm chọn tổ chức đến hạn (11 hàm `*_organizations`, `sync_due`, `connected_app_lookup`) đã lọc `o.status = 'active' AND o.deleted_at IS NULL`, nên tạm ngưng dừng được agent, lịch, đồng bộ, tin gửi đi. `deleted_at`: không đăng nhập được. Chưa có gì đặt các giá trị này ngoài SQL tay. |
| Phiên | `one_app` có INSERT/UPDATE trên `sessions` (không RLS) → giả được phiên owner bất kỳ nếu `one_app` bị chiếm (#237). |
| Audit | `audit_events` có trigger chặn UPDATE/DELETE/TRUNCATE với mọi role. |
| Dữ liệu một tổ chức | 96 bảng: 92 có `organization_id`; 4 bảng không có là `organizations`, `users` (email, tên), `user_credentials` (băm mật khẩu), `sessions`. Chưa có danh mục bảng nào là cấu hình, dữ liệu kinh doanh, nhật ký. |
| Mạng | API `127.0.0.1:8000`, web `127.0.0.1:3000`. Web **đã ra Internet qua Cloudflare Tunnel** (ONE-092, `infra/tunnel.compose.yaml`): container `web` nằm cả mạng `default` lẫn `edge`, nên mọi service trên `default` (api, db…) đều tới được từ container nhận request Internet. |

## Quyết định đề xuất

### D1. Vai trò "quản trị nền tảng" tách hẳn khỏi tài khoản tổ chức
- Bảng mới `platform_admins` (email, tên, mật khẩu argon2id, khóa TOTP đã mã hóa, trạng thái) **không** dùng chung `users`/`memberships`. Chủ một tổ chức, kể cả Thành Đức, không bao giờ có quyền nền tảng qua web tenant; tài khoản quản trị nền tảng không đăng nhập được web tenant.
- Phiên riêng `platform_sessions` (hết hạn 1 giờ, cookie riêng `one_platform_session`, SameSite=Strict), chỉ ghi qua hàm SECURITY DEFINER.
- Tạo quản trị viên đầu tiên bằng CLI một lần (`python -m platform_admin add`, cần `BOOTSTRAP_DATABASE_URL` như hôm nay). Sau đó mọi việc làm trên trang quản trị.
- Đăng nhập: email + mật khẩu + mã 6 số TOTP (Google Authenticator/Authy). Sai 5 lần/15 phút khóa tạm theo email và IP.

### D2. Tách quyền ở database bằng hàm SECURITY DEFINER, không cho role nào của ứng dụng BYPASSRLS
- Role đăng nhập mới `one_platform` (NOBYPASSRLS, không quyền trên bảng nào). Nó **chỉ** có EXECUTE trên các hàm `platform_*`.
- ~~Các hàm thuộc role mới `one_platform_owner` (NOLOGIN, BYPASSRLS).~~ **Sửa khi làm PR 2 (ONE-168):** các hàm thuộc `one_owner` (role chạy migration, đã là chủ mọi bảng), **không** có role BYPASSRLS nào. Policy `tenant_isolation` áp cho mọi role theo `app.organization_id`, nên hàm cần làm việc trong một tổ chức tự đặt `app.organization_id` = đúng tổ chức đó (chỉ trong giao dịch) và chỉ chạm được dòng của tổ chức đó; danh sách tổ chức đọc qua policy `auth_owner` (002). Ít quyền hơn thiết kế cũ và không cần superuser đổi chủ hàm. Ở D5 mục 3, điều kiện trigger audit đổi thành `current_user = one_owner` trong hàm purge cộng `one.purge_org` khớp. Mỗi hàm tự kiểm tra: phiên nền tảng hợp lệ (nhận băm token, kiểm trong DB như D1), bước xác nhận (D6) nếu là thao tác phá hủy, rồi ghi `platform_audit_events`.
- `one_app` và `one_sync` **không** được EXECUTE hàm `platform_*`. Test âm: gọi từ `one_app` phải bị từ chối; `one_platform` SELECT thẳng bảng tenant phải bị từ chối.
- Vì sao không cho `one_app` BYPASSRLS hay thêm role `platform` vào web hiện tại: một lỗi ở bất kỳ route nào của API tenant khi đó thành lộ dữ liệu mọi khách. Với hàm SECURITY DEFINER, bề mặt nguy hiểm thu lại còn vài hàm có thể review từng dòng.

### D3. Dịch vụ quản trị riêng, chỉ mở trong máy chủ
- Service compose mới `admin` (FastAPI, cùng image API, lệnh chạy khác), giao diện HTML tối giản do chính service này trả (không qua Next.js của web tenant). Port `127.0.0.1:8100`, không bao giờ `0.0.0.0`. Founder vào bằng đường hầm SSH tới máy chủ.
- **Cô lập mạng (bắt buộc):** `admin` **không** nằm trên mạng `default` hay `edge`. Nó chỉ có 2 mạng riêng: `admin_db` (`internal: true`, chỉ `admin` và `db`) để tới DB, và `admin_port` (chỉ mình `admin`) để Docker publish cổng 127.0.0.1:8100 (Docker không publish cổng của container chỉ nằm trên mạng internal). Container `web` (nhận request Internet) và `api` không tới được `admin:8100`.
- Không bao giờ trỏ hostname nào của Cloudflare Tunnel tới `admin`. Test `docker compose config` (cả khi bật `infra/tunnel.compose.yaml`) khóa: `admin` chỉ có 2 mạng trên, cổng chỉ bind 127.0.0.1, `web`/`api`/`cloudflared` không trên `admin_db`/`admin_port`, như test mạng `one_inquiry_feed` (#244).
- **Chấp nhận (review #357):** `admin_port` không thể là mạng internal (Docker không publish cổng khi đó), nên container `admin` vẫn có đường ra Internet. Service không gọi ra ngoài và không nhận gì từ Internet; nếu cần siết thêm thì chặn bằng tường lửa máy chủ (DOCKER-USER), không làm trong compose.
- IP cho giới hạn đăng nhập lấy từ kết nối trực tiếp (không tin header X-Forwarded-For vì `admin` không đi qua proxy/tunnel). Vào qua đường hầm SSH thì mọi người dùng cùng một IP kết nối, nên giới hạn theo IP thực tế là giới hạn chung; khóa theo tài khoản (5 lần) nằm trong DB.
- Chuỗi kết nối `ADMIN_DATABASE_URL` dùng `one_platform`; service `api`/`web`/`worker`/`sync` không có chuỗi này.
- Bảo vệ thêm: CSRF token mọi form, header chống nhúng khung, không cache, giới hạn tần suất, phiên 1 giờ.

### D4. Chức năng
| Chức năng | Cách làm | Ghi chú |
| --- | --- | --- |
| Danh sách tổ chức | Tên, mã, trạng thái, ngày tạo, số người dùng, lần đăng nhập gần nhất, chi phí model tháng này | Chỉ số đếm, không đọc dữ liệu kinh doanh |
| Tạo tổ chức | Form thay `python -m onboard`, cùng logic `onboard.onboard()` (tách phần lõi dùng chung) | Mật khẩu chủ: D7 |
| Sửa | Tên, ngân sách tháng mặc định, ghi chú nội bộ | Đổi mã (slug) chưa làm |
| Tạm ngưng / mở lại | `status=suspended`: khách chỉ xem, agent và lịch dừng, tin gửi đi dừng; mở lại về `active` | Không mất dữ liệu. PR 3 thêm test quét `pg_proc`: mọi hàm SECURITY DEFINER trả `organization_id` phải lọc `status` và `deleted_at`, để khóa cho hàm viết sau |
| Đặt lại mật khẩu chủ | D7, đăng xuất mọi phiên của người đó | Chỉ khi người đó không thuộc tổ chức khác (như ONE-106) |
| Sao lưu / xuất | D8 | |
| Làm sạch dữ liệu (reset) | D9 | Tự sao lưu trước |
| Xóa | D5 | Tự sao lưu trước |

### D5. Xóa = tạm ngưng + đánh dấu xóa, xóa hẳn sau thời gian chờ
1. **Xóa**: `deleted_at=now()`, `status=suspended`, thu hồi mọi phiên, tự tạo bản sao lưu (D8). Không ai đăng nhập được; dữ liệu còn nguyên. Trong thời gian chờ có nút **Khôi phục**.
2. **Xóa hẳn (purge)**: chỉ bấm được sau ≥ 30 ngày kể từ bước 1, qua xác nhận 2 bước (D6). Hàm purge xóa mọi dòng của tổ chức theo danh mục bảng (D9), kể cả `audit_events` của tổ chức đó, và cả dữ liệu người dùng không có `organization_id`:
   - người dùng **chỉ** thuộc tổ chức này: xóa `sessions`, `user_credentials`, `users` của họ;
   - người dùng thuộc thêm tổ chức khác: chỉ xóa membership ở tổ chức này và thu hồi phiên đang trỏ vào nó; tài khoản giữ nguyên;
   - dòng `organizations` xóa hẳn; `platform_audit_events` chỉ giữ id tổ chức (uuid, không khóa ngoại), không giữ tên/mã.
3. Nhật ký: trigger append-only của `audit_events` chỉ cho DELETE khi trong giao dịch có `set_config('one.purge_org', <id>, true)` do hàm purge đặt **và** `OLD.organization_id` khớp id đó **và** `current_user = one_owner` (xem D2). Vì `one_owner` cũng là role chạy migration, PR 6 thêm điều kiện chặt hơn ngay trong trigger: tổ chức `OLD.organization_id` phải có `deleted_at` từ 30 ngày trở lên. Mọi role khác, mọi tổ chức khác vẫn bị chặn. Bản ghi về việc purge nằm ở `platform_audit_events` (append-only, không bao giờ purge, chỉ id + số dòng đã xóa theo nhóm).
4. Không có xóa hẳn tự động.
5. **Đã làm (ONE-178):** `platform_org_delete` (slug + bước TOTP mới, cần sao lưu ≤30 phút do service tự làm ngay trước, từ chối tổ chức có sổ cái tiền, trần 2/24 giờ; tạm ngưng + `deleted_at`, thu hồi mọi phiên đang ở tổ chức đó), `platform_org_restore` (gõ slug; bỏ `deleted_at`, vẫn tạm ngưng tới khi bấm Mở lại), `platform_org_purge` (chỉ khi `deleted_at` ≥ 30 ngày, slug + TOTP, trần 2/24 giờ; xóa mọi bảng có `organization_id` trừ `platform_*`, thử lại theo khóa ngoại; người chỉ thuộc tổ chức này mất tài khoản, người thuộc thêm tổ chức khác chỉ mất membership + phiên trỏ vào; ghi `platform.org_purge` {txid} rồi `platform.org_purged` {rows, users}). Service xóa luôn thư mục sao lưu của tổ chức sau khi xóa hẳn (trang ghi rõ để tải bản cần giữ về trước). **Cơ chế mở trigger khác mục 3:** không dùng `set_config('one.purge_org')` (role nào cũng đặt được) mà dùng hàm `platform_wipe_allowed(org)`: chỉ `current_user = one_owner`, chỉ khi `platform_audit_events` có `platform.org_reset` hoặc `platform.org_purge` của đúng tổ chức với `txid = txid_current()`, và với purge thêm `deleted_at` ≥ 30 ngày. Áp cho `forbid_mutation` (mọi bảng chỉ-thêm, kể cả `audit_events`), `case_drafts_guard`, `app_outbox_keep_live`, `autonomy_rules_guard` (chỉ purge). **Sổ cái của ONE khi xóa hẳn khách (Founder chọn 18/12, review #379 M1):** giữ sổ, bỏ liên kết. `ledger_customers.client_org_id` chuyển `ON DELETE SET NULL` (tên, MST, hóa đơn, thu tiền giữ nguyên; khách thành khách thường không gắn tổ chức), `ledger_expenses.source_org_id` bỏ khóa ngoại (dòng chi phí AI đã nhập giữ id cũ làm lịch sử). Xóa và xóa hẳn từ chối `platform:client_active` khi ONE còn gói đang tính tiền tổ chức đó (gói của khách gắn tổ chức chưa có tháng kết thúc hoặc kết thúc từ tháng này trở đi, giờ VN): kết thúc gói trong sổ cái trước. Để thấy các dòng đó của tổ chức ONE, one_owner có 2 policy SELECT chỉ cho khách có gắn tổ chức và gói của họ. Ghi chú: sự kiện `platform.org_create` (ONE-173) đã ghi slug vào `platform_audit_events` nên slug còn lại ở dòng đó sau purge (bảng chỉ-thêm). Email báo Founder khi có thao tác phá hủy: chưa làm (cần gửi ra ngoài, ticket sau).

### D6. Xác nhận 2 bước cho thao tác phá hủy (reset, xóa, xóa hẳn, đặt lại mật khẩu)
- Bước 1: bấm nút → trang tóm tắt sẽ mất gì (số dòng theo nhóm bảng).
- Bước 2: gõ lại **mã tổ chức** + **mã TOTP mới**. Hàm DB nhận mã xác nhận một lần (sinh ở bước 1, hết hạn 5 phút, dùng một lần) và kiểm lại; không có chỉ bấm một lần là xong.

### D7. Đặt mật khẩu chủ (tạo mới và đặt lại)
- Hệ thống sinh mật khẩu ngẫu nhiên 16 ký tự, hiện **một lần** trên màn hình để anh chép gửi khách qua kênh riêng; DB chỉ giữ băm argon2id; không ghi log/audit.
- Nợ đi kèm: người chủ chưa tự đổi được mật khẩu trên web (nợ ONE-106) → làm cùng đợt (trang "Đổi mật khẩu" cho mọi người dùng).

### D8. Sao lưu = file mã hóa riêng từng tổ chức
- Xuất mọi bảng có `organization_id` của một tổ chức ra JSON Lines, nén, mã hóa bằng **khóa công khai** (sealed box như ADR-0003 D5, cặp khóa mới `ONE_BACKUP_PUBLIC_KEY`). Máy chủ chỉ có khóa công khai: kẻ lấy được file hay máy chủ cũng không mở được. **Khóa riêng anh giữ ngoài máy chủ** (máy Windows + bản in/USB).
- Kèm dòng `organizations` và danh sách người dùng của tổ chức (id, email, tên, vai trò, trạng thái) để khôi phục được; **không** đưa vào file: mật khẩu băm, phiên, khóa TOTP, mã xác nhận (khôi phục thì đặt lại mật khẩu). Bí mật kết nối nguồn đã là ciphertext thì giữ nguyên.
- File ghi vào thư mục `./backups` trên máy chủ (volume, quyền 700) và tải được qua trang quản trị. Giữ 10 bản gần nhất mỗi tổ chức.
- **Đã làm (ONE-176):** hàm `platform_backup_begin` (trần 20 lần/24 giờ toàn nền tảng, ghi `platform.backup` + `org.backup`) và `platform_backup_rows` (chỉ đọc được trong 15 phút sau khi chính quản trị viên đó bắt đầu sao lưu tổ chức đó; chỉ bảng có `organization_id`, trừ `platform_*` và `biz_order_recipients`; `users` chỉ id/email/tên/trạng thái). Người nhận đơn sàn (`biz_order_recipients`) **không** vào bản sao lưu để người đã xóa không quay lại khi khôi phục bản cũ (review #355). File: khóa SecretBox ngẫu nhiên mỗi bản, niêm phong bằng `ONE_BACKUP_PUBLIC_KEY`; chia khúc 1 MiB có số thứ tự + cờ khúc cuối trong phần mã hóa (cắt/đảo khúc bị từ chối). Lưu ở volume `admin_backups` thay cho thư mục `./backups` (không phụ thuộc quyền thư mục máy chủ). Rủi ro chấp nhận: service `admin` bị chiếm đọc được dữ liệu mọi tổ chức qua `platform_backup_rows` (như đã đặt được mật khẩu chủ, xem Rủi ro còn lại); dữ liệu khác đã xóa theo yêu cầu (ví dụ đồng ý nhận tin) vẫn có trong bản cũ cho tới khi bản đó bị đẩy ra khỏi 10 bản gần nhất.
- Khôi phục từ file: chưa làm trong đợt này (ticket sau); lúc cần thì dùng công cụ dòng lệnh với khóa riêng, vào một tổ chức mới.
- Bản sao lưu toàn bộ DB (pg_dump) vẫn là việc vận hành máy chủ riêng, không thay bằng cái này.

### D9. Danh mục bảng và "làm sạch dữ liệu"
- File code `tenant_tables.py` xếp **mọi** bảng của schema `public` (không chỉ bảng có `organization_id`) vào 1 trong 5 nhóm: `platform` (bảng `platform_*`, không theo tổ chức), `identity` (`organizations`, `memberships`, và `users`/`user_credentials`/`sessions` xử lý theo người dùng như D5), `config` (chính sách, agent, ngân sách, hồ sơ doanh nghiệp, nguồn dữ liệu, kết nối, công tắc tin), `business` (dữ liệu đồng bộ, khách hỏi, Việc, task, báo cáo, tin gửi đi, sổ, KPI…), `audit`. Test CI thất bại nếu migration mới thêm bảng bất kỳ mà chưa xếp nhóm, hoặc bảng tham chiếu `users`/`organizations` mà cách xóa không được khai → không bảng nào bị quên khi sao lưu/làm sạch/xóa hẳn.
- **Làm sạch**: tự sao lưu → xóa nhóm `business` của tổ chức (đúng thứ tự khóa ngoại) → ghi audit. Giữ tổ chức, tài khoản, agent, chính sách, ngân sách, nguồn dữ liệu (lần đồng bộ sau kéo lại dữ liệu từ nguồn). `audit_events` giữ nguyên.
- **Đã làm (ONE-177):** `platform_org_reset(session, org, slug gõ lại, bước TOTP mới)` trong DB: cần bản sao lưu do chính quản trị viên đó bắt đầu trong 30 phút (service luôn sao lưu ngay trước), trần 2 lần/24 giờ, từ chối tổ chức có sổ cái tiền của ONE (`ledger_invoices/payments/expenses/capital`). Xóa theo danh sách cố định trong DB `platform_reset_tables()` = `tenant_tables.RESET` = nhóm business **trừ** `tasks`, `task_runs`, `approvals` (lịch sử việc của agent: `usage_ledger`, `autonomy_rules`, `agent_schedules` trỏ tới mà không có ON DELETE; giữ để chi phí model và luật tự gửi vẫn khớp). Thứ tự khóa ngoại tự dò (bảng còn bị trỏ thì thử lại lượt sau). Trigger chỉ-thêm (`forbid_mutation`, `case_drafts_guard`, `app_outbox_keep_live`) cho DELETE đi qua chỉ khi `current_user = one_owner` **và** trong cùng giao dịch đã có sự kiện `platform.org_reset` của đúng tổ chức (ghi `txid`); chỉ hàm thuộc one_owner ghi được `platform_audit_events`. Test CI: danh sách DB = `tenant_tables.RESET`, và không bảng giữ lại nào trỏ tới bảng bị xóa mà không ON DELETE.

### D10. Thứ tự triển khai (mỗi PR nhỏ, review độc lập, tất cả thuộc E2)
| PR | Nội dung | Phụ thuộc |
| --- | --- | --- |
| 1 | ONE-108 (#237): cấp/hủy phiên tenant qua hàm SECURITY DEFINER, thu quyền ghi `sessions` của `one_app` | — |
| 2 | Role `one_platform` (không còn `one_platform_owner`, xem D2): thêm vào `infra/init-roles.sh` (DB mới) + script `python -m provision_platform` chạy một lần bằng `one_bootstrap` cho máy đang chạy (ghi ONBOARDING, biến mật khẩu mới trong `.env`); test tạo role bằng `TEST_ADMIN_DATABASE_URL` như `test_sync`. Migration (chạy bằng `one_owner`) chỉ tạo bảng `platform_admins`, `platform_sessions`, `platform_audit_events`, mã xác nhận, hàm, và GRANT khi role đã có. CLI tạo quản trị viên; `tenant_tables.py` + test xếp nhóm | 1 |
| 3 | **Chia 3a/3b/3c khi làm:** 3a ONE-169 (đã xong); 3b ONE-173 = tạo/đổi tên/tạm ngưng/mở lại (hàm DB, trần 10 lần tạo và 20 lần đổi trạng thái mỗi 24 giờ, gõ lại mã khi đổi trạng thái); 3c ONE-174 = đặt lại mật khẩu chủ (D6/D7) + CLI `platform_admin reset-totp` + trần đổi tên 30/24 giờ; 3d ONE-175 = người dùng tự đổi mật khẩu (trang `/account` trên web tổ chức, `POST /auth/password`; hash chỉ đọc/ghi qua `one_auth` bằng `auth_password_lookup`/`auth_password_change`, migration 100; đổi xong đăng xuất mọi phiên khác, giữ phiên hiện tại; 5 lần/giờ mỗi người; được cả khi tổ chức tạm ngưng; không có "quên mật khẩu" qua email vì cần gửi ra ngoài). D6 làm trong DB bằng slug gõ lại + bước TOTP mới (chung luật không dùng lại với đăng nhập) thay cho mã xác nhận riêng 5 phút: cùng tác dụng chống bấm nhầm và dùng lại, ít trạng thái hơn. Tạm ngưng **không** đăng xuất người dùng của tổ chức (họ vẫn xem được, chỉ bị chặn ghi); đặt lại mật khẩu chủ thì đăng xuất người đó. Danh sách vai trò agent khi tạo do service gửi (lấy từ `onboard.ROLES`), DB chỉ kiểm số lượng (review #361 Info, chấp nhận vì service đã được tin, xem Rủi ro còn lại). Ghi chú 3a: 3a = service `admin` + mạng riêng + đăng nhập TOTP (mỗi mã chỉ mở một phiên: DB nhớ bước 30 giây đã dùng) + danh sách; 3b = phần còn lại. Service `admin` + mạng riêng (D3) + trang: đăng nhập TOTP, danh sách, tạo, sửa, tạm ngưng/mở lại, đặt lại mật khẩu chủ; người dùng tự đổi mật khẩu; test quét `pg_proc` lọc status | 2 |
| 4 | Sao lưu mã hóa + tải file + CLI giải mã (chạy trên máy anh) | 2 |
| 5 | Làm sạch dữ liệu | 4 |
| 6 | Xóa / khôi phục / xóa hẳn sau 30 ngày | 4 |

Mỗi PR có test âm: `one_app`/`one_sync` gọi hàm nền tảng bị từ chối; phiên tenant không vào được trang quản trị; thiếu/sai TOTP, mã xác nhận hết hạn hoặc dùng lại bị từ chối; purge trước 30 ngày bị từ chối; reset/purge không chạm dòng của tổ chức khác.

## Điểm đã chốt (17/12/2026, đồng ý cả 8)
1. **Dịch vụ quản trị riêng** (cổng 127.0.0.1:8100, giao diện đơn giản riêng) thay vì thêm trang vào web ONE hiện tại.
2. **Đăng nhập quản trị cần mã TOTP** trên điện thoại, ngoài mật khẩu.
3. **Xóa hẳn sau ≥ 30 ngày**, phải bấm tay, không tự động.
4. **Xóa hẳn được xóa cả nhật ký audit của tổ chức đó**; chỉ giữ dòng tóm tắt không có dữ liệu cá nhân ở nhật ký nền tảng.
5. **Làm sạch** giữ tổ chức, tài khoản, agent, chính sách, ngân sách, nguồn dữ liệu; xóa dữ liệu kinh doanh, Việc, báo cáo, khách hỏi, tin gửi đi.
6. **Sao lưu mã hóa bằng khóa công khai, khóa riêng anh giữ ngoài máy chủ**; không chứa mật khẩu; khôi phục để ticket sau.
7. **Mật khẩu chủ do hệ thống sinh**, hiện một lần.
8. **Làm ONE-108 trước** (vá lỗ hổng phiên đang mở).

## Phương án đã cân nhắc
| Phương án | Lý do không chọn |
| --- | --- |
| Cho `one_app` BYPASSRLS, thêm vai trò `platform` trong web tenant | Một lỗi route tenant thành lộ dữ liệu mọi khách; trái ADR-0001. |
| Dùng `one_bootstrap` trong service quản trị | Role quản trị DB toàn quyền nằm thường trực trong một tiến trình web; mọi lỗi SQL injection thành toàn quyền. |
| Chỉ làm script CLI đẹp hơn | Không giải quyết nhu cầu xem danh sách và thao tác nhanh; vẫn phải gõ mật khẩu DB. |
| Xóa hẳn ngay khi bấm | Không có đường lùi khi bấm nhầm hoặc khách quay lại. |
| Sao lưu bằng khóa đối xứng trong `.env` | Ai lấy được máy chủ là mở được mọi bản sao lưu. |

## Rủi ro còn lại
- Máy chủ bị chiếm quyền root thì mọi lớp trên đều vô nghĩa; thiết kế này chỉ giảm thiệt hại khi một tiến trình ứng dụng bị chiếm.
- **Service `admin` bị chiếm** (khác với web/api bị chiếm): DB không tự kiểm được TOTP, và băm mật khẩu tính ở service. Kẻ chiếm `admin` tự làm được bước 1 và 2 của D6, đặt được mật khẩu chủ mọi tổ chức (tức vào web của mọi khách), tạm ngưng, làm sạch, đánh dấu xóa. Xác nhận 2 bước chỉ chống bấm nhầm, không chống trường hợp này. Hàng rào còn lại nằm trong DB: purge luôn chờ ≥ 30 ngày tính từ `deleted_at` (không rút ngắn được qua hàm); trần mỗi ngày trong hàm DB (ví dụ ≤ 5 lần đặt lại mật khẩu chủ, ≤ 2 làm sạch, ≤ 2 xóa); làm sạch/xóa luôn tự sao lưu trước; mọi thao tác phá hủy gửi email báo Founder (kênh ngoài) để phát hiện sớm. Vì vậy `admin` phải là service nhỏ nhất có thể, không đọc input từ Internet (D3).
- **Hàm DB tin service `admin` (review #355):** DB không giữ mật khẩu rõ hay khóa TOTP, nên `platform_session_issue` không tự kiểm được mật khẩu/mã; ai có `ADMIN_DATABASE_URL` (mật khẩu role `one_platform`) gọi thẳng được hàm này để tự cấp phiên cho bất kỳ quản trị viên nào, hoặc gọi `platform_login_failed` để khóa họ 15 phút. Chống dùng lại mã (ONE-169) chỉ có tác dụng khi service trung thực. Vì vậy mật khẩu `one_platform` và `ONE_PLATFORM_TOTP_KEY` chỉ nằm trong `.env` và service `admin`, và mọi thao tác vẫn ghi `platform_audit_events`.
- Writer và reviewer cùng loại model (GOVERNANCE mục F): reviewer phải chạy lại test âm và probe thật.
- Mất khóa riêng sao lưu = mất khả năng mở các bản sao lưu cũ.

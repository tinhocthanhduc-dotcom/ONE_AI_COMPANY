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
| Vai trò DB | `one_app` (API, NOBYPASSRLS), `one_owner` (chủ các hàm SECURITY DEFINER, chịu FORCE RLS, chỉ có policy đọc cho xác thực), `one_sync`, `one_bootstrap` (quản trị DB, vượt RLS, chỉ dùng qua CLI). |
| Trạng thái tổ chức | `organizations.status` ∈ `active`/`suspended`, `deleted_at`. `suspended`: API chỉ cho đọc (main.py dòng 210); worker task và tin gửi đi chỉ chạy tổ chức `active` (006, 007), nhưng nhiều hàm chọn tổ chức đến hạn khác (lịch agent 024, Việc 045, bản tin 048, thu nợ 050, …) **chưa** lọc `status`. `deleted_at`: không đăng nhập được. Chưa có gì đặt các giá trị này ngoài SQL tay. |
| Phiên | `one_app` có INSERT/UPDATE trên `sessions` (không RLS) → giả được phiên owner bất kỳ nếu `one_app` bị chiếm (#237). |
| Audit | `audit_events` có trigger chặn UPDATE/DELETE/TRUNCATE với mọi role. |
| Dữ liệu một tổ chức | ~85 bảng, phần lớn có `organization_id`. Chưa có danh mục bảng nào là cấu hình, dữ liệu kinh doanh, nhật ký. |
| Mạng | API `127.0.0.1:8000`, web `127.0.0.1:3000`; Founder vào qua đường hầm SSH. |

## Quyết định đề xuất

### D1. Vai trò "quản trị nền tảng" tách hẳn khỏi tài khoản tổ chức
- Bảng mới `platform_admins` (email, tên, mật khẩu argon2id, khóa TOTP đã mã hóa, trạng thái) **không** dùng chung `users`/`memberships`. Chủ một tổ chức, kể cả Thành Đức, không bao giờ có quyền nền tảng qua web tenant; tài khoản quản trị nền tảng không đăng nhập được web tenant.
- Phiên riêng `platform_sessions` (hết hạn 1 giờ, cookie riêng `one_platform_session`, SameSite=Strict), chỉ ghi qua hàm SECURITY DEFINER.
- Tạo quản trị viên đầu tiên bằng CLI một lần (`python -m platform_admin add`, cần `BOOTSTRAP_DATABASE_URL` như hôm nay). Sau đó mọi việc làm trên trang quản trị.
- Đăng nhập: email + mật khẩu + mã 6 số TOTP (Google Authenticator/Authy). Sai 5 lần/15 phút khóa tạm theo email và IP.

### D2. Tách quyền ở database bằng hàm SECURITY DEFINER, không cho role nào của ứng dụng BYPASSRLS
- Role đăng nhập mới `one_platform` (NOBYPASSRLS, không quyền trên bảng nào). Nó **chỉ** có EXECUTE trên các hàm `platform_*`.
- Các hàm thuộc role mới `one_platform_owner` (NOLOGIN, BYPASSRLS, chỉ có đúng quyền trên bảng mà hàm cần). Mỗi hàm tự kiểm tra: phiên nền tảng hợp lệ (nhận băm token, kiểm trong DB như D1), bước xác nhận (D6) nếu là thao tác phá hủy, rồi ghi `platform_audit_events`.
- `one_app` và `one_sync` **không** được EXECUTE hàm `platform_*`. Test âm: gọi từ `one_app` phải bị từ chối; `one_platform` SELECT thẳng bảng tenant phải bị từ chối.
- Vì sao không cho `one_app` BYPASSRLS hay thêm role `platform` vào web hiện tại: một lỗi ở bất kỳ route nào của API tenant khi đó thành lộ dữ liệu mọi khách. Với hàm SECURITY DEFINER, bề mặt nguy hiểm thu lại còn vài hàm có thể review từng dòng.

### D3. Dịch vụ quản trị riêng, chỉ mở trong máy chủ
- Service compose mới `admin` (FastAPI, cùng image API, lệnh chạy khác), giao diện HTML tối giản do chính service này trả (không qua Next.js của web tenant). Port `127.0.0.1:8100`, không bao giờ `0.0.0.0`. Vào bằng đường hầm SSH như web hiện tại.
- Chuỗi kết nối `ADMIN_DATABASE_URL` dùng `one_platform`; service `api`/`web`/`worker`/`sync` không có chuỗi này.
- Bảo vệ thêm: CSRF token mọi form, header chống nhúng khung, không cache, giới hạn tần suất, phiên 1 giờ.

### D4. Chức năng
| Chức năng | Cách làm | Ghi chú |
| --- | --- | --- |
| Danh sách tổ chức | Tên, mã, trạng thái, ngày tạo, số người dùng, lần đăng nhập gần nhất, chi phí model tháng này | Chỉ số đếm, không đọc dữ liệu kinh doanh |
| Tạo tổ chức | Form thay `python -m onboard`, cùng logic `onboard.onboard()` (tách phần lõi dùng chung) | Mật khẩu chủ: D7 |
| Sửa | Tên, ngân sách tháng mặc định, ghi chú nội bộ | Đổi mã (slug) chưa làm |
| Tạm ngưng / mở lại | `status=suspended`: khách chỉ xem, agent và lịch dừng, tin gửi đi dừng; mở lại về `active` | Không mất dữ liệu. PR 3 thêm lọc `status='active'` vào mọi hàm `*_due_organizations`/`*_organizations` còn thiếu, có test |
| Đặt lại mật khẩu chủ | D7, đăng xuất mọi phiên của người đó | Chỉ khi người đó không thuộc tổ chức khác (như ONE-106) |
| Sao lưu / xuất | D8 | |
| Làm sạch dữ liệu (reset) | D9 | Tự sao lưu trước |
| Xóa | D5 | Tự sao lưu trước |

### D5. Xóa = tạm ngưng + đánh dấu xóa, xóa hẳn sau thời gian chờ
1. **Xóa**: `deleted_at=now()`, `status=suspended`, thu hồi mọi phiên, tự tạo bản sao lưu (D8). Không ai đăng nhập được; dữ liệu còn nguyên. Trong thời gian chờ có nút **Khôi phục**.
2. **Xóa hẳn (purge)**: chỉ bấm được sau ≥ 30 ngày kể từ bước 1, qua xác nhận 2 bước (D6). Hàm purge xóa mọi dòng của tổ chức theo danh mục bảng (D9), kể cả `audit_events` của tổ chức đó.
3. Nhật ký: trigger append-only của `audit_events` được nới **chỉ** cho `one_platform_owner` trong hàm purge (kiểm `current_user`), vẫn chặn mọi role khác. Bản ghi về việc purge nằm ở `platform_audit_events` (append-only, không bao giờ purge, không chứa tên/email khách, chỉ id + mã + số dòng đã xóa).
4. Không có xóa hẳn tự động.

### D6. Xác nhận 2 bước cho thao tác phá hủy (reset, xóa, xóa hẳn, đặt lại mật khẩu)
- Bước 1: bấm nút → trang tóm tắt sẽ mất gì (số dòng theo nhóm bảng).
- Bước 2: gõ lại **mã tổ chức** + **mã TOTP mới**. Hàm DB nhận mã xác nhận một lần (sinh ở bước 1, hết hạn 5 phút, dùng một lần) và kiểm lại; không có chỉ bấm một lần là xong.

### D7. Đặt mật khẩu chủ (tạo mới và đặt lại)
- Hệ thống sinh mật khẩu ngẫu nhiên 16 ký tự, hiện **một lần** trên màn hình để anh chép gửi khách qua kênh riêng; DB chỉ giữ băm argon2id; không ghi log/audit.
- Nợ đi kèm: người chủ chưa tự đổi được mật khẩu trên web (nợ ONE-106) → làm cùng đợt (trang "Đổi mật khẩu" cho mọi người dùng).

### D8. Sao lưu = file mã hóa riêng từng tổ chức
- Xuất mọi bảng có `organization_id` của một tổ chức ra JSON Lines, nén, mã hóa bằng **khóa công khai** (sealed box như ADR-0003 D5, cặp khóa mới `ONE_BACKUP_PUBLIC_KEY`). Máy chủ chỉ có khóa công khai: kẻ lấy được file hay máy chủ cũng không mở được. **Khóa riêng anh giữ ngoài máy chủ** (máy Windows + bản in/USB).
- Không đưa vào file: mật khẩu băm, phiên, khóa TOTP, mã xác nhận. Bí mật kết nối nguồn đã là ciphertext thì giữ nguyên.
- File ghi vào thư mục `./backups` trên máy chủ (volume, quyền 700) và tải được qua trang quản trị. Giữ 10 bản gần nhất mỗi tổ chức.
- Khôi phục từ file: chưa làm trong đợt này (ticket sau); lúc cần thì dùng công cụ dòng lệnh với khóa riêng, vào một tổ chức mới.
- Bản sao lưu toàn bộ DB (pg_dump) vẫn là việc vận hành máy chủ riêng, không thay bằng cái này.

### D9. Danh mục bảng và "làm sạch dữ liệu"
- File code `tenant_tables.py` xếp **mọi** bảng có `organization_id` vào 1 trong 4 nhóm: `identity` (tổ chức, membership), `config` (chính sách, agent, ngân sách, hồ sơ doanh nghiệp, nguồn dữ liệu, kết nối, công tắc tin), `business` (dữ liệu đồng bộ, khách hỏi, Việc, task, báo cáo, tin gửi đi, sổ, KPI…), `audit`. Test CI thất bại nếu migration mới thêm bảng có `organization_id` mà chưa xếp nhóm → không bảng nào bị quên khi sao lưu/làm sạch/xóa hẳn.
- **Làm sạch**: tự sao lưu → xóa nhóm `business` của tổ chức (đúng thứ tự khóa ngoại) → ghi audit. Giữ tổ chức, tài khoản, agent, chính sách, ngân sách, nguồn dữ liệu (lần đồng bộ sau kéo lại dữ liệu từ nguồn). `audit_events` giữ nguyên.

### D10. Thứ tự triển khai (mỗi PR nhỏ, review độc lập, tất cả thuộc E2)
| PR | Nội dung | Phụ thuộc |
| --- | --- | --- |
| 1 | ONE-108 (#237): cấp/hủy phiên tenant qua hàm SECURITY DEFINER, thu quyền ghi `sessions` của `one_app` | — |
| 2 | Migration: role `one_platform`/`one_platform_owner`, `platform_admins`, `platform_sessions`, `platform_audit_events`, mã xác nhận; hàm đăng nhập/phiên; CLI tạo quản trị viên; `tenant_tables.py` + test xếp nhóm | 1 |
| 3 | Service `admin` + trang: đăng nhập TOTP, danh sách, tạo, sửa, tạm ngưng/mở lại, đặt lại mật khẩu chủ; người dùng tự đổi mật khẩu | 2 |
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
- Writer và reviewer cùng loại model (GOVERNANCE mục F): reviewer phải chạy lại test âm và probe thật.
- Mất khóa riêng sao lưu = mất khả năng mở các bản sao lưu cũ.

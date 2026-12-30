# Quy trình chuẩn mở khách hàng mới (ONE-031)

Áp dụng cho **mọi** doanh nghiệp dùng ONE. Mỗi khách hàng là một tổ chức riêng, dữ liệu cách ly bằng RLS; không có bước nào dành riêng cho một khách hàng cụ thể.

## Lệnh tạo ra những gì

Một lệnh `python -m onboard` tạo tất cả trong **một transaction** (lỗi ở bất kỳ bước nào thì không ghi gì):

| Thành phần | Nội dung |
| --- | --- |
| Tổ chức | Tên, slug (mã ngắn duy nhất, mặc định lấy từ tên, bỏ dấu), trạng thái active |
| Tài khoản chủ sở hữu | Email (không phân biệt hoa thường), tên hiển thị, mật khẩu argon2id, vai trò `owner` |
| Hồ sơ doanh nghiệp | Phiên bản 1 chỉ có tên; người chủ điền ngành, sản phẩm, khách hàng, giọng văn ở trang **Hồ sơ** |
| Chính sách | Phiên bản 1: mọi task con của CEO và mọi hành động ra ngoài cần người duyệt (giống mặc định trên web) |
| Agent chuẩn | Research, CEO, Finance, Auditor, đều dùng **model giả** (không tốn tiền) |
| Ngân sách | Ngân sách tháng hiện tại (giờ Việt Nam) cho tổ chức và cho từng agent; mặc định **0 đ** = agent chưa chạy được cho tới khi chủ sở hữu nâng hạn mức |
| Nhật ký | Một sự kiện audit `org.onboard` (không chứa email, tên hay mật khẩu) |

Phân quyền khi ghi: role bootstrap (quản trị DB) **chỉ** tạo tổ chức, tài khoản, mật khẩu và membership. Chính sách, agent, ngân sách và audit được ghi sau khi chuyển sang role `one_app` trong đúng tổ chức đó, nên chịu RLS giống hệt API.

Lệnh **từ chối, không ghi gì** khi: email đã có tài khoản; slug đã có tổ chức; tên rỗng hoặc quá 200 ký tự; email sai dạng; slug sai dạng (3–40 ký tự `a-z 0-9 -`, không bắt đầu/kết thúc bằng `-`); ngân sách ngoài 0 – 1.000.000.000 đ; mật khẩu dưới 12 ký tự hoặc hai lần gõ không khớp; chuỗi kết nối không phải role bootstrap.

## Các bước (trên máy chủ chạy ONE, ví dụ Z2)

Chuẩn bị: thông tin khách hàng (tên doanh nghiệp, email người chủ, tên người chủ), mật khẩu ban đầu ít nhất 12 ký tự để người chủ đổi sau.

1. Vào thư mục dự án (thay `<thu-muc-ONE-tren-may>`) và cập nhật bản mới:
   ```
   cd <thu-muc-ONE-tren-may> && git pull && docker compose up -d --build --wait
   ```
2. Nạp chuỗi kết nối quản trị vào biến của phiên shell (gõ ẩn, không vào lịch sử lệnh). Dùng **bash**. Mật khẩu là `POSTGRES_PASSWORD` trong `.env`; tên DB theo `POSTGRES_DB` (mặc định `one_local`). Mật khẩu có ký tự đặc biệt (`@ : / ? # % &` …) phải viết dạng percent-encode (ví dụ `@` → `%40`).
   ```
   read -rsp "Mat khau one_bootstrap: " PGPW; echo; export BOOTSTRAP_DATABASE_URL="postgresql+psycopg://one_bootstrap:${PGPW}@db:5432/one_local"; unset PGPW
   ```
3. Chạy lệnh mở khách hàng (thay phần trong ngoặc kép). Lệnh hỏi mật khẩu chủ sở hữu hai lần, gõ ẩn:
   ```
   docker compose run --rm -e BOOTSTRAP_DATABASE_URL api python -m onboard --org-name "Ten doanh nghiep" --owner-email chu@doanhnghiep.vn --owner-name "Ten nguoi chu"
   ```
   Tùy chọn: `--slug ma-ngan` (tự đặt mã), `--monthly-vnd 50000` (ngân sách tháng cho tổ chức và mỗi agent; để trống = 0), `--sales-model marketplace` (khách chỉ bán trên Shopee / TikTok Shop, xem mục dưới).
4. Xóa biến quản trị khỏi phiên shell:
   ```
   unset BOOTSTRAP_DATABASE_URL
   ```
5. Gửi người chủ địa chỉ web, email đăng nhập và mật khẩu ban đầu qua kênh riêng (không gửi trong nhóm chung). Nhắc đổi mật khẩu khi có chức năng đổi mật khẩu.
6. Người chủ đăng nhập web và kiểm tra:
   - **Hồ sơ**: điền ngành nghề, sản phẩm/dịch vụ, khách hàng mục tiêu, giọng văn (agent đọc hồ sơ này).
   - **Agent**: có 7 agent Research, CEO, Finance, Auditor, Sales, Marketing, Operations (Sales thêm từ ONE-037, Marketing và Operations từ ONE-040; tổ chức tạo trước đó thêm ở trang Agent).
   - **Chi phí**: nâng hạn mức tháng này cho tổ chức và cho agent cần dùng (đây là trần chi tiêu). Sang tháng mới, tạo ngân sách tháng đó ở **Thiết lập**.
   - **Giao task** thử một việc bằng model giả, xem báo cáo.
   - Chỉ khi cần model thật: bật theo README mục ONE-025 rồi đổi model cho từng agent (tốn tiền thật).

## Đưa dữ liệu vào và bật việc nhắc (ONE-231)

Làm trên web, chủ đăng nhập rồi mở **Thiết lập › Bắt đầu**:

1. **Đưa dữ liệu vào:** nối KiotViet hoặc Sapo bằng một form, hoặc xuất file từ phần mềm đang dùng rồi tải lên (khách hàng, sản phẩm, đơn hàng, công nợ, tồn kho). Giữ nguyên tên cột; thiếu cột nào trang sẽ nói tên cột đó. Có file mẫu để tải.
2. Đợi khoảng một phút, tải lại trang: xem đã đọc bao nhiêu dòng.
3. **Bật việc ONE nhắc:** nhắc nợ đến hạn, mời khách cũ mua lại, xin đánh giá sau đơn, gọi lại khách lâu không mua, nhắc nhập hàng, gọi khách sắp hết bảo hành, kế hoạch tháng và tuần, kế hoạch ngày (ONE-243). Trang nói trước sẽ mở bao nhiêu Việc với các việc đếm được. Tổ chức mới mặc định tắt tất cả; khách có app riêng đã tự làm phần nào thì để tắt phần đó.
4. Điền hồ sơ doanh nghiệp. Có nhân viên thì thêm người vào đúng phòng để ONE tự giao Việc; làm một mình thì bật **AI làm thay** cho từng phòng. Trang Bắt đầu báo số Việc chưa ai nhận theo phòng và nói phòng nào cần bật AI, phòng nào đã bật và đang chờ, phòng nào cần người.

Khách chỉ bán trên Shopee / TikTok Shop vẫn tải file đơn của sàn ở **Nguồn dữ liệu**.

## Thêm nhân viên (ONE-081, ADR-0007 D7)

Nhân viên đăng nhập web ONE với vai trò `operator` và làm việc ở trang **Việc của tôi**.

**Trên web (ONE-106, chỉ chủ/owner):** trang **Nhân viên** → khung "Thêm nhân viên": họ tên, email đăng nhập, phòng, vai trò (Nhân viên hoặc Quản lý; không tạo được Chủ), mật khẩu ban đầu nhập hai lần (≥ 12 ký tự). Gửi email + mật khẩu cho nhân viên qua kênh riêng. Ở bảng cùng trang: **Khóa / Mở khóa** (khóa = đăng xuất ngay, Việc đang mở của người đó trở về "chưa có người") và **Đặt mật khẩu mới** (đăng xuất mọi phiên cũ). Mục "Việc chưa có người phụ trách" có nút **Giao tự động theo phòng** (quản lý trở lên).

**Trên máy chủ (cách cũ, vẫn dùng được):** mật khẩu gõ ẩn hai lần, không nằm trên dòng lệnh:

```
docker compose run --rm -e BOOTSTRAP_DATABASE_URL api python -m staff_cli add --org-slug thanh-duc --email nv@doanhnghiep.vn --name "Ten nhan vien" --department service
```

- `--role` mặc định `operator` (có thể `admin`); `--department` là một khóa phòng (`sales`, `operations`, `service`, `finance`…), sửa sau ở trang **Nhân viên**.
- Email đã có bị từ chối, không ghi gì (cả trên web).
- Hiện web chỉ mở trong mạng cửa hàng hoặc qua đường hầm SSH; mở cho nhân viên đi ngoài là quyết định bảo mật riêng (ADR-0007 điểm 8).

## Sau khi mở

- Thêm nhân viên, thêm agent, đổi chính sách: làm trên web với quyền owner/admin.
- Kết nối dữ liệu của doanh nghiệp: máy chủ cần bật bộ đồng bộ một lần (mục dưới). Sau đó owner vào trang **Nguồn dữ liệu** trên web: tạo nguồn Excel/CSV (khai tên cột) rồi tải file lên, hoặc nguồn Google Sheets (cần bật tài khoản dịch vụ, mục cuối), xem kết quả đồng bộ.
- Lệnh không sửa hay ghép vào tổ chức/tài khoản có sẵn. Muốn một người làm chủ nhiều tổ chức: chưa hỗ trợ trong lệnh này, làm ticket riêng.

## Role đăng nhập riêng `one_auth` (một lần cho mỗi máy chủ, ONE-108)

Từ ONE-108, chỉ route đăng nhập đọc được băm mật khẩu và cấp phiên, qua role DB riêng `one_auth` (chuỗi `AUTH_DATABASE_URL`). Role ứng dụng `one_app` không còn ghi được bảng `sessions`. Thiếu `AUTH_DATABASE_URL` thì đăng nhập trả 503; đã có chuỗi mà role chưa tạo thì đăng nhập lỗi (500) cho tới bước `provision_auth`. Phiên đang có vẫn dùng được suốt quá trình; sau `provision_auth` không cần khởi động lại API.

DB tạo mới: `infra/init-roles.sh` tự tạo role khi `.env` có `ONE_AUTH_PASSWORD`. Máy đang chạy (DB có từ trước), làm một lần:

1. Thêm vào `.env` (mật khẩu ngẫu nhiên, không gửi qua chat):
   ```
   PW=$(openssl rand -hex 24); printf 'ONE_AUTH_PASSWORD=%s\nAUTH_DATABASE_URL=postgresql+psycopg://one_auth:%s@db:5432/one_local\n' "$PW" "$PW" >> .env; unset PW
   ```
2. Cập nhật mã, chạy migration, tạo role (mật khẩu `one_bootstrap` là `POSTGRES_PASSWORD`):
   ```
   git pull && docker compose up -d --build --wait
   read -rsp "Mat khau one_bootstrap: " PGPW; echo; export BOOTSTRAP_DATABASE_URL="postgresql+psycopg://one_bootstrap:${PGPW}@db:5432/one_local"; unset PGPW
   docker compose run --rm -e BOOTSTRAP_DATABASE_URL -e ONE_AUTH_PASSWORD="$(grep '^ONE_AUTH_PASSWORD=' .env | cut -d= -f2-)" api python -m provision_auth
   unset BOOTSTRAP_DATABASE_URL
   docker compose up -d --wait
   ```
3. Đăng nhập lại trên web để kiểm tra.

## Quản trị viên nền tảng (ONE-168, ADR-0008)

Tài khoản quản trị **nhà cung cấp ONE** (không thuộc tổ chức nào, không đăng nhập web của khách). Trang quản trị là service `admin` (ONE-169), chỉ mở ở cổng 127.0.0.1:8100 của máy chủ, vào bằng đường hầm SSH; web khách và Cloudflare Tunnel không tới được nó. Trang có: đăng nhập (mật khẩu + mã 6 số, mỗi mã dùng một lần), danh sách tổ chức, tạo tổ chức mới (thay `python -m onboard`, mật khẩu chủ do hệ thống tạo, hiện một lần), đổi tên, tạm ngưng/mở lại (gõ lại mã tổ chức), đặt lại mật khẩu chủ (gõ lại mã tổ chức + mã 6 số mới; mật khẩu mới hiện một lần, chủ bị đăng xuất mọi nơi). Làm một lần trên máy chủ:

1. Thêm mật khẩu role `one_platform` và khóa mã hóa TOTP vào `.env` (không gửi qua chat). Dòng `sed` xóa các dòng để trống chép từ `.env.example`, để các lệnh `grep` sau chỉ đọc một giá trị:
   ```
   sed -i '/^ONE_PLATFORM_PASSWORD=$/d;/^ONE_PLATFORM_TOTP_KEY=$/d;/^ADMIN_DATABASE_URL=$/d' .env
   printf 'ONE_PLATFORM_PASSWORD=%s\n' "$(openssl rand -hex 24)" >> .env
   docker compose run --rm api python -m platform_admin keygen >> .env
   ```
2. Tạo role (sau `git pull && docker compose up -d --build --wait`). Lệnh tự đọc `POSTGRES_PASSWORD` trong `.env` và mã hóa ký tự đặc biệt (gõ tay dễ sai):
   ```
   export BOOTSTRAP_DATABASE_URL="postgresql+psycopg://one_bootstrap:$(grep '^POSTGRES_PASSWORD=' .env | cut -d= -f2- | python3 -c 'import sys,urllib.parse;print(urllib.parse.quote(sys.stdin.read().strip(), safe=""))')@db:5432/one_local"
   docker compose run --rm -e BOOTSTRAP_DATABASE_URL -e ONE_PLATFORM_PASSWORD="$(grep '^ONE_PLATFORM_PASSWORD=' .env | cut -d= -f2-)" api python -m provision_platform
   ```
3. Tạo quản trị viên (hỏi mật khẩu ≥ 14 ký tự hai lần, gõ ẩn), rồi quét link `otpauth://` in ra bằng Google Authenticator/Authy. Link chỉ hiện **một lần**:
   ```
   docker compose run --rm -e BOOTSTRAP_DATABASE_URL -e ONE_PLATFORM_TOTP_KEY="$(grep '^ONE_PLATFORM_TOTP_KEY=' .env | cut -d= -f2-)" api python -m platform_admin add --email ban@example.com --name "Ten"
   unset BOOTSTRAP_DATABASE_URL
   ```
   Khóa quản trị viên: `python -m platform_admin suspend --email ...` (cùng cách chạy, đăng xuất mọi phiên).
   Mất điện thoại / mất mã 6 số: `python -m platform_admin reset-totp --email ...` (cùng cách chạy như `add`, cần `ONE_PLATFORM_TOTP_KEY`): in link `otpauth://` mới một lần, mã cũ hết hiệu lực, mọi phiên đăng xuất.
4. Bật trang quản trị: thêm chuỗi kết nối của role `one_platform` vào `.env`, rồi khởi động lại service `admin`:
   ```
   printf 'ADMIN_DATABASE_URL=postgresql+psycopg://one_platform:%s@db:5432/one_local\n' "$(grep '^ONE_PLATFORM_PASSWORD=' .env | cut -d= -f2-)" >> .env
   docker compose up -d --wait admin
   ```
   Mở `.env`, xóa dòng `ADMIN_DATABASE_URL=` để trống cũ (giữ dòng vừa thêm).
5. Vào trang từ máy tính của anh: mở đường hầm SSH (để cửa sổ này mở), rồi vào http://localhost:8100 bằng trình duyệt:
   ```
   ssh -N -L 8100:127.0.0.1:8100 <user>@<máy chủ>
   ```
   Đừng trỏ hostname nào của Cloudflare Tunnel tới `admin`. Nếu đổi cổng phía máy anh (ví dụ `-L 9100:127.0.0.1:8100`), thêm `ADMIN_ALLOWED_HOSTS=localhost:9100` vào `.env` (trang từ chối tên máy lạ để chống DNS rebinding).
6. Sao lưu mã hóa từng tổ chức (ONE-176). Cặp khóa tạo trên **máy tính của anh**, không tạo trên máy chủ: máy chủ chỉ giữ khóa công khai nên không ai lấy được máy chủ mà mở được bản sao lưu. Trên Windows (cần Python 3), trong PowerShell:
   ```
   py -m pip install pynacl
   Invoke-WebRequest https://raw.githubusercontent.com/tinhocthanhduc-dotcom/one_ai_company/main/apps/api/backup.py -OutFile backup.py
   py backup.py keygen khoa-sao-luu-one.txt
   ```
   Lệnh in dòng `ONE_BACKUP_PUBLIC_KEY=...`: chỉ dán dòng đó vào `.env` trên máy chủ (xóa dòng `ONE_BACKUP_PUBLIC_KEY=` để trống cũ), rồi `docker compose up -d --wait admin`. File `khoa-sao-luu-one.txt` (khóa riêng) giữ trên máy anh + một bản USB; mất file này là không mở được mọi bản sao lưu cũ.
   Trang tổ chức có nút **Sao lưu ngay**: file `.onebk` lưu trong volume `admin_backups` (giữ 10 bản gần nhất mỗi tổ chức), tải về bằng link trên trang. Mở trên máy anh:
   ```
   py backup.py open khoa-sao-luu-one.txt ten-file.onebk ten-file.jsonl
   ```
   File không có mật khẩu, phiên đăng nhập, người nhận đơn sàn đã niêm phong.
   **Làm sạch dữ liệu** (ONE-177): trang tổ chức, gõ lại mã tổ chức + mã 6 số mới. Hệ thống sao lưu trước rồi xóa dữ liệu kinh doanh (đơn, khách, Việc, báo giá, tin gửi đi, số liệu đồng bộ…); giữ tổ chức, tài khoản, agent, chính sách, ngân sách, nguồn dữ liệu, lịch sử việc của agent, nhật ký. Cần `ONE_BACKUP_PUBLIC_KEY`. Tối đa 2 lần/24 giờ; tổ chức có sổ cái tiền của ONE không làm sạch được.
   **Xóa / khôi phục / xóa hẳn** (ONE-178): nút "Sao lưu rồi xóa" (gõ lại mã + mã 6 số) tạm ngưng và đánh dấu xóa, đăng xuất mọi người, dữ liệu còn nguyên; "Khôi phục" bỏ đánh dấu (tổ chức vẫn tạm ngưng tới khi bấm Mở lại). "Xóa hẳn" chỉ hiện sau 30 ngày: xóa vĩnh viễn dữ liệu, nhật ký, tài khoản chỉ thuộc tổ chức đó và cả các bản sao lưu trên máy chủ, nên tải bản cần giữ về trước.
   **Khôi phục từ file sao lưu** (ONE-233): trên máy tính giữ khóa chạy lệnh dưới, chép mã in ra, rồi vào trang quản trị › *Khôi phục từ file sao lưu*, chọn file và dán mã. Chỉ dùng file tự tải về từ trang quản trị.
   ```
   py backup.py unlock khoa-sao-luu-one.txt ten-file.onebk
   ```
   Tổ chức mới đang tạm ngưng: đặt lại mật khẩu chủ, bấm Mở lại, rồi chủ nhập lại khóa nguồn dữ liệu, kênh gửi, app, danh sách đồng ý nhận tin và bật lại từng quy trình ở trang Bắt đầu.
   **Thư báo thao tác phá hủy** (ONE-234): đặt `ONE_FOUNDER_EMAIL` và `SMTP_*` trong `.env`, rồi `docker compose up -d worker`.
   **Gói** (ONE-232): chọn khi tạo tổ chức hoặc ở trang tổ chức. Để *Không giới hạn* thì không chặn gì. Gói tính tiền trong Sổ cái ONE đổi riêng.

## Bật bộ đồng bộ dữ liệu (một lần cho mỗi máy chủ, ONE-034)

Service `sync` đọc dữ liệu từ nguồn của khách và ghi vào bảng chung. Nó dùng role DB riêng `one_sync` và giữ khóa riêng để mở bí mật kết nối. Khóa riêng chỉ nằm trong `.env`, không gửi qua chat.

1. Sinh cặp khóa (file chỉ người chạy đọc được), chép vào `.env`, rồi hủy file:
   ```
   mkdir -m 700 one-keys && docker compose run --rm --user "$(id -u)" -v "$PWD/one-keys":/out api python -m secret_box keygen /out/keys.txt && cat one-keys/keys.txt >> .env && shred -u one-keys/keys.txt && rmdir one-keys
   ```
   Mở `.env`, xóa dòng `ONE_SECRETS_PUBLIC_KEY=` và `ONE_SECRETS_PRIVATE_KEY=` để trống cũ (giữ dòng có giá trị vừa thêm).
2. Trong `.env`, đặt `ONE_SYNC_PASSWORD` một mật khẩu mới (≥ 12 ký tự, chỉ chữ và số cho dễ) và sửa `SYNC_DATABASE_URL` dùng đúng mật khẩu đó.
3. DB đã có sẵn: tạo role `one_sync` (dùng chuỗi quản trị như bước 2 phần mở khách hàng):
   ```
   read -rsp "Mat khau one_bootstrap: " PGPW; echo; export BOOTSTRAP_DATABASE_URL="postgresql+psycopg://one_bootstrap:${PGPW}@db:5432/one_local"; unset PGPW
   docker compose run --rm -e BOOTSTRAP_DATABASE_URL -e ONE_SYNC_PASSWORD="$(grep '^ONE_SYNC_PASSWORD=' .env | cut -d= -f2-)" api python -m provision_sync
   unset BOOTSTRAP_DATABASE_URL
   ```
   DB mới tạo lần đầu: `infra/init-roles.sh` tự tạo role khi `.env` có `ONE_SYNC_PASSWORD`, bỏ qua bước này.
4. Khởi động lại để api nhận khóa công khai và sync nhận khóa riêng:
   ```
   docker compose up -d --wait && docker compose logs --tail 20 sync
   ```

## Bật kết nối Google Sheets (một lần cho mỗi máy chủ, ONE-035)

ONE đọc bảng tính của khách bằng một tài khoản dịch vụ Google chỉ có quyền xem. Khách chia sẻ bảng tính cho email của tài khoản này và đặt mã xác minh trong sheet `ONE_VERIFY`. Không tốn phí Google cho mức dùng thông thường.

1. Vào Google Cloud Console bằng tài khoản Google của công ty: tạo project (ví dụ `one-sheets`), vào **APIs & Services → Library**, bật **Google Sheets API**.
2. Vào **IAM & Admin → Service accounts → Create service account** (ví dụ `one-reader`), **không** cấp vai trò nào. Mở tài khoản vừa tạo → **Keys → Add key → Create new key → JSON**, tải file về. File này là bí mật: không gửi qua chat, email, không đưa vào Git.
3. Chép file lên máy chủ vào thư mục dự án với tên `sa.json` (ví dụ bằng `scp`), rồi chạy (ghi khóa vào `.env`, xóa file):
   ```
   printf 'ONE_GOOGLE_SA_KEY_B64=%s\nONE_GOOGLE_SA_EMAIL=%s\n' "$(base64 -w0 sa.json)" "$(python3 -c 'import json;print(json.load(open("sa.json"))["client_email"])')" >> .env && shred -u sa.json
   ```
   Mở `.env`, xóa hai dòng `ONE_GOOGLE_SA_KEY_B64=` và `ONE_GOOGLE_SA_EMAIL=` để trống cũ (nếu có).
4. Khởi động lại và kiểm tra service sync nhận khóa:
   ```
   docker compose up -d --wait && docker compose logs --tail 20 sync | grep "google sheets"
   ```
   Dòng log phải là `google sheets: enabled for ...@....iam.gserviceaccount.com`.


## Bật đăng WordPress (ONE-046, một lần cho mỗi máy chủ)

Chỉ bài chủ (owner) đã duyệt mới được đăng. Mặc định tắt.

1. Sinh cặp khóa **kênh gửi** (khác cặp khóa của sync), chép vào `.env`, hủy file:
   ```
   mkdir -m 700 one-keys && docker compose run --rm --user "$(id -u)" -v "$PWD/one-keys":/out api python -m secret_box keygen-channel /out/keys.txt && cat one-keys/keys.txt >> .env && shred -u one-keys/keys.txt && rmdir one-keys
   ```
   Mở `.env`, xóa dòng `ONE_CHANNEL_PUBLIC_KEY=` và `ONE_CHANNEL_PRIVATE_KEY=` để trống cũ; đặt `OUTBOUND_WORDPRESS_ENABLED=1`.
2. Khởi động lại: `docker compose up -d --wait`. compose chỉ đưa khóa công khai vào api, khóa bí mật vào worker.
3. Trong WordPress của khách: tạo user riêng vai trò **Author** (hoặc Editor), **không** Administrator; đăng nhập user đó → Hồ sơ → Application Passwords → tạo mật khẩu tên "Office AI ONE".
4. Trên web ONE, owner vào **Kênh đăng**, nhập địa chỉ site (https, không bị chuyển hướng), user và mật khẩu ứng dụng.
5. Thử: mở một báo cáo Marketing → Chuẩn bị đăng (hẹn giờ ≥ 10 phút) → owner duyệt ở Chờ duyệt → xem trang Gửi đi và trang Bài viết trên WordPress (bài ở mục Đã lên lịch). Gỡ bằng nút Gỡ bài (bài về nháp).

## Bật đăng Facebook Page (ONE-049)

Dùng chung cặp khóa kênh của WordPress (mục trên). Mặc định tắt.

1. Máy chủ: trong `.env` đặt `OUTBOUND_FACEBOOK_ENABLED=1` (cần sẵn `ONE_CHANNEL_PUBLIC_KEY`/`ONE_CHANNEL_PRIVATE_KEY`), rồi `docker compose up -d --wait`.
2. Mỗi khách, bằng tài khoản quản trị Page: developers.facebook.com → Tạo ứng dụng (Doanh nghiệp) riêng, để chế độ phát triển (không cần Meta duyệt). Graph API Explorer → chọn app → quyền `pages_show_list`, `pages_manage_posts`, `pages_read_engagement` → lấy token người dùng → đổi sang token dài hạn (Access Token Debugger → Extend) → gọi `me/accounts` lấy **Page access token** (token Page từ token dài hạn không hết hạn).
3. Web ONE, owner → Kênh đăng → Facebook Page: dán Page ID + Page access token.
4. Thử: báo cáo Marketing → Chuẩn bị đăng Facebook (hẹn ≥ 20 phút) → owner duyệt → kiểm mục Bài đã lên lịch trên Page. Xóa bài bằng nút trên trang Gửi đi (cần duyệt). Token bị thu hồi/đổi mật khẩu Facebook → lỗi `auth_failed`, nhập lại token.

## Bật Google Search Console (ONE-047, một lần cho mỗi máy chủ)

Dùng chung tài khoản dịch vụ của Google Sheets (mục trên). Chỉ đọc, không tốn phí.

1. Google Cloud Console, cùng project: **APIs & Services → Library** → bật **Google Search Console API**. Không cần khóa mới.
2. Khởi động lại sync: `docker compose up -d --wait && docker compose logs --tail 20 sync | grep "search console"` → `search console: enabled`.
3. Với mỗi khách: Search Console → Cài đặt → Người dùng và quyền → thêm email tài khoản dịch vụ, quyền **Hạn chế**. Trên web ONE, owner vào Nguồn dữ liệu → Thêm nguồn Google Search Console → dán property đúng như trong Search Console.
4. Đặt mã xác minh lên website: file `one-verify.txt` ở gốc (chứa đúng mã) hoặc thẻ `<meta name="one-verify" content="MÃ">` trong head trang chủ (WordPress: plugin chèn header). Bấm Đồng bộ ngay; đặt lịch 1440 phút (1 lần/ngày).

## Bật nguồn KiotViet (ONE-048, cho từng khách)

Không cần biến môi trường mới: dùng cặp khóa bí mật nguồn của bộ đồng bộ (mục "Bật bộ đồng bộ dữ liệu"). ONE chỉ **đọc**.

1. **Cảnh báo:** khóa API KiotViet có toàn quyền (tạo đơn, sửa giá). Trong KiotViet: Thiết lập cửa hàng → Thiết lập kết nối API → tạo kết nối **riêng tên ONE**; khi ngừng dùng ONE thì xóa kết nối này.
2. Trên web ONE, owner vào Nguồn dữ liệu → Thêm nguồn KiotViet → nhập tên gian hàng (phần đầu `xxx.kiotviet.vn`), Client ID, Mã bảo mật. Tạo Sản phẩm, Khách hàng trước, rồi Tồn kho, Hóa đơn, Công nợ. Bấm Đồng bộ ngay; lịch mặc định 60 phút là đủ (KiotViet cho 5.000 lượt đọc/giờ).
3. Lỗi `provider_auth_failed` = sai Client ID/Mã bảo mật hoặc kết nối đã bị xóa; tạo kết nối mới trong KiotViet, xóa nguồn trên ONE rồi tạo lại (dữ liệu của nguồn cũ tự xóa sau 30 ngày).

## Bật nguồn Sapo (ONE-048, cho từng khách)

Không cần biến môi trường mới (dùng cặp khóa bí mật nguồn của bộ đồng bộ). ONE chỉ **đọc**.

1. Trong quản trị Sapo: Ứng dụng → Ứng dụng riêng → tạo ứng dụng tên **ONE**, quyền **Chỉ đọc** cho Sản phẩm, Đơn hàng, Khách hàng; mọi quyền khác **Không cho phép**. Lưu API Key và Mật khẩu.
2. Trên web ONE, owner vào Nguồn dữ liệu → Thêm nguồn Sapo → tên cửa hàng (phần đầu `xxx.mysapo.net`), API Key, Mật khẩu. Tạo Sản phẩm, Khách hàng trước, rồi Tồn kho, Đơn hàng. Bấm Đồng bộ ngay.
3. `provider_auth_failed` = sai khóa hoặc ứng dụng đã xóa; `no_access` = thiếu quyền Chỉ đọc cho loại dữ liệu đó. Ngừng dùng ONE thì xóa ứng dụng riêng trong Sapo.

## Bật nguồn PostgreSQL chỉ đọc (ONE-067, khách có hệ thống riêng)

Cho doanh nghiệp tự có phần mềm lưu dữ liệu trong PostgreSQL. ONE chỉ **đọc** các view cố định `one_export.<loại>` bằng một tài khoản chỉ được SELECT, trong giao dịch chỉ đọc, tối đa 30 giây mỗi truy vấn. Owner không nhập được câu SQL nào.

1. **Phía khách (người quản trị database của khách làm):** tạo schema `one_export` với các view `products`, `customers`, `orders`, `order_lines`, `inventory`, `receivables` (chỉ cần loại nào có), tên cột theo trường chuẩn của ONE (bảng ở DATA-CONTRACT §62). Tạo tài khoản đọc: `CREATE ROLE one_reader LOGIN PASSWORD '...'`, chỉ `GRANT USAGE ON SCHEMA one_export` và `GRANT SELECT ON ALL TABLES IN SCHEMA one_export`. ONE từ chối tài khoản quản trị, tài khoản có quyền ghi hoặc sở hữu bảng, có quyền CREATE trên schema, dùng được sequence, hoặc thuộc các role đọc/ghi file máy chủ (`pg_read_server_files`, `pg_write_server_files`, `pg_execute_server_program`, `pg_signal_backend`...). PostgreSQL cũ hơn 15 cho mọi người CREATE trên schema `public`: chạy `REVOKE CREATE ON SCHEMA public FROM PUBLIC` trước.
2. **Người vận hành máy chủ ONE** cho phép địa chỉ database trong `.env`: `ONE_PG_SOURCE_HOSTS=<host>:<cổng>` (nhiều địa chỉ cách nhau dấu phẩy). Không có trong danh sách thì nguồn báo `host_not_allowed`. Mã hóa: mặc định **bắt buộc TLS**, chỉ trừ database nằm trên mạng Docker mà `sync` nối trực tiếp (bước 3). Database ở máy khác hoặc qua Internet: bật TLS trên database đó và nên đặt `ONE_PG_SOURCE_SSLMODE=verify-full`. Tên dịch vụ của ONE (`db`, `api`...), địa chỉ loopback và địa chỉ database của chính ONE luôn bị chặn.
3. Database chạy trong **một dự án Docker khác trên cùng máy chủ** (không mở cổng): cho riêng dịch vụ `sync` vào mạng Docker của dự án đó. Tìm tên mạng và tên container database:
   ```
   docker network ls && docker ps --format '{{.Names}}\t{{.Networks}}' | grep -i db
   ```
   Thêm vào `.env` của ONE (thay tên thật), rồi khởi động lại:
   ```
   COMPOSE_FILE=compose.yaml:infra/pg-source.compose.yaml
   ONE_PG_SOURCE_NETWORK=<ten-mang>
   ONE_PG_SOURCE_HOSTS=<ten-container-db>:5432
   ```
   ```
   docker compose up -d --wait
   ```
   File `infra/pg-source.compose.yaml` chỉ nối `sync` vào mạng đó (api, worker, web, db của ONE không vào) và cho `sync` gọi database của ONE bằng tên riêng `one-db`, vì dự án kia cũng có thể có dịch vụ tên `db`.
4. Owner vào **Nguồn dữ liệu → Thêm nguồn PostgreSQL chỉ đọc**: host, cổng, tên database, tài khoản đọc, mật khẩu (mã hóa, chỉ `sync` mở được). Tạo Sản phẩm, Khách hàng trước, rồi Đơn bán, Dòng đơn bán, Tồn kho, Công nợ; bấm Đồng bộ ngay.
5. Lỗi thường gặp: `provider_auth_failed` sai tài khoản/mật khẩu; `no_view` thiếu view; `role_can_write`/`role_too_powerful` tài khoản quá quyền; `provider_unavailable` không nối được (sai mạng, sai tên container).

## Lịch nội dung tháng và đo kết quả (ONE-050)

1. Trang **Lịch nội dung** → chọn tháng → nhập số bài website và Facebook mỗi tuần → Lập lịch. Hệ thống tự chia ngày, lấy chủ đề từ từ khóa Google (nếu đã nối Search Console) và sản phẩm bán chạy. Sửa ngày/chủ đề hoặc bỏ qua từng mục.
2. Giao task Marketing, mở báo cáo → khi soạn bài WordPress/Facebook chọn **Mục lịch nội dung**. Bài Facebook có thể thêm link tới website của mình, hệ thống gắn mã chiến dịch (UTM).
3. Đơn có mã: dặn nhân viên ghi mã `ONE-…` vào ghi chú hóa đơn KiotViet/Sapo (hoặc cột ghi chú trong file Excel/Sheets, chọn cột đó ở ô "Ghi chú" khi tạo nguồn). Chỉ mã được lưu, ghi chú không lưu.
4. Tương tác Facebook: Nguồn dữ liệu → Thêm nguồn Facebook Page (Page ID + token Page có quyền `pages_read_engagement`, `read_insights`), lịch 1 lần/ngày.
5. Sau 7/30 ngày xem cột Kết quả bài và Đơn có mã trên trang Lịch nội dung.

## Bật ghi nhận tiền về qua SePay/Casso (ONE-051, chỉ tổ chức ONE)

Chỉ đọc biến động **tiền vào** tài khoản ngân hàng của ONE; ONE không chuyển tiền. Cần gói SePay hoặc Casso (Founder duyệt khoản chi riêng) và `ONE_HOUSE_ORG_ID` đã đặt. Mặc định tắt.

1. Địa chỉ webhook công khai (https) chỉ trỏ đường `/webhooks/bank/` tới `api:8000`, ví dụ Cloudflare Tunnel với quy tắc path `^/webhooks/bank/`; **không** mở cả API hay web ra Internet.
2. SePay: Webhooks → Thêm webhook → URL `https://<tên miền>/webhooks/bank/sepay`, sự kiện **Tiền vào**, xác thực **HMAC-SHA256**, lưu Secret Key. Cài đặt công ty → API Keys → tạo khóa API.
   Casso: Webhook V2 → URL `https://<tên miền>/webhooks/bank/casso`, lưu **Key bảo mật**; tạo API key.
3. `.env`: `BANKFEED_SEPAY_ENABLED=1` (hoặc `BANKFEED_CASSO_ENABLED=1`), `BANKFEED_ACCOUNT_NUMBER=<số tài khoản nhận>`, `BANKFEED_SEPAY_WEBHOOK_SECRET=…`, `BANKFEED_SEPAY_API_TOKEN=…` → `docker compose up -d --wait`.
4. Hóa đơn ONE ghi rõ cho khách: nội dung chuyển khoản là **số hóa đơn** (VD `ONE-2026-0001`, viết liền `ONE20260001` cũng được) và chuyển **đúng số tiền còn nợ**. Khớp → tự ghi thu; không khớp → trang Sổ cái, mục Tiền về tài khoản, bấm Gán vào hóa đơn hoặc Bỏ qua (ghi lý do).
5. Thử: SePay có "Giả lập giao dịch"/chế độ Test; xem trạng thái từ "Chờ xác nhận" sang "Tự ghi thu" sau vài giây (worker xác nhận lại với SePay).

## Tự cập nhật bản mới (ONE-237, một lần cho mỗi máy chủ)

Cài và lệnh tay: [docs/automation/AUTO-UPDATE.md](automation/AUTO-UPDATE.md).

## Sao lưu và kiểm vận hành ban đêm (ONE-059, một lần cho mỗi máy chủ)

Cài một lần: `cd ~/ONE_AI_COMPANY && sudo sh infra/ops/install.sh` (chạy lại sau `git pull` có đổi `infra/ops/`). Sao lưu 02:30, khôi phục thử + kiểm 03:15, kết quả `/var/lib/one-ops/latest.json`. Chi tiết và cách khôi phục thật: [docs/automation/OPS-NIGHTLY.md](automation/OPS-NIGHTLY.md).

## Khách chỉ bán trên sàn Shopee / TikTok Shop (ONE-166)

Khách không có phần mềm bán hàng, dữ liệu là file xuất đơn của sàn.

1. Mở khách với `--sales-model marketplace` (hoặc người chủ chọn **Cách bán hàng: Chỉ bán trên sàn** ở trang Hồ sơ). Menu ẩn những trang cần app bán hàng, số điện thoại khách, công nợ hay gọi cho khách: Hiệu quả ONE, Khách hỏi, Báo giá, Hợp đồng, Khách cũ mua lại, Duyệt khách mới, Chăm sóc khách, Đánh giá & giới thiệu, Tin gửi đi, Tìm khách quanh đây, Sổ đồng ý, Giao việc cho app, App kết nối. Chỉ ẩn trên menu; API vẫn kiểm quyền như cũ.
2. Người chủ vào **Nguồn dữ liệu → Đơn hàng Shopee / TikTok Shop**, chọn file xuất đơn (Excel hoặc CSV, tối đa 5 MB) và bấm **Tải lên và đồng bộ**. Lần đầu ONE tự tạo nguồn, các lần sau dùng lại. Không phải khai báo cột: ONE nhận tên cột tiếng Việt và tiếng Anh của Seller Center.
   - Shopee: Kênh Người Bán → Đơn hàng → Tất cả → chọn khoảng ngày → Xuất.
   - TikTok Shop: Seller Center → Đơn hàng → Quản lý đơn hàng → Xuất đơn hàng (Excel hoặc CSV).
3. Một file thành đơn hàng (kèm dòng hàng), sản phẩm theo SKU và khách theo **mã băm tên tài khoản người mua** (cần `ONE_CONTACT_HASH_KEY`, mục "Bật sổ đồng ý nhận tin"; thiếu khóa thì đơn vẫn vào nhưng không đếm được khách mua lại). Tên, số điện thoại, địa chỉ người nhận chỉ lưu dạng niêm phong (bước 5). Đơn của file cũ vẫn giữ khi tải file tháng sau. Trạng thái sàn được quy về: hoàn thành, đã hủy, trả hàng (không tính doanh thu), đang xử lý.
4. File sai mẫu (thiếu cột Mã đơn hàng, Ngày đặt hàng hoặc Số lượng) báo lỗi rõ ở trang Nguồn dữ liệu, không ghi gì.
5. **Người nhận (ONE-167, một lần cho mỗi máy chủ).** Tên, SĐT, địa chỉ người nhận như file xuất được niêm phong khi đồng bộ; chỉ owner xem từng đơn ở **Đơn hàng → Xem** (mỗi lần xem được ghi lại, tối đa 100 đơn/24 giờ) và xóa được (đã xóa thì tải lại file không hiện lại). Tạo cặp khóa riêng rồi thêm vào `.env`:
   ```
   mkdir -m 700 one-keys && docker compose run --rm --user "$(id -u)" -v "$PWD/one-keys":/out api python -m secret_box keygen-recipient /out/keys.txt && cat one-keys/keys.txt >> .env && shred -u one-keys/keys.txt && rmdir one-keys && docker compose up -d --wait
   ```
   Sao lưu `ONE_RECIPIENT_PRIVATE_KEY` riêng, ngoài bản sao lưu DB; mất khóa là không mở được người nhận đã lưu. Không có khóa thì ONE bỏ qua người nhận (đơn vẫn vào). Không gửi thông tin này cho AI; nhắn khách ngoài sàn có thể trái chính sách của Shopee / TikTok Shop.

## Bật sổ đồng ý nhận tin (ONE-052)

Cần cặp khóa kênh (mục "Bật đăng WordPress", bước 1) để mã hóa địa chỉ. Chưa gửi gì.

1. `.env`: thêm khóa băm (giữ cố định, **không đổi sau khi đã dùng**: khóa này dùng chung cho sổ đồng ý và việc ghép khách hỏi với đơn đầu (ONE-099); đổi khóa là mất cả hai. Sao lưu khóa riêng, ngoài bản sao lưu DB):
   ```
   echo "ONE_CONTACT_HASH_KEY=$(openssl rand -base64 48 | tr -d '\n')" >> .env && docker compose up -d --wait
   ```
2. Web ONE → **Sổ đồng ý** (admin/owner): ghi từng khách đã đồng ý hoặc dán danh sách cùng một cách đồng ý, luôn ghi bằng chứng (số phiếu, ngày, người ghi nhận). Không nhập danh sách mua hay thu thập không có đồng ý.
3. Khách gọi báo không muốn nhận → bấm **Rút đồng ý**. Khách yêu cầu xóa dữ liệu → owner bấm **Xóa dữ liệu** (gõ XOA).
4. Liên kết hủy nhận nằm ở `/unsubscribe/...` của API; khi bật gửi email hàng loạt (ONE-053) cần mở đường này ra Internet cùng cách với webhook tiền về (Cloudflare Tunnel chỉ cho path `^/unsubscribe/` và `^/webhooks/bank/`, kèm quy tắc giới hạn số lần gọi của Cloudflare).

## Bật email hàng loạt qua Brevo (ONE-053)

Mặc định TẮT. Chỉ bật khi đã có: sổ đồng ý (mục trên), Founder đã đánh giá chuyển dữ liệu cá nhân ra nước ngoài (Brevo đặt máy chủ ở EU, Luật 91/2025) và đã mua gói Brevo phù hợp (khoản chi cần Founder duyệt).

1. Brevo: tạo tài khoản của khách, xác minh tên miền gửi (SPF, DKIM, DMARC) và địa chỉ người gửi; SMTP & API → tạo khóa API riêng cho ONE.
2. Mở đường hủy nhận ra Internet: Cloudflare Tunnel tới api chỉ cho path `^/unsubscribe/` (và `^/webhooks/bank/` nếu dùng), thêm quy tắc giới hạn số lần gọi của Cloudflare.
3. `.env` trên Z2 (thay tên miền thật), rồi khởi động lại:
   ```
   cat >> .env <<'EOF2'
   OUTBOUND_BREVO_ENABLED=1
   OUTBOUND_BREVO_DAILY_LIMIT=200
   ONE_PUBLIC_BASE_URL=https://one.ten-mien-cua-ban.vn
   EOF2
   docker compose up -d --wait
   ```
4. Web ONE → **Kênh đăng** → Email hàng loạt (Brevo) (owner): nhập email/tên người gửi, điện thoại, địa chỉ, website, khóa API.
5. Trong báo cáo Marketing → **Chuẩn bị email hàng loạt** → owner xem danh sách (đã che) + nội dung ở **Chờ duyệt** → Duyệt. Kết quả từng người: trang **Gửi đi**.

## Chăm sóc khách hàng – agent Customer Care (ONE-054)

1. Trang **Agent** (owner): tạo agent **Customer Care (CSKH)**, đặt ngân sách tháng cho agent.
2. Trang **CSKH** (admin/owner): ghi tin khách từ Zalo, Facebook, email, điện thoại… (email/SĐT trong tin tự che). Owner thêm **câu trả lời mẫu** (giờ mở cửa, địa chỉ, đổi trả, bảo hành…): agent chỉ được trích nguyên văn các câu này, không tự nêu giá hay chính sách.
3. Cho agent đọc nội dung tin (nội dung tin sẽ gửi cho nhà cung cấp model): owner tạo policy mới có `"model_allowed_r_fields": ["support_message"]`. Không bật thì agent chỉ tính số liệu.
4. Giao task cho agent hoặc đặt lịch (ví dụ hằng ngày 8:00). Báo cáo có bản nháp trả lời từng tin; trả lời qua email → **Tạo yêu cầu gửi** (chủ duyệt), kênh khác → nhân viên tự gửi rồi bấm **Đã trả lời** ở trang CSKH.

### Khách tiềm năng của chính ONE (ONE-057)

Chỉ ở tổ chức ONE. Trang **Khách tiềm năng ONE** theo dõi phễu (mới → đã liên hệ → phù hợp → đề xuất → chốt/không thành). Form công khai ở `/public/one/contact` của API. Trước khi mở ra Internet:

1. Đặt trong `.env`: `ONE_PRIVACY_CONTACT` (email nhận yêu cầu xem/sửa/xóa dữ liệu) và `ONE_LEAD_RETENTION_MONTHS` (số tháng lưu, ví dụ 24). Thiếu một trong hai thì form trả 404. Nên nhờ tư vấn pháp lý đọc lại thông báo hiện trên trang.
2. Thêm đường `/public/one/` vào Cloudflare Tunnel (như `/webhooks/bank/`) và đặt `ONE_TRUSTED_PROXIES=web,<tên container hoặc IP của cloudflared>` (giữ `web`) để API thấy IP thật của khách (header `CF-Connecting-IP`).
3. Cloudflare → Security → WAF → Rate limiting rules: URI path bắt đầu bằng `/public/one/`, ví dụ 10 request/phút/IP, hành động Block.
4. Khuyên dùng Turnstile: Cloudflare → Turnstile → Add widget (hostname của form), đặt `ONE_TURNSTILE_SITE_KEY` và `ONE_TURNSTILE_SECRET`. Không xác minh được thì form từ chối.

Khách tick đồng ý nhận tin → bấm **Ghi vào sổ đồng ý** trước khi gửi tin tiếp thị. Khách yêu cầu xóa → owner bấm **Xóa dữ liệu cá nhân** (và xóa dòng trong Sổ đồng ý nếu có).

Trả lời khách tiềm năng (ONE-057 PR2): nhập các gói ở **Sổ cái ONE** theo `docs/PRICING.md` trước. Tạo task cho agent **Sales** với input `{"one_leads": true}` (hoặc đặt lịch hằng ngày). Agent soạn một thư trả lời cho mỗi khách đã tự để lại email qua form hoặc gọi đến, gợi ý gói và điền giá từ sổ cái. Ở trang task, mục **Gửi trả lời khách tiềm năng** → sửa nếu cần → tạo yêu cầu; owner duyệt ở **Chờ duyệt** thì kênh email (SMTP) mới gửi. Muốn agent đọc nội dung khách hỏi, owner thêm `lead_need` vào `model_allowed_r_fields` của policy.

### Nháp hóa đơn điện tử của chính ONE (ONE-058)

Chỉ ở tổ chức ONE, chỉ owner xuất. Trang **Hóa đơn điện tử**: điền tên pháp lý, MST, địa chỉ, email nhận hóa đơn của khách; chọn các hóa đơn ONE, chọn thuế suất GTGT và số tiền trong sổ đã/chưa gồm thuế (ONE không tự chọn), tải file Excel nháp. Nhập file vào phần mềm hóa đơn điện tử (MISA, Viettel...) bằng chức năng nhập từ Excel, ghép cột theo tiêu đề dòng 1 (mẫu nhập mỗi phần mềm khác nhau, chưa thử với phần mềm thật), kiểm tra rồi ký phát hành ở đó. Phát hành xong ghi ký hiệu-số vào ONE để hóa đơn không bị xuất lại.

### Bảng điều hành tuần (ONE-056)

Trang **Bảng tuần** (admin/owner): một trang tổng hợp 7 ngày qua so với tuần trước, kèm kiểm số tự động và 3 việc nên làm. Nên đặt lịch agent Auditor hằng tuần (ví dụ thứ Hai 7:00) để bảng có cờ Auditor mới nhất.

### Đánh giá Google Business Profile (ONE-055)

1. Điều kiện của Google: hồ sơ doanh nghiệp đã xác minh trên 60 ngày, có website. Khách tạo project Google Cloud riêng, gửi form xin quyền Business Profile API (Google duyệt vài ngày; trước khi duyệt mọi lệnh đọc báo `no_access`), bật My Business API.
2. Trong project đó tạo OAuth client; người quản lý hồ sơ cấp quyền `https://www.googleapis.com/auth/business.manage` một lần để lấy refresh token.
3. Trang **Nguồn dữ liệu** (owner) → **Thêm nguồn Google Business Profile**: Account ID, Location ID, client ID, client secret, refresh token → Đồng bộ ngay; lịch 1 lần/ngày.
4. Trang **CSKH** hiện đánh giá chưa trả lời. Agent Customer Care soạn nháp (mặc định chỉ dựa vào số sao; muốn agent đọc nội dung đánh giá thì policy thêm `review_comment` vào `model_allowed_r_fields`). Chủ kiểm tra rồi tự dán trả lời trên Google; ONE chưa tự đăng.

### Hộp thư Messenger (ONE-066)

1. App Meta của cửa hàng (app đã dùng cho kênh đăng Facebook) xin thêm `pages_messaging`, `pages_read_engagement`, `pages_manage_metadata` ở mức **Advanced Access** (App Review + xác minh doanh nghiệp). Chưa có Advanced Access thì chỉ đọc/gửi được với người có vai trò trên Page — dùng để thử.
2. Tạo lại token Page (tài khoản có quyền Tin nhắn), cập nhật ở trang **Kênh đăng** → Facebook (token gửi), và trang **Nguồn dữ liệu** → **Thêm nguồn Facebook Messenger** (token đọc, có thể cùng token) → Đồng bộ ngay; lịch 15 phút/lần.
3. Policy có `support_message` trong `model_allowed_r_fields` (như mục CSKH ở trên) để agent đọc tin khách. Đặt lịch agent Customer Care dày hơn (ví dụ mỗi giờ trong giờ làm việc) vì khách chỉ được trả lời trong 24 giờ.
4. Bật gửi trong `.env` rồi `docker compose up -d --build --wait`:

```
OUTBOUND_MESSENGER_ENABLED=1
OUTBOUND_MESSENGER_DAILY_LIMIT=50
```

Cần `ONE_CHANNEL_PRIVATE_KEY` như kênh Facebook. Báo cáo Customer Care → **Chuẩn bị trả lời Messenger** → chủ duyệt ở **Chờ duyệt** → worker gửi. Tin quá 24 giờ: trả lời trực tiếp trong Meta Business Suite. Không gửi tin quảng cáo qua đây.

## Thử model chạy tại chỗ (ONE-060)

Mặc định tắt. Khi có máy chạy model trong mạng nội bộ (vLLM, Ollama, llama.cpp... có API kiểu OpenAI), thêm vào `.env` rồi `docker compose up -d --build --wait`:

```
ONE_LOCAL_MODELS=1
ONE_LOCAL_MODEL_URL=http://192.168.10.50:11434/v1
ONE_LOCAL_MODEL_NAME=qwen3:8b
```

Đo trước khi giao việc thật (trong container worker): `python -m evals --model local:openai-compatible --max-vnd 1000 --preset vi-simple`. Địa chỉ phải là máy trong mạng nội bộ; địa chỉ Internet bị từ chối.

## Mở ONE ra Internet qua Cloudflare Tunnel (ONE-092)

Dùng khi tên miền đã quản lý DNS ở Cloudflare. Không mở cổng modem, không cần IP tĩnh. Chỉ web đi qua tunnel; API, cơ sở dữ liệu, sync và worker vẫn không vào được từ Internet.

1. Cloudflare → Zero Trust → Networks → Tunnels → **Create a tunnel** (Cloudflared), đặt tên riêng cho ONE (không dùng chung tunnel của app khác, để tắt riêng được). Chép **token** ở bước cài đặt.
2. Tab **Public Hostname**: tên miền phụ (ví dụ `one`), tên miền, Service **HTTP**, URL `web:3000`. **Chỉ** một hostname này: không trỏ hostname nào tới `api:8000`, `db`, `localhost` hay IP máy chủ (cloudflared vẫn ra được máy chủ qua cổng mạng Docker, nên ai sửa được tunnel là mở được dịch vụ khác). Bật xác thực 2 lớp cho tài khoản Cloudflare.
3. **Bật Access** khi chưa có khách ngoài hoặc còn mật khẩu mẫu `local_*_only`: Zero Trust → Access → Applications → Self-hosted, cùng tên miền phụ, chính sách Allow theo email của chủ và nhân viên (mã gửi qua email). Người lạ bị chặn ở Cloudflare trước khi tới ONE.
4. Trên máy chủ, thêm vào `.env` (giữ các file đã có trong COMPOSE_FILE, ngăn bằng dấu `:`):
   ```
   COMPOSE_FILE=compose.yaml:infra/tunnel.compose.yaml
   ONE_TUNNEL_TOKEN=<token bước 1>
   ```
   rồi `docker compose up -d --build`. Kiểm tra: `docker compose logs cloudflared | tail` có dòng "Registered tunnel connection".
5. Mở `https://<tên miền phụ>` và đăng nhập. Web chỉ tin địa chỉ khách do cloudflared (IP cố định 172.31.250.2) chuyển tới, nên giới hạn đăng nhập sai và audit dùng IP thật.

Trước khi cho khách ngoài dùng: đổi mọi mật khẩu mẫu trong `.env` (`local_*_only`), bật sao lưu ban đêm (mục ONE-059) có bản ra ngoài máy, đặt mật khẩu mạnh cho mọi tài khoản. Tắt tunnel: bỏ `infra/tunnel.compose.yaml` khỏi COMPOSE_FILE và `docker compose up -d --remove-orphans`, hoặc xóa tunnel trên Cloudflare.

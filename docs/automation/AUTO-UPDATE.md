# Tự cập nhật ONE trên máy chủ (ONE-237)

Founder yêu cầu ngày 26/12/2026: "cài tự động cập nhật cho one". Yêu cầu này là duyệt trước việc đưa lên máy chủ mọi commit của `main` đã merge đúng quy chế và có CI xanh. Founder thu hồi bằng một câu trong kênh dự án hoặc tạm dừng bằng lệnh bên dưới. Quy tắc merge không đổi.

`infra/ops/auto_update.sh` chạy bằng cron của user có quyền docker, 15 phút một lần, **không dùng model, không cần sudo**.

## Mỗi lần chạy
1. Ngoài khung giờ (mặc định 18:00–22:30 giờ VN), đang tạm dừng, hoặc `main` không có gì mới: thoát.
2. Hỏi GitHub kết quả CI của đúng commit đó trên `main`. Cả `checks` và `compose` phải `success` từ GitHub Actions. Chưa có kết quả thì chờ; lỗi thì báo một lần và không cập nhật.
3. Build bản mới khi ONE vẫn chạy. Build lỗi: ONE không bị dừng.
4. Dừng ứng dụng (database vẫn chạy), sao lưu vào `~/.one-update/backups/` (giữ 7 bản).
5. Bật `api` (tự migrate) và chờ khỏe. Không lên được: trả mã về bản cũ; nếu database đã đổi thì khôi phục từ bản sao lưu ở bước 4; bật lại bản cũ.
6. `api` khỏe thì bật web, worker, sync, admin. Từ lúc này **không** khôi phục database nữa vì dữ liệu mới có thể đã được ghi; phần nào không lên thì báo để xem tay.
7. Báo kết quả. Bản đã lỗi không thử lại tới khi có bản mới hơn.

ONE ngừng khoảng một tới vài phút ở bước 4–6. Mỗi bước được ghi vào `~/.one-update/in-progress` trước khi làm. Mất điện giữa chừng thì lần cron sau làm nốt, kể cả ngoài khung giờ hay đang tạm dừng: chưa sao lưu xong thì về bản cũ rồi lần tới cập nhật lại từ đầu; đã sao lưu thì đi tiếp nếu `api` lên được, không thì quay lại bản cũ kèm database. Database khôi phục vào tên tạm, đủ rồi mới đổi vào tên thật.

Máy vừa bật lại mà Docker, database hay build chưa được: giữ `in-progress`, báo một lần và thử lại 15 phút một lần. Khi còn `in-progress` thì không nhận bản mới; muốn bỏ (chỉ sau khi đã tự kiểm ONE và database): xóa file đó.

Khôi phục database lỗi: ONE dừng, tự cập nhật chuyển sang tạm dừng, có tin báo để xem tay. Chờ CI quá 2 giờ: báo một lần.

## Bản cần làm tay trước
Bản cần việc trước khi lên (ví dụ app khác phải lên trước, phải thêm biến bắt buộc vào `.env`): ghi một dòng trong nội dung commit squash khi merge:
```
Z2-Hold: lên app bán hàng #570 trước
```
PR có migration xóa hay làm mất dữ liệu, hoặc khó đảo ngược, **bắt buộc** có dòng này: GOVERNANCE vẫn đòi Founder duyệt riêng loại đó và script không tự nhận ra.

Máy chủ sẽ không tự lên mà báo dòng này. Làm xong thì chạy `--now`.

Thay đổi trong `infra/ops` phần kiểm vận hành đêm vẫn cần `sudo sh infra/ops/install.sh`; biến mới trong `.env.example` chưa có trong `.env`: tin báo sẽ nhắc cả hai.

## Cài (một lần)
```
mkdir -p ~/.one-update && (crontab -l 2>/dev/null | grep -v ONE_AI_COMPANY/infra/ops/auto_update.sh; echo '7-59/15 * * * * $HOME/ONE_AI_COMPANY/infra/ops/auto_update.sh >> $HOME/.one-update/update.log 2>&1') | crontab -
```

## Lệnh tay
```
cd ~/ONE_AI_COMPANY
infra/ops/auto_update.sh --check     # có bản mới không, CI thế nào; không đổi gì
infra/ops/auto_update.sh --now       # cập nhật ngay, bỏ qua khung giờ, tạm dừng, Z2-Hold, bản từng lỗi (vẫn cần CI xanh)
touch ~/.one-update/paused           # tạm dừng
rm ~/.one-update/paused              # bật lại
tail -50 ~/.one-update/update.log    # xem nhật ký
```

## Biến trong `.env` (đều có mặc định)
| Biến | Mặc định | Ý nghĩa |
| --- | --- | --- |
| `ONE_UPDATE_HOURS` | `18:00-22:30` | Khung giờ VN, nhiều khung cách nhau dấu phẩy, không qua nửa đêm |
| `ONE_UPDATE_NOTIFY` | trống | Chương trình gửi tin, nhận nội dung ở tham số cuối. Trống = chỉ ghi nhật ký |
| `ONE_UPDATE_WAIT_SECONDS` | `300` | Chờ container khỏe |
| `ONE_UPDATE_MIN_DISK_GB` | `5` | Ổ đĩa phải còn trống |

## Giới hạn
- Bản sao lưu nằm cùng máy, có dữ liệu khách; thư mục 0700, chỉ user cài cron (và root) đọc được.
- Khôi phục database không giữ quyền và cấu hình đặt ở cấp database (`GRANT … ON DATABASE`, `ALTER DATABASE … SET`). Hiện ONE không dùng loại nào; migration nào thêm thì phải sửa `restore_db`.
- Khung giờ chỉ chặn lúc bắt đầu.
- Ai merge được vào `main` là đưa được mã lên máy chủ: giữ chặt tài khoản GitHub (bật xác thực hai lớp).

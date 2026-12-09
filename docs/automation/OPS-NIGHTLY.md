# Kiểm vận hành ban đêm (ONE-059 PR1)

Script cố định `infra/ops/one_ops.py`, **không dùng model**, chạy bằng systemd root trên máy chủ ONE (Z2). Theo ADR-0006 D10 và điều kiện M1/M2 của #107.

| Giờ (VN) | Unit | Việc |
| --- | --- | --- |
| 02:30 | `one-ops-backup` | `pg_dump -Fc` trong container `db` → `/var/backups/one/one-YYYYMMDD-HHMMSS.dump` (thư mục 0700, file 0600), giữ 14 ngày, không bao giờ xóa bản mới nhất |
| 03:15 | `one-ops-check` | Khôi phục bản mới nhất vào DB tạm `one_restore_check` rồi xóa; đếm lỗi log 24 giờ; dung lượng đĩa; trạng thái container; nguồn dữ liệu lỗi/ngừng; evals model giả |

## Cài (một lần, và chạy lại sau mỗi lần `git pull` có đổi `infra/ops/`)
```
cd ~/ONE_AI_COMPANY && sudo sh infra/ops/install.sh
```
Script được chép vào `/usr/local/lib/one-ops/` (root sở hữu). systemd chạy bản chép, không chạy file trong repo. Unit root vẫn dùng `compose.yaml`, `Dockerfile` và `infra/init-roles.sh` của repo, nên **chỉ người đã có quyền docker mới được ghi thư mục repo** trên máy chủ.

Chạy thử ngay, không chờ đêm:
```
sudo systemctl start one-ops-backup && sudo systemctl start one-ops-check; cat /var/lib/one-ops/latest.json
```

## Đọc kết quả
`/var/lib/one-ops/latest.json` (và `report-YYYYMMDD.json`, giữ 30 ngày):
- `ok`, `failed_checks`: kiểm nào hỏng (sao lưu cũ hơn 26 giờ, khôi phục lỗi, đĩa ≥ 85%, container không chạy/không khỏe, evals tụt, không đọc được log).
- `attention`: có lỗi log, nguồn khách lỗi/ngừng đồng bộ — cần xem nhưng không phải máy hỏng.
- `consecutive_failures`: số đêm hỏng liên tiếp (PR2: ≥ 3 thì báo chủ).
- `checks.restore.revision_matches`: bản sao lưu cùng phiên bản migration với DB đang chạy.

File chỉ có **số, mã từ danh sách cố định, đạt/không đạt, thời điểm**. `validate_report` chặn mọi chuỗi khác trước khi ghi: không dòng log, không tên khách, không nội dung DB. Mã lỗi log chỉ lấy tên exception trong danh sách cho phép và tên logger `one.*` có trong mã nguồn; còn lại gộp thành `other`.

Nhật ký systemd:
```
systemctl list-timers 'one-ops-*' --no-pager; journalctl -u one-ops-check -n 20 --no-pager
```

## Evals tách biệt
`infra/ops/evals.compose.yaml`: project compose riêng `one-evals`, Postgres riêng trên tmpfs, mạng `internal` (không ra Internet, không thấy container production), không khóa model, không đọc `.env`. Chạy xong `down -v`. Chỉ chạy model giả (miễn phí): kiểm luồng worker + bộ lọc vẫn đúng sau mỗi lần cập nhật. Evals model thật vẫn chạy tay theo ONE-027.

## Khôi phục thật khi cần (Founder làm, có mất dữ liệu sau thời điểm sao lưu)
```
cd ~/ONE_AI_COMPANY && docker compose stop api worker sync web
sudo ls -1 /var/backups/one/
sudo cat /var/backups/one/<tên file>.dump | docker compose exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --exit-on-error'
docker compose up -d --wait
```

## Giới hạn đã biết
- Bản sao lưu nằm **cùng máy** Z2: hỏng đĩa là mất cả DB lẫn bản sao. Nên chép thêm ra ổ/ máy khác (việc Founder quyết, có thể tốn tiền lưu trữ). Bản dump có dữ liệu khách và bí mật đã niêm phong, chỉ root đọc.
- `MemoryMax` của unit giới hạn script; `pg_dump`/`pg_restore` chạy trong container `db` nên dùng RAM của container đó. Khôi phục thử nhân đôi dung lượng DB trong vài giây rồi xóa.
- Giờ trong `OnCalendar` theo `Asia/Ho_Chi_Minh` (systemd ≥ 235).

## Agent Engineering đọc kết quả (ONE-059 PR2)
Container `worker` mount `/var/lib/one-ops` **chỉ đọc** vào `/ops`. Khi agent Engineering chạy cho **tổ chức ONE** (`ONE_HOUSE_ORG_ID`), nó nhận thêm các số `ops.*`: tuổi bản sao lưu, khôi phục thử, đĩa, container, số lỗi log theo mã, evals. Tổ chức khách không bao giờ thấy. `ops_report.py` kiểm lại file (loại, phiên bản, ≤ 64 KB, chỉ số và mã trong danh sách) trước khi đưa cho model. Thiếu file hoặc cũ hơn 36 giờ thì báo `ops.report_missing`/`ops.report_stale`.

Đặt lịch: trang Lịch chạy của tổ chức ONE, agent Engineering, mỗi ngày khoảng 04:00 (sau bản kiểm 03:15), `review_days` 7. Báo cáo hiện ở trang Báo cáo như các agent khác; chi phí model ghi vào sổ chi phí AI sẵn có.

CLI chạy không người (Claude Code/Codex, user `one-runner`) **chưa làm**: để dành khi có máy chạy riêng hoặc model tại chỗ (ONE-060). Điều kiện khi làm: `one-runner` không có quyền ghi thư mục repo, không thuộc nhóm docker.

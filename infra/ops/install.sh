#!/bin/sh
# ONE-059: cài kiểm vận hành ban đêm trên máy chủ (chạy bằng sudo từ thư mục repo).
# Chép script vào /usr/local/lib/one-ops (root sở hữu): systemd chạy bản đã chép, không chạy file trong repo.
# Lưu ý: unit root vẫn dùng compose.yaml, Dockerfile và infra/init-roles.sh của repo (docker compose exec/build),
# nên ai ghi được thư mục repo vẫn ảnh hưởng việc root/docker làm. Chỉ người đã có quyền docker (tương đương root)
# mới được ghi repo trên máy chủ. Cập nhật mã = chạy lại lệnh này sau git pull.
set -eu
[ "$(id -u)" = 0 ] || { echo "Can chay bang sudo: sudo sh infra/ops/install.sh" >&2; exit 1; }
ONE_DIR=$(cd "$(dirname "$0")/../.." && pwd -P)
[ -f "$ONE_DIR/compose.yaml" ] || { echo "Khong thay compose.yaml trong $ONE_DIR" >&2; exit 1; }
case "$ONE_DIR" in *[!A-Za-z0-9_./-]*) echo "Duong dan repo co ky tu la: $ONE_DIR" >&2; exit 1;; esac
command -v python3 >/dev/null || { echo "Thieu python3" >&2; exit 1; }
install -d -o root -g root -m 0755 /usr/local/lib/one-ops
install -o root -g root -m 0755 "$ONE_DIR/infra/ops/one_ops.py" /usr/local/lib/one-ops/one_ops.py
install -o root -g root -m 0644 "$ONE_DIR/infra/ops/evals.compose.yaml" /usr/local/lib/one-ops/evals.compose.yaml
install -d -o root -g root -m 0700 /var/backups/one
install -d -o root -g root -m 0755 /var/lib/one-ops
for unit in one-ops-backup.service one-ops-backup.timer one-ops-check.service one-ops-check.timer; do
  sed "s|@ONE_DIR@|$ONE_DIR|g" "$ONE_DIR/infra/ops/systemd/$unit" > "/etc/systemd/system/$unit"
  chmod 0644 "/etc/systemd/system/$unit"
done
systemctl daemon-reload
systemctl enable --now one-ops-backup.timer one-ops-check.timer
echo "Da cai. Lich: sao luu 02:30, kiem tra 03:15. Ket qua: /var/lib/one-ops/latest.json"
systemctl list-timers 'one-ops-*' --no-pager

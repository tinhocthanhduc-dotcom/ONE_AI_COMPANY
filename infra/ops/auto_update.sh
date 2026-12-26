#!/usr/bin/env bash
# ONE-237: tự cập nhật ONE trên máy chủ khi nhánh main có bản mới đã qua CI. Hướng dẫn: docs/automation/AUTO-UPDATE.md.
#
#   infra/ops/auto_update.sh            cho cron: chỉ làm trong khung giờ, bỏ qua khi tạm dừng
#   infra/ops/auto_update.sh --check    chỉ xem có bản mới không, không đổi gì
#   infra/ops/auto_update.sh --now      cập nhật ngay: bỏ qua khung giờ, tạm dừng, Z2-Hold và bản từng lỗi (vẫn cần CI xanh)
#   touch ~/.one-update/paused          tạm dừng; xóa file này để bật lại
#
# Thứ tự: build khi ONE vẫn chạy → dừng ứng dụng → sao lưu DB → bật api (migrate) → bật phần còn lại.
# Dừng ứng dụng TRƯỚC khi sao lưu, và worker/web chỉ bật SAU khi api khỏe: nếu phải khôi phục DB thì không có dữ liệu
# khách vừa ghi nào bị mất và không tin nào đã gửi bị "quên" rồi gửi lại. Khi api đã khỏe thì không bao giờ khôi phục DB nữa.
#
# Mỗi bước ghi vào ~/.one-update/in-progress TRƯỚC khi làm. Bị ngắt (mất điện, bị kill) thì lần cron sau làm tiếp từ đó:
#   build, backup  DB chưa bị đụng  → như revert, lần sau cập nhật lại từ đầu
#   migrate        đã có bản sao lưu → api lên được thì đi tiếp, không thì quay lại bản cũ kèm DB
#   rollback       đang quay lại    → quay lại từ đầu (chạy lại bao nhiêu lần cũng ra cùng kết quả)
#   revert         DB đã đúng bản cũ → bật lại bản cũ
#   start          api đã khỏe      → chỉ bật phần còn lại
# Docker chưa sẵn sàng hay bật chưa lên được thì giữ nguyên in-progress, báo một lần, và lần cron sau thử lại.
# shellcheck disable=SC2016  # lệnh trong nháy đơn chạy trong container db, biến là của container
set -uo pipefail
umask 022  # git ghi file mã theo umask; dữ liệu riêng nằm trong thư mục 0700

# git sẽ ghi đè chính file này; bash đọc script dần nên phải chạy từ một bản sao.
if [ -z "${ONE_UPDATE_COPY:-}" ]; then
  root="$(cd "$(dirname "$0")/../.." && pwd -P)" || exit 1
  copy="$(mktemp /tmp/one-update-XXXXXX.sh)" || exit 1
  cat "$0" > "$copy"
  ONE_UPDATE_COPY="$copy" ONE_UPDATE_ROOT="$root" exec bash "$copy" "$@"
fi
trap 'rm -f "$ONE_UPDATE_COPY"' EXIT
cd "$ONE_UPDATE_ROOT" || exit 1

MODE=cron
case "${1:-}" in
  '') ;;
  --check) MODE=check ;;
  --now) MODE=now ;;
  *) echo "Không hiểu tùy chọn $1 (dùng --check hoặc --now)" >&2; exit 2 ;;
esac

# Đọc một biến: ưu tiên môi trường, rồi .env (không chạy .env như lệnh shell), rồi mặc định.
setting() {
  local v="${!1:-}"
  [ -n "$v" ] || v="$( (grep -E "^$1=" .env 2>/dev/null || true) | tail -1 | cut -d= -f2- | tr -d '\r' \
    | sed -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/")"
  echo "${v:-$2}"
}
HOURS=$(setting ONE_UPDATE_HOURS '18:00-22:30')
WAIT=$(setting ONE_UPDATE_WAIT_SECONDS 300)
MIN_GB=$(setting ONE_UPDATE_MIN_DISK_GB 5)
STATE=$(setting ONE_UPDATE_DIR "$HOME/.one-update")
read -ra NOTIFY <<< "$(setting ONE_UPDATE_NOTIFY '')"
REPO=$(git remote get-url origin | sed -E 's#^.*github\.com[:/]##; s#\.git$##')
API=$(setting ONE_UPDATE_GITHUB_API 'https://api.github.com')
BRANCH=main
DC=(docker compose)

mkdir -p "$STATE/backups" && chmod 700 "$STATE" "$STATE/backups" || exit 1
log() { echo "$(date -Is) $*"; }
vn() { TZ=Asia/Ho_Chi_Minh date "+$1"; }
notify() {
  log "TIN: $1"
  [ "${#NOTIFY[@]}" -gt 0 ] || return 0
  timeout 60 "${NOTIFY[@]}" "$1" > /dev/null 2>&1 < /dev/null || log "Không gửi được tin báo."
}
in_hours() {
  local now range from to ranges
  now=$((10#$(vn %H%M)))
  IFS=',' read -ra ranges <<< "$HOURS"
  for range in "${ranges[@]}"; do
    [[ "${range// /}" =~ ^([0-9]{1,2}):([0-9]{2})-([0-9]{1,2}):([0-9]{2})$ ]] || continue
    from=$((10#${BASH_REMATCH[1]}${BASH_REMATCH[2]})); to=$((10#${BASH_REMATCH[3]}${BASH_REMATCH[4]}))
    if [ "$now" -ge "$from" ] && [ "$now" -lt "$to" ]; then return 0; fi
  done
  return 1
}
compose() { "${DC[@]}" "$@" < /dev/null; }
# Lệnh trong container db; $1 là lệnh sh, đọc POSTGRES_USER/POSTGRES_DB của chính container.
in_db() { "${DC[@]}" exec -T db sh -c "$1"; }
db_revision() { # $1 = đuôi tên DB, trống là DB thật
  in_db 'psql -X -A -t -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'"${1:-}"' -c "select version_num from alembic_version"' \
    < /dev/null 2> /dev/null | tr -d '[:space:]'
}
app_services() { compose config --services | grep -vxE 'db|migrate|cloudflared'; }
stop_app() { local s; mapfile -t s < <(app_services); [ "${#s[@]}" -gt 0 ] && compose stop "${s[@]}"; }
# Có thời hạn: build treo thì không giữ khóa mãi.
build() { timeout 3600 "${DC[@]}" build < /dev/null; }
up_api() { timeout "$((WAIT + 900))" "${DC[@]}" up -d --wait --wait-timeout "$WAIT" api < /dev/null; }
up_all() { timeout "$((WAIT + 900))" "${DC[@]}" up -d --wait --wait-timeout "$WAIT" < /dev/null; }
phase() { # ghi xuống đĩa rồi mới làm bước đó; đổi tên file là nguyên tử
  printf '%s\n' "$1" "$OLD" "$NEW" "$DB_OLD" "$DUMP" > "$STATE/in-progress.tmp" \
    && sync "$STATE/in-progress.tmp" && mv "$STATE/in-progress.tmp" "$STATE/in-progress" && sync "$STATE"
}
finished() { rm -f "$STATE/in-progress" "$STATE/told" && sync "$STATE"; }
try_later() { # giữ in-progress: lần cron sau làm tiếp; một lần cập nhật chỉ báo một lần
  if [ -e "$STATE/told" ]; then log "Vẫn chưa được, chờ lần sau."; else notify "$1 Máy tự thử lại 15 phút một lần."; : > "$STATE/told"; fi
  exit 1
}
give_up() { echo "$NEW" > "$STATE/skip"; notify "$1"; exit 1; }

if [ "$MODE" = cron ] && [ ! -e "$STATE/in-progress" ]; then
  # Lần cập nhật bị ngắt phải làm nốt ngay, kể cả đang tạm dừng hay ngoài khung giờ: ONE có thể đang dừng.
  [ ! -e "$STATE/paused" ] || exit 0
  in_hours || exit 0
fi
exec 9> "$STATE/lock"
flock -n 9 || { log "Đang có một lần cập nhật khác chạy, bỏ qua."; exit 0; }

restore_db() {
  # Khôi phục vào DB tên tạm, kiểm xong mới đổi chỗ trong một transaction: tên thật luôn trỏ vào một DB trọn vẹn,
  # ngắt ở đâu cũng không có DB nạp dở nào được ONE dùng.
  in_db 'dropdb --if-exists --force -U "$POSTGRES_USER" "${POSTGRES_DB}_restoring" \
    && createdb -T template0 -U "$POSTGRES_USER" "${POSTGRES_DB}_restoring"' < /dev/null || return 1
  in_db 'pg_restore --exit-on-error -U "$POSTGRES_USER" -d "${POSTGRES_DB}_restoring"' < "$DUMP" || return 1
  [ "$(db_revision _restoring)" = "$DB_OLD" ] || return 1
  in_db 'dropdb --if-exists --force -U "$POSTGRES_USER" "${POSTGRES_DB}_failed_update" \
    && psql -X -q -v ON_ERROR_STOP=1 -v d="$POSTGRES_DB" -U "$POSTGRES_USER" -d postgres > /dev/null <<SQL
CHECKPOINT;
SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :'"'d'"';
BEGIN;
ALTER DATABASE :"d" RENAME TO "${POSTGRES_DB}_failed_update";
ALTER DATABASE "${POSTGRES_DB}_restoring" RENAME TO :"d";
COMMIT;
SQL' < /dev/null || return 1
  in_db 'dropdb --if-exists --force -U "$POSTGRES_USER" "${POSTGRES_DB}_failed_update"' < /dev/null || log "Chưa xóa được DB hỏng tạm."
}

# Mã và DB đều đúng bản cũ (hoặc DB chưa từng bị đụng): bật lại bản cũ. Build xong mới thay container đang chạy.
revert() { # $1 = ghi chú thêm
  local next='Lần tới trong khung giờ sẽ thử lại.'
  [ "$(cat "$STATE/skip" 2> /dev/null)" != "$NEW" ] || next='Bản này sẽ không thử lại; nhờ Claude xem log.'
  phase revert || log "Không ghi được trạng thái."
  git reset --hard --quiet "$OLD"
  if build && up_all; then
    finished
    notify "⚠️ Cập nhật ONE lên bản $N không thành nên đã TỰ QUAY LẠI bản $O, ONE đang chạy bình thường.${1:-} $next"
    exit 1
  fi
  try_later "🔴 Cập nhật ONE lên bản $N không thành, đã quay lại bản $O nhưng ONE VẪN CHƯA LÊN. Nhờ Claude ngay. Bản sao lưu: ${DUMP:-chưa có}."
}

# $1 = lý do, $2 = retry nếu không phải do bản mới hỏng. Chạy lại từ đầu bao nhiêu lần cũng ra cùng kết quả.
roll_back() {
  local db_now=''
  log "Quay lại bản $O: $1"
  compose logs --no-color --tail 40 migrate api 2>&1 | sed 's/^/  | /'
  [ "${2:-}" = retry ] || echo "$NEW" > "$STATE/skip"
  [ -n "$DUMP" ] || revert " Lý do: $1."
  phase rollback || log "Không ghi được trạng thái."
  stop_app || log "Không dừng được hết ứng dụng."
  git reset --hard --quiet "$OLD"
  for _ in 1 2 3 4 5; do
    db_now=$(db_revision); [ -z "$db_now" ] || break
    sleep 2
  done
  # Không đọc được KHÔNG có nghĩa là DB đã đổi.
  [ -n "$db_now" ] || try_later "🔴 Cập nhật ONE lên bản $N không thành và chưa đọc được database để quay lại bản $O. ONE ĐANG DỪNG. Nhờ Claude ngay."
  if [ "$db_now" != "$DB_OLD" ]; then
    log "Database đã đổi ($DB_OLD → $db_now), khôi phục từ $DUMP"
    if ! restore_db; then
      [ -n "$(db_revision)" ] || try_later "🔴 Đang trả database của ONE về bản $O thì mất kết nối. ONE ĐANG DỪNG. Nhờ Claude ngay."
      # Database còn nguyên ở bản mới. Tạm dừng để không gì tự chạy tiếp cho tới khi có người xem.
      touch "$STATE/paused"; finished
      notify "🔴 Bản mới $N của ONE lỗi và khôi phục database cũng lỗi. ONE ĐANG DỪNG, đã tạm dừng tự cập nhật. Nhờ Claude ngay. Bản sao lưu: $DUMP"
      exit 1
    fi
    revert " Lý do: $1. Database đã trả về đúng lúc trước khi cập nhật."
  fi
  revert " Lý do: $1."
}

# api đã khỏe trên DB mới: bật phần còn lại. Dữ liệu mới có thể đã được ghi, KHÔNG khôi phục DB nữa.
start_rest() {
  local note='' keys
  phase start || log "Không ghi được trạng thái."
  if ! up_all && ! { sleep 10; up_all; }; then
    compose ps -a; compose logs --no-color --tail 40 2>&1 | sed 's/^/  | /'
    try_later "🔴 ONE đã lên bản $N và api chạy được, nhưng có phần khác chưa lên. Nhờ Claude ngay (docker compose ps). Bản sao lưu: $DUMP."
  fi
  finished
  rm -f "$STATE/skip"
  docker image prune -f > /dev/null 2>&1 || true
  if ! git diff --quiet "$OLD" "$NEW" -- infra/ops/one_ops.py infra/ops/evals.compose.yaml infra/ops/install.sh infra/ops/systemd; then
    note+=$'\nCần chạy tay một lần: cd '"$ONE_UPDATE_ROOT"' && sudo sh infra/ops/install.sh'
  fi
  keys=$(git diff "$OLD" "$NEW" -- .env.example | sed -nE 's/^\+([A-Z][A-Z0-9_]*)=.*/\1/p' | sort -u \
    | while read -r k; do grep -qE "^$k=" .env || printf ' %s' "$k"; done)
  [ -z "$keys" ] || note+=$'\nBiến mới chưa có trong .env (đang dùng mặc định):'"$keys"
  log "Cập nhật xong $O → $N"
  notify "✅ ONE đã tự cập nhật lên bản mới lúc $(vn '%H:%M %d/%m') ($O → $N), đã sao lưu trước đó.
$(git log --no-merges --format='• %s' "$OLD..$NEW" | head -8)$note"
}

if [ -e "$STATE/in-progress" ]; then
  if [ "$MODE" = check ]; then echo "Lần cập nhật trước bị ngắt giữa chừng, lần cron sau sẽ làm nốt."; exit 0; fi
  { read -r step; read -r OLD; read -r NEW; read -r DB_OLD; read -r DUMP; } < "$STATE/in-progress"
  if ! git cat-file -e "$OLD^{commit}" || ! git cat-file -e "$NEW^{commit}"; then
    touch "$STATE/paused"; finished
    notify "🔴 Lần cập nhật ONE trước bị ngắt và không đọc được trạng thái. Đã tạm dừng tự cập nhật. Nhờ Claude xem ngay."
    exit 1
  fi
  O=${OLD:0:7}; N=${NEW:0:7}
  log "Làm nốt lần cập nhật $O → $N bị ngắt ở bước $step."
  rm -f .git/index.lock  # git bị giết giữa chừng để lại; lần chạy đó đã chết vì ta đang giữ khóa
  # Máy vừa bật lại: Docker hay database chưa sẵn sàng không phải là bản mới hỏng.
  if ! docker info > /dev/null 2>&1 || ! timeout "$((WAIT + 60))" "${DC[@]}" up -d --wait --wait-timeout "$WAIT" db < /dev/null; then
    try_later "🔴 Lần cập nhật ONE trước bị ngắt giữa chừng, ONE có thể đang dừng, và Docker hoặc database chưa sẵn sàng để làm nốt. Nhờ Claude xem."
  fi
  case "$step" in
    migrate) build || log "Build lại lỗi, dùng image đã build."; up_api || roll_back 'bị ngắt giữa chừng, api không lên'; start_rest ;;
    start) build || log "Build lại lỗi, dùng image đã build."; start_rest ;;
    rollback) roll_back 'bị ngắt khi đang quay lại bản cũ' ;;
    revert) revert ;;
    *) DUMP=''; roll_back 'bị ngắt giữa chừng' retry ;;
  esac
  exit 0
fi

timeout 300 git fetch --quiet origin "$BRANCH" || { log "Không lấy được thông tin từ GitHub, thử lại lần sau."; exit 0; }
OLD=$(git rev-parse HEAD); NEW=$(git rev-parse FETCH_HEAD)
O=${OLD:0:7}; N=${NEW:0:7}
if git merge-base --is-ancestor "$NEW" "$OLD"; then
  [ "$MODE" = cron ] || echo "Đang ở bản mới nhất ($O)."
  exit 0
fi
CHANGES=$(git log --no-merges --format='• %s' "$OLD..$NEW" | head -8)
HOLD=$(git log --format=%B "$OLD..$NEW" | sed -n 's/^Z2-Hold:[[:space:]]*//p' | head -1)

# Kết quả CI của đúng commit này trên main: ok | wait | fail. Cần cả hai job bắt buộc do GitHub Actions chạy.
ci_state() {
  python3 -I - "$API/repos/$REPO/commits/$NEW/check-runs?per_page=100" <<'PY'
import json, sys, urllib.request
url = sys.argv[1]
try:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "auto-update"}), timeout=30) as r:
        runs = json.load(r)["check_runs"]
    got = {}
    for run in runs:
        if run["app"]["slug"] == "github-actions":
            got.setdefault(run["name"], []).append(run["conclusion"])
    need = [got.get(name, [None]) for name in ("checks", "compose")]
except Exception:  # mạng, hạn mức API, dữ liệu lạ: chờ lần sau, không đoán là đạt
    print("wait")
else:
    if all("success" in c for c in need):
        print("ok")
    elif any(x in ("failure", "timed_out", "startup_failure", "action_required") for c in need for x in c):
        print("fail")
    else:
        print("wait")
PY
}
CI=$(ci_state)

if [ "$MODE" = check ]; then
  echo "Có bản mới $N (đang ở $O), CI: $CI"
  echo "$CHANGES"
  [ -z "$HOLD" ] || echo "Bản này phải cập nhật tay: $HOLD"
  [ ! -e "$STATE/paused" ] || echo "Đang TẠM DỪNG tự cập nhật ($STATE/paused)."
  exit 0
fi
# Một bản chỉ báo một lần; cron không thử lại tới khi main có bản mới hơn.
if [ "$MODE" = cron ] && [ "$(cat "$STATE/skip" 2> /dev/null)" = "$NEW" ]; then exit 0; fi
case "$CI" in
  ok) ;;
  fail) give_up "⚠️ ONE chưa tự cập nhật bản $N: kiểm tra tự động (CI) trên GitHub bị lỗi. ONE vẫn chạy bản $O." ;;
  *)
    log "Bản $N chưa có kết quả CI, chờ lần sau."
    # CI thường xong trong 40 phút; bị hủy hoặc thiếu job thì chờ mãi, nên quá 2 giờ báo một lần.
    read -r seen since told 2> /dev/null < "$STATE/ci-wait" || true
    [ "${seen:-}" = "$NEW" ] || { since=$(date +%s); told=0; }
    if [ "${told:-0}" = 0 ] && [ $(($(date +%s) - since)) -ge 7200 ]; then
      told=1; notify "⚠️ ONE có bản mới $N nhưng đã chờ hơn 2 giờ mà GitHub chưa kiểm tra (CI) xong. ONE vẫn chạy bản $O. Nhờ Claude xem CI."
    fi
    echo "$NEW $since $told" > "$STATE/ci-wait"
    exit 0 ;;
esac
if [ -n "$HOLD" ] && [ "$MODE" = cron ]; then
  give_up "⏸ ONE có bản mới $N cần làm tay trước: $HOLD. Xong thì chạy: cd $ONE_UPDATE_ROOT && infra/ops/auto_update.sh --now"
fi
[ "$(git branch --show-current)" = "$BRANCH" ] || give_up "⚠️ ONE chưa tự cập nhật bản $N: thư mục mã trên máy chủ không ở nhánh $BRANCH."
[ -z "$(git status --porcelain --untracked-files=no)" ] || give_up "⚠️ ONE chưa tự cập nhật bản $N: có file mã bị sửa tay trên máy chủ. Nhờ Claude xem git status."
git merge-base --is-ancestor "$OLD" "$NEW" || give_up "⚠️ ONE chưa tự cập nhật bản $N: mã trên máy chủ có commit riêng không nằm trên $BRANCH."
free_gb=$(($(df -Pk "$STATE" | awk 'NR==2 {print $4}') / 1048576))
[ "$free_gb" -ge "$MIN_GB" ] || give_up "⚠️ ONE chưa tự cập nhật bản $N: ổ đĩa chỉ còn $free_gb GB (cần $MIN_GB GB)."
DB_OLD=$(db_revision)
[ -n "$DB_OLD" ] || give_up "⚠️ ONE chưa tự cập nhật bản $N: không đọc được database (container db có đang chạy không?)."

log "Bắt đầu cập nhật $O → $N (database $DB_OLD)"

# 1. Mã mới + build khi ONE vẫn đang chạy. Lỗi ở đây thì ONE không bị dừng.
DUMP=''
phase build || give_up "⚠️ ONE chưa tự cập nhật bản $N: không ghi được $STATE."
git merge --ff-only --quiet "$NEW" || { git reset --hard --quiet "$OLD"; finished; give_up "⚠️ ONE chưa tự cập nhật bản $N: git merge lỗi."; }
if ! compose config --quiet || ! build; then
  git reset --hard --quiet "$OLD"
  # Tag image có thể đã trỏ sang bản mới một phần: build lại bản cũ để lần "up" tay sau này không lấy nhầm.
  build || log "Build lại bản cũ $O cũng lỗi."
  finished
  give_up "⚠️ Bản mới $N build lỗi nên ONE KHÔNG cập nhật, vẫn chạy bản $O bình thường."
fi

# 2. Dừng ứng dụng rồi sao lưu: bản sao lưu chứa mọi thứ đã ghi.
phase backup || roll_back 'không ghi được trạng thái'
stop_app || roll_back 'không dừng được ứng dụng'
file="$STATE/backups/one-$(vn %Y%m%d-%H%M%S)-$O.dump"
if ! (umask 077; in_db 'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < /dev/null > "$file.tmp") \
  || ! in_db 'pg_restore -f /dev/null' < "$file.tmp" || ! sync "$file.tmp"; then
  rm -f "$file.tmp"
  roll_back 'sao lưu database lỗi'
fi
mv "$file.tmp" "$file"; DUMP=$file
find "$STATE/backups" -name 'one-*.dump.tmp' -delete
find "$STATE/backups" -name 'one-*.dump' | sort -r | tail -n +8 | xargs -r rm --
log "Đã sao lưu $DUMP ($(du -h "$DUMP" | cut -f1))"

# 3. Migrate + api. Chỉ ở bước này mới còn được khôi phục DB.
phase migrate || roll_back 'không ghi được trạng thái'
up_api || roll_back 'api không lên'

# 4. Phần còn lại.
start_rest

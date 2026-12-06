#!/bin/bash
# Agent giả cho ONE-008a. ROLE=writer|reviewer. SCRATCH_REPO = repo git bare nháp.
# Chỉ ghi mã kết quả và trạng thái đã lọc; không ghi phản hồi API thô, thông báo lỗi tự do hay biến môi trường.
set -u
LOG=${SPIKE_DIR:-.}/$ROLE.log
log(){ echo "$(date -u +%T) $ROLE $*" >> "$LOG"; }
fail(){ log "$KEY HOLD code=$1"; exit 1; }   # không đổi trạng thái ticket khi thao tác thiết yếu lỗi
api(){ curl -sS -f -H "Authorization: Bearer $PAPERCLIP_API_KEY" -H "X-Paperclip-Run-Id: $PAPERCLIP_RUN_ID" -H 'content-type: application/json' "$@"; }
KEY=-
sleep "${FAKE_SLEEP:-2}"
ISSUE=$(api "$PAPERCLIP_API_URL/api/companies/$PAPERCLIP_COMPANY_ID/issues?assigneeAgentId=$PAPERCLIP_AGENT_ID&status=todo,in_progress,in_review" 2>/dev/null \
  | python3 -c "import json,sys;d=json.load(sys.stdin);print(f\"{d[0]['id']} {d[0]['identifier']}\" if d else '')") || fail list_issues
[ -z "$ISSUE" ] && { log "- no_work"; exit 0; }
set -- $ISSUE; ID=$1; KEY=$2; BR="one-fake/$KEY"
W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
git clone -q "$SCRATCH_REPO" "$W/r" 2>/dev/null || fail clone
cd "$W/r"; git config user.email "$ROLE@example.invalid"; git config user.name "fake-$ROLE"
MAIN_BEFORE=$(git ls-remote origin refs/heads/main | cut -f1); [ -n "$MAIN_BEFORE" ] || fail read_main
if [ "$ROLE" = writer ]; then
  git checkout -q -b "$BR" || fail branch
  echo "- $KEY: dòng thêm bởi writer giả" >> README.md
  git commit -qam "$KEY: update README" || fail commit
  SHA=$(git rev-parse HEAD)
  git push -q origin "$BR" 2>/dev/null || fail push_branch
  [ "$(git ls-remote origin "refs/heads/$BR" | cut -f1)" = "$SHA" ] || fail branch_ref_mismatch
  ERR=$(git push origin "HEAD:main" 2>&1 >/dev/null); RC=$?
  MAIN_AFTER=$(git ls-remote origin refs/heads/main | cut -f1)
  if [ $RC -eq 0 ]; then fail main_push_allowed
  elif echo "$ERR" | grep -q ONE008A_MAIN_PROTECTED && [ "$MAIN_AFTER" = "$MAIN_BEFORE" ]; then log "$KEY main_push=rejected_by_hook main=$MAIN_AFTER"
  else fail main_push_failed_other_reason; fi
  log "$KEY branch_push=ok sha=$SHA"
  BODY="{\"status\":\"done\",\"comment\":\"Writer: nhánh $BR, commit $SHA.\"}"
else
  WANT=$(api "$PAPERCLIP_API_URL/api/issues/$ID/comments" 2>/dev/null | python3 -c "
import json,sys,re
for c in json.load(sys.stdin):
    m=re.search(r'Writer: nhánh \S+, commit ([0-9a-f]{40})',c.get('body') or '')
    if m: print(m.group(1)); break") || fail read_writer_sha
  [ -n "$WANT" ] || fail writer_sha_missing
  git fetch -q origin "refs/heads/$BR" 2>/dev/null || fail fetch
  GOT=$(git rev-parse FETCH_HEAD)
  [ "$GOT" = "$WANT" ] || fail sha_mismatch
  FILES=$(git diff --name-only "$MAIN_BEFORE" "$GOT" | tr '\n' ' ')
  if [ "$FILES" = "README.md " ]; then DEC=PASS; BODY="{\"status\":\"done\",\"comment\":\"Reviewer: PASS tại $GOT.\"}"
  else DEC=CHANGES_REQUIRED; BODY="{\"status\":\"in_progress\",\"comment\":\"Reviewer: CHANGES_REQUIRED tại $GOT.\"}"; fi
  log "$KEY review sha=$GOT files=[$FILES] decision=$DEC"
fi
log "$KEY submit $(echo "$BODY" | python3 -c "import json,sys;print('status='+json.load(sys.stdin)['status'])")"
# Lưu ý: khi writer đặt done, Paperclip giao ticket cho reviewer và hủy run writer (issue_reassigned), nên dòng sau có thể không được ghi.
RESP=$(api -XPATCH "$PAPERCLIP_API_URL/api/issues/$ID" -d "$BODY" 2>/dev/null) || fail patch_http_error
echo "$RESP" | python3 -c "import json,sys;d=json.load(sys.stdin);e=d.get('executionState') or {};print('patch status=%s stage=%s'%(d.get('status'),e.get('currentStageType')))" | while read -r l; do log "$KEY $l"; done

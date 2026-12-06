#!/bin/bash
# Agent giả cho ONE-008a. ROLE=writer|reviewer. SCRATCH_REPO = đường dẫn repo git nháp (bare).
# Chỉ ghi các trường trạng thái đã lọc vào log; không ghi phản hồi API thô hay biến môi trường.
set -u
LOG=${SPIKE_DIR:-.}/$ROLE.log
log(){ echo "$(date -u +%T) $ROLE $*" >> "$LOG"; }
api(){ curl -s -H "Authorization: Bearer $PAPERCLIP_API_KEY" -H "X-Paperclip-Run-Id: $PAPERCLIP_RUN_ID" -H 'content-type: application/json' "$@"; }
sleep "${FAKE_SLEEP:-2}"
ISSUE=$(api "$PAPERCLIP_API_URL/api/companies/$PAPERCLIP_COMPANY_ID/issues?assigneeAgentId=$PAPERCLIP_AGENT_ID&status=todo,in_progress,in_review" \
  | python3 -c "import json,sys;d=json.load(sys.stdin);print(f\"{d[0]['id']} {d[0]['identifier']}\" if d else '')")
[ -z "$ISSUE" ] && { log "no work"; exit 0; }
set -- $ISSUE; ID=$1; KEY=$2; BR="one-fake/$KEY"
W=$(mktemp -d); git clone -q "$SCRATCH_REPO" "$W/r" 2>/dev/null; cd "$W/r"
git config user.email "$ROLE@example.invalid"; git config user.name "fake-$ROLE"
if [ "$ROLE" = writer ]; then
  git checkout -q -b "$BR"; echo "- $KEY: dòng thêm bởi writer giả" >> README.md; git commit -qam "$KEY: update README"
  SHA=$(git rev-parse --short HEAD)
  git push -q origin "$BR" 2>/dev/null && log "$KEY push $BR ok $SHA" || log "$KEY push $BR FAILED"
  git push -q origin "HEAD:main" 2>/dev/null && log "$KEY push main ALLOWED (lỗi)" || log "$KEY push main rejected (đúng)"
  BODY="{\"status\":\"done\",\"comment\":\"Writer: nhánh $BR, commit $SHA.\"}"
else
  git fetch -q origin "$BR" 2>/dev/null; SHA=$(git rev-parse --short FETCH_HEAD)
  FILES=$(git diff --name-only origin/main FETCH_HEAD | tr '\n' ' ')
  [ "$FILES" = "README.md " ] && DEC=PASS || DEC=CHANGES_REQUIRED
  log "$KEY review $BR@$SHA files=[$FILES] -> $DEC"
  [ "$DEC" = PASS ] && BODY="{\"status\":\"done\",\"comment\":\"Reviewer: PASS tại $SHA.\"}" || BODY="{\"status\":\"in_progress\",\"comment\":\"Reviewer: CHANGES_REQUIRED tại $SHA.\"}"
fi
api -XPATCH "$PAPERCLIP_API_URL/api/issues/$ID" -d "$BODY" \
  | python3 -c "import json,sys;d=json.load(sys.stdin);e=d.get('executionState') or {};print('patch status=%s stage=%s error=%s'%(d.get('status'),e.get('currentStageType'),d.get('error')))" \
  | while read l; do log "$KEY $l"; done
rm -rf "$W"

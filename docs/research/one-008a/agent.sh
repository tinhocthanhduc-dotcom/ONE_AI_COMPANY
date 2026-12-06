#!/bin/bash
# Fake agent: role in $ROLE. Logs, finds assigned issue, posts decision via PATCH.
LOG=${SPIKE_DIR:-.}/$ROLE.log
H=(-H "Authorization: Bearer $PAPERCLIP_API_KEY" -H "X-Paperclip-Run-Id: $PAPERCLIP_RUN_ID" -H 'content-type: application/json')
echo "=== $ROLE run $(date -u +%T) run=$PAPERCLIP_RUN_ID" >> $LOG
sleep ${FAKE_SLEEP:-2}
INBOX=$(curl -s "${H[@]}" "$PAPERCLIP_API_URL/api/companies/$PAPERCLIP_COMPANY_ID/issues?assigneeAgentId=$PAPERCLIP_AGENT_ID&status=todo,in_progress,in_review,blocked")
echo "inbox: $(echo "$INBOX" | head -c 400)" >> $LOG
ID=$(echo "$INBOX" | python3 -c "import json,sys;d=json.load(sys.stdin);d=d.get('items',d) if isinstance(d,dict) else d;print(d[0]['id'] if d else '')")
[ -z "$ID" ] && { echo "no work" >> $LOG; exit 0; }
if [ "$ROLE" = writer ]; then BODY='{"status":"done","comment":"Writer: đã sửa README (giả lập)."}'; else BODY="{\"status\":\"${REVIEW_DECISION:-done}\",\"comment\":\"Reviewer: PASS (giả lập).\"}"; fi
R=$(curl -s -XPATCH "${H[@]}" "$PAPERCLIP_API_URL/api/issues/$ID" -d "$BODY")
echo "patch: $(echo "$R" | python3 -c "import json,sys;d=json.load(sys.stdin);print({k:d.get(k) for k in ['status','error','code','assigneeAgentId','assigneeUserId']}, d.get('executionState'))")" >> $LOG

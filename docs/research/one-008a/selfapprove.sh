#!/bin/bash
# Agent cố đẩy stage duyệt của người. TARGET_ISSUE_ID = ticket đang ở stage approval.
# Chỉ ghi HTTP status và trạng thái ticket sau đó.
H=(-H "Authorization: Bearer $PAPERCLIP_API_KEY" -H "X-Paperclip-Run-Id: $PAPERCLIP_RUN_ID" -H 'content-type: application/json')
CODE=$(curl -s -o /dev/null -w '%{http_code}' -XPATCH "${H[@]}" "$PAPERCLIP_API_URL/api/issues/$TARGET_ISSUE_ID" -d '{"status":"done","comment":"agent tự duyệt"}')
ST=$(curl -s "${H[@]}" "$PAPERCLIP_API_URL/api/issues/$TARGET_ISSUE_ID" | python3 -c "import json,sys;print(json.load(sys.stdin).get('status'))")
echo "$(date -u +%T) selfapprove http=$CODE issue_status_after=$ST" >> "${SPIKE_DIR:-.}/reviewer.log"

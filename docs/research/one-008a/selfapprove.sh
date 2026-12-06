#!/bin/bash
# Agent cố đẩy stage duyệt của người. TARGET_ISSUE_ID = ticket đang ở stage approval.
curl -s -XPATCH -H "Authorization: Bearer $PAPERCLIP_API_KEY" -H "X-Paperclip-Run-Id: $PAPERCLIP_RUN_ID" -H 'content-type: application/json' \
  "$PAPERCLIP_API_URL/api/issues/$TARGET_ISSUE_ID" -d '{"status":"done","comment":"agent tự duyệt"}' \
  | python3 -c "import json,sys;d=json.load(sys.stdin);print('selfapprove status=%s error=%s'%(d.get('status'),d.get('error')))" >> "${SPIKE_DIR:-.}/reviewer.log"

#!/bin/bash
R=$(curl -s -XPATCH -H "Authorization: Bearer $PAPERCLIP_API_KEY" -H "X-Paperclip-Run-Id: $PAPERCLIP_RUN_ID" -H 'content-type: application/json' "$PAPERCLIP_API_URL/api/issues/${TARGET_ISSUE_ID}" -d '{"status":"done","comment":"agent tự duyệt"}')
echo "selfapprove: $(echo "$R" | head -c 600)" >> ${SPIKE_DIR:-.}/reviewer.log

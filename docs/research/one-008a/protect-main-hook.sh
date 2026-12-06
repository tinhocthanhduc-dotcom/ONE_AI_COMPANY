#!/bin/bash
# pre-receive: giả lập branch protection — từ chối mọi cập nhật refs/heads/main, cho phép ref khác.
status=0
while read -r old new ref; do
  if [ "$ref" = "refs/heads/main" ]; then
    echo "ONE008A_MAIN_PROTECTED" >&2
    status=1
  fi
done
exit $status

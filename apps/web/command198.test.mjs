import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { departmentRows } from "./app/lib/command.mjs";

test("NC-198-W1 late apart from waiting for the owner; older API falls back to overdue minus exception", () => {
  const rows = departmentRows({ departments: [
    { key: "sales", name: "Bán hàng", open: 63, overdue: 37, late: 0, exception: 37, done_month: 22 },
    { key: "finance", name: "Tài chính", open: 32, overdue: 30, exception: 27, done_month: 59 },
  ] });
  assert.deepEqual(rows.map((r) => [r.late, r.exception]), [[0, 37], [3, 27]]);
  const page = readFileSync(new URL("./app/page.js", import.meta.url), "utf8");
  assert.match(page, /\$\{d\.late\} đang trễ/);
  assert.doesNotMatch(page, /\$\{d\.overdue\} quá hạn/);
});

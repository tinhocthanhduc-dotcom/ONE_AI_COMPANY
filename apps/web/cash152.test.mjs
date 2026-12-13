import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { FLAG_LABELS } from "./app/lib/board.mjs";

test("NC-152-W1 board and metrics show money in and service tickets", () => {
  assert.equal(FLAG_LABELS.service_open_long, "Phiếu dịch vụ mở quá 7 ngày");
  const board = readFileSync(new URL("./app/board/page.js", import.meta.url), "utf8");
  for (const key of ["cash_in?.this_week", "received_minor", "service_ticket_minor", "open_over_7_days"]) assert.ok(board.includes(key), key);
  const metrics = readFileSync(new URL("./app/metrics/page.js", import.meta.url), "utf8");
  for (const key of ["m?.cash_in", "m?.service", "pending_minor", "completed_total_minor", 'receipts: "Báo thu"']) assert.ok(metrics.includes(key), key);
});

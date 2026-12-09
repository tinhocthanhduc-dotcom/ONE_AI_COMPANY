import { test } from "node:test";
import assert from "node:assert/strict";
import { CHECK_LABELS, FLAG_LABELS, change, count, weekParam } from "./app/lib/board.mjs";

test("NC-056-W1 board helpers", () => {
  assert.equal(weekParam("2026-11-30"), "2026-11-30");
  assert.equal(weekParam(undefined), "");
  for (const bad of ["30/11/2026", "2026-11-30&x=1", ["2026-11-30"]]) assert.equal(weekParam(bad), null);
  assert.equal(change(-60), "-60%");
  assert.equal(change(5), "+5%");
  assert.equal(change(null), "—");
  assert.equal(count(-1), "—");
  for (const key of ["check_mismatch", "complaints_overdue", "revenue_drop", "stock_out"]) assert.ok(FLAG_LABELS[key]);
  assert.ok(CHECK_LABELS["sales.lines_vs_orders"]);
});

import assert from "node:assert/strict";
import test from "node:test";
import { oneRows } from "./app/lib/onebrief.mjs";

test("ONE-091: ONE section rows from the brief, nothing when absent", () => {
  assert.deepEqual(oneRows(null), []);
  assert.deepEqual(oneRows("x"), []);
  const rows = oneRows({ mrr_minor: 2000000, paying: 1, free: 1, collected_month: 0, drafts: 1, drafts_minor: 700000,
    overdue: 1, overdue_minor: 1000000, leads_open: 2, leads_new_late: 1, leads_last_7_days: 2, leads_won_month: 0 });
  assert.equal(rows.length, 7);
  assert.match(rows[0][1], /2\.000\.000/);
  assert.equal(rows[1][1], "1 / 1");
  assert.match(rows[4][1], /^1 \(1\.000\.000/);
  assert.equal(oneRows({})[0][1], "—"); // missing figures never render as numbers
});

import assert from "node:assert/strict";
import test from "node:test";
import { pageView } from "./app/lib/repairs.mjs";

const ID = "11111111-1111-4111-8111-111111111111";

test("NC-227-20 the page shows amounts, whether the customer looked, and links only to real cases", () => {
  const v = pageView({ status: 200, body: { known: true, fresh: true, stages: { open: 4, waiting_customer: 1, ready: 2 },
    quotes: [{ number: "DV-1", customer: "Công ty A", days: 5, amount_minor: 790000, opened: true },
      { number: "DV-2", customer: null, days: 3, amount_minor: null, opened: null }],
    ready: [{ number: "DV-3", customer: "B", days: 4, repaired: false }], late: [],
    warranties: [{ customer: "C", until: "2026-12-30", machines: 2, models: ["LBP 2900", null], case_id: ID }, { customer: "D", machines: 1, case_id: "javascript:x" }] } });
  assert.equal(v.warranties[0].href, `/cases/${ID}`);
  assert.match(v.quotes[0].meta, /^5 ngày · 790\.000.* · khách đã xem$/);
  assert.deepEqual([v.warranties[1].href, v.quotes[1].title, v.quotes[1].meta], [null, "DV-2 · Khách chưa khớp", "3 ngày"]);
  assert.equal(v.ready[0].meta, "4 ngày · khách không sửa");
  assert.equal(v.warranties[0].meta, "2 máy · LBP 2900");
  assert.deepEqual(v.counts, { open: 4, waiting: 1, ready: 2 });
});

test("NC-227-21 a refused or odd answer gives no page data", () => {
  assert.equal(pageView({ status: 403, body: {} }), null);
  assert.deepEqual(pageView({ status: 200, body: { quotes: "x" } }).quotes, []);
});

// ONE-232: the plan on the cost page and in the menu.
import test from "node:test";
import assert from "node:assert/strict";
import { errorCode } from "./app/lib/action.mjs";
import { navGroups, withoutPlanPages } from "./app/lib/nav.mjs";
import { planView } from "./app/lib/plan.mjs";

test("NC-232-21 used and limit, full or not; no plan shows nothing", () => {
  const v = planView({ status: 200, body: { plan: { name: "Khởi đầu", limits: [{ what: "sources", used: 2, limit: null }, { what: "runs", used: 200, limit: 200 }, { what: "x", used: 1, limit: 1 }] } } });
  assert.deepEqual(v, { name: "Khởi đầu", rows: [{ name: "Lượt agent chạy tháng này", line: "200 / 200", full: true },
    { name: "Nguồn dữ liệu", line: "2, không giới hạn", full: false }] });
  for (const r of [{ status: 200, body: { plan: null } }, { status: 500, body: null }, undefined]) assert.equal(planView(r), null);
});

test("NC-232-22 pages outside the plan leave the menu; without a list the menu is whole; 402 has its own message", () => {
  const all = navGroups("owner");
  const hrefs = (gs) => gs.flatMap((g) => g.items.map((i) => i.href));
  assert.deepEqual(hrefs(withoutPlanPages(all, ["/ads", "/channels"])), hrefs(all).filter((h) => h !== "/ads" && h !== "/channels"));
  for (const none of [[], undefined, "x"]) assert.equal(withoutPlanPages(all, none), all);
  assert.equal(errorCode(402), "plan");
});

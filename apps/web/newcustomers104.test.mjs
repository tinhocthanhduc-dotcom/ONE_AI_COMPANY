import { test } from "node:test";
import assert from "node:assert/strict";
import { allowedPost } from "./app/lib/api.mjs";
import { navGroups } from "./app/lib/nav.mjs";
import { approveBody, backTo, monthRef } from "./app/lib/newcustomers.mjs";

const A = "11111111-2222-4333-8444-555555555555";
const B = "11111111-2222-4333-8444-666666666666";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) {
    for (const item of [].concat(v)) data.append(k, item);
  }
  return data;
}

test("NC-104-W1 approve body: month, ids, note required when leaving someone out", () => {
  assert.deepEqual(approveBody(form({ month: "2026-11" })), { month: "2026-11", excluded_ids: [], note: "" });
  assert.deepEqual(approveBody(form({ month: "2026-11", excluded: [A, B, A], note: " trùng " })),
    { month: "2026-11", excluded_ids: [A, B], note: "trùng" });
  assert.equal(approveBody(form({ month: "2026-11", excluded: [A] })), null);
  assert.equal(approveBody(form({ month: "2026-11", excluded: ["x"], note: "a" })), null);
  assert.equal(approveBody(form({ month: "2026-13" })), null);
  assert.equal(approveBody(form({ month: "2026-11", note: "x".repeat(301) })), null);
  assert.equal(monthRef("2026-1"), null);
});

test("NC-104-W2 route, back link and menu", () => {
  assert.ok(allowedPost("/org/new-customer-reviews"));
  assert.ok(!allowedPost("/org/new-customer-reviews/x"));
  assert.equal(backTo("2026-11"), "/new-customers?month=2026-11");
  assert.equal(backTo("https://evil.example"), "/new-customers");
  const items = (role) => navGroups(role).flatMap((g) => g.items);
  assert.ok(items("owner").some((i) => i.href === "/new-customers"));
  assert.ok(!items("operator").some((i) => i.href === "/new-customers"));
});

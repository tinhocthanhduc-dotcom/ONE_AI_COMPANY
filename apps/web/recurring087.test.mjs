import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { allowedPost } from "./app/lib/api.mjs";
import { OUTCOMES } from "./app/lib/cases.mjs";
import { filterOf, planChange } from "./app/lib/plans.mjs";

const ID = "0b92a139-1111-4111-8111-111111111111";
const form = (values) => {
  const f = new FormData();
  for (const [k, v] of Object.entries(values)) f.append(k, v);
  return f;
};

test("NC-087-W1 plan changes: known status, cycle 3–365, nothing else", () => {
  assert.deepEqual(planChange(form({ plan_id: ID, status: "active" })), [`/org/recurring-plans/${ID}`, { status: "active" }, "plan_saved"]);
  assert.deepEqual(planChange(form({ plan_id: ID, cycle_days: "45" }))[1], { cycle_days: 45 });
  assert.equal(planChange(form({ plan_id: ID, status: "suggested" })), null);
  assert.equal(planChange(form({ plan_id: ID, cycle_days: "2" })), null);
  assert.equal(planChange(form({ plan_id: ID, cycle_days: "4000" })), null);
  assert.equal(planChange(form({ plan_id: ID })), null);
  assert.equal(planChange(form({ plan_id: "x", status: "active" })), null);
  assert.deepEqual(planChange(form({ op: "infer" })), ["/org/recurring-plans/infer", {}, "plans_inferred"]);
  assert.equal(filterOf("hack"), "open");
  for (const p of [`/org/recurring-plans/${ID}`, "/org/recurring-plans/infer"]) assert.ok(allowedPost(p), p);
  assert.ok(!allowedPost("/org/recurring-plans/x"));
  assert.ok(OUTCOMES.delivered);
});

test("NC-087-W2 the plans page confirms per plan and sends nothing", () => {
  const page = readFileSync("app/plans/page.js", "utf8");
  assert.match(page, /status="active" label=\{p\.status === "suggested" \? "Xác nhận"/);
  assert.doesNotMatch(page, /outbound/);
});

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allowedPost } from "./app/lib/api.mjs";
import { personTarget, profile } from "./app/lib/staff.mjs";

const ID = "11111111-2222-4333-8444-555555555555";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-120-W1 person target form", () => {
  const base = { action: "target", user_id: ID, key: "sales.revenue", month: "2026-12", target: "3.750.000" };
  assert.deepEqual(personTarget(form(base)),
    ["/org/staff/targets/2026-12", { user_id: ID, key: "sales.revenue", target: 3750000 }, "staff_target_set"]);
  assert.deepEqual(personTarget(form({ ...base, action: "target_reset", target: "" })),
    ["/org/staff/targets/2026-12", { user_id: ID, key: "sales.revenue", target: null }, "staff_target_reset"]);
  for (const bad of [{ key: "ceo.cases_overdue" }, { month: "2026-13" }, { month: "../x" }, { user_id: "x" }, { target: "1,5" },
    { target: "-1" }]) {
    assert.equal(personTarget(form({ ...base, ...bad })), null, JSON.stringify(bad));
  }
  assert.ok(allowedPost("/org/staff/targets/2026-12"));
  assert.ok(!allowedPost("/org/staff/targets/2026-12/x"));
});

test("NC-120-W2 seller code on the profile form", () => {
  const base = { user_id: ID, department: "sales", skills: "", capacity: "10" };
  assert.equal(profile(form(base))[1].seller_code, undefined); // absent: left unchanged by the API
  assert.equal(profile(form({ ...base, seller_code: "  NV 01 " }))[1].seller_code, "NV 01");
  assert.equal(profile(form({ ...base, seller_code: " " }))[1].seller_code, null);
  assert.equal(profile(form({ ...base, seller_code: "x".repeat(101) })), null);
});

test("NC-120-W3 pages: owner edits on /staff, a person sees only their own on /my", () => {
  const staffPage = readFileSync(new URL("./app/staff/page.js", import.meta.url), "utf8");
  assert.match(staffPage, /owner \? await load\(`\/org\/staff\/targets\/\$\{month\}`\)/);
  assert.match(staffPage, /name="seller_code"/);
  const my = readFileSync(new URL("./app/my/page.js", import.meta.url), "utf8");
  assert.match(my, /load\("\/org\/my\/targets"\)/);
  assert.doesNotMatch(my, /\/org\/staff\/targets/);
});
